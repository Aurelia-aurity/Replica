-- Prepare durable deletion-worker ownership without advancing any deletion step.
begin;

alter table public.deletion_jobs
  add column next_attempt_at timestamptz,
  add column lease_token uuid,
  add column auto_retry_count integer not null default 0 check (auto_retry_count between 0 and 3),
  add column parent_job_id uuid references public.deletion_jobs(id) on delete restrict,
  add constraint deletion_jobs_parent_not_self check (parent_job_id is distinct from id);

create index deletion_jobs_parent_idx on public.deletion_jobs (parent_job_id)
  where parent_job_id is not null;
create index deletion_jobs_claim_idx on public.deletion_jobs (status, next_attempt_at, updated_at, id)
  where status <> 'completed' and parent_job_id is null;

-- Table-wide SELECT would also expose worker ownership tokens to app JWTs.
-- Retain the original public columns and grant the new display fields explicitly.
revoke select on public.deletion_jobs from anon, authenticated;
grant select (id, user_id, target_type, target_id, status, manifest, remaining_steps,
  attempt_count, last_error_code, created_at, updated_at, finished_at,
  next_attempt_at, auto_retry_count, parent_job_id) on public.deletion_jobs to authenticated;

create or replace function public.request_record_deletion(p_user_id uuid, p_record_id uuid)
returns public.deletion_jobs language plpgsql security invoker set search_path = '' as $$
declare r public.records; job public.deletion_jobs;
begin
  -- A client can lose the original response and retry after the record row is gone.
  select * into job from public.deletion_jobs where user_id = p_user_id
    and target_type = 'record' and target_id = p_record_id and status <> 'completed';
  if found then return job; end if;

  select * into r from public.records where id = p_record_id and user_id = p_user_id;
  if not found then raise exception 'Record unavailable' using errcode = 'P0002'; end if;
  perform 1 from public.personas where id = r.persona_id and user_id = p_user_id for update;
  select * into r from public.records where id = p_record_id and user_id = p_user_id for update;

  -- Check again under the parent lock: the earlier request may have raced us.
  select * into job from public.deletion_jobs where user_id = p_user_id
    and target_type = 'record' and target_id = p_record_id and status <> 'completed';
  if found then return job; end if;
  if r.id is null then raise exception 'Record unavailable' using errcode = 'P0002'; end if;

  insert into public.deletion_jobs(user_id, target_type, target_id, manifest)
    values (p_user_id, 'record', r.id, jsonb_build_object('bucket_id', r.bucket_id,
      'object_path', r.object_path, 'persona_id', r.persona_id)) returning * into job;
  update public.records set status = 'deleting' where id = r.id and user_id = p_user_id;
  return job;
end;
$$;

create function public.claim_deletion_job(p_job_id uuid)
returns public.deletion_jobs language plpgsql security invoker set search_path = '' as $$
declare job public.deletion_jobs; v_now timestamptz := clock_timestamp();
begin
  select * into job from public.deletion_jobs
  where parent_job_id is null and (p_job_id is null or id = p_job_id) and (
       (status = 'pending' and (next_attempt_at is null or next_attempt_at <= v_now))
    or (status = 'running' and updated_at <= v_now - interval '5 minutes')
    or (status = 'failed' and user_id is null))
  order by coalesce(next_attempt_at, created_at), id
  for update skip locked limit 1;
  if not found then return null; end if;

  update public.deletion_jobs set status = 'running', lease_token = gen_random_uuid(),
    attempt_count = attempt_count + 1, next_attempt_at = null,
    auto_retry_count = case when job.status = 'failed' then 0 else auto_retry_count end
  where id = job.id returning * into job;
  return job;
end;
$$;

create function public.heartbeat_deletion_job(p_job_id uuid, p_lease_token uuid)
returns public.deletion_jobs language plpgsql security invoker set search_path = '' as $$
declare job public.deletion_jobs;
begin
  update public.deletion_jobs set updated_at = clock_timestamp()
  where id = p_job_id and status = 'running' and parent_job_id is null
    and lease_token = p_lease_token and updated_at > clock_timestamp() - interval '5 minutes'
  returning * into job;
  if not found then raise exception 'Deletion job lease changed' using errcode = '55000'; end if;
  return job;
end;
$$;

create function public.retry_deletion_job(p_user_id uuid, p_job_id uuid)
returns public.deletion_jobs language plpgsql security invoker set search_path = '' as $$
declare job public.deletion_jobs;
begin
  select * into job from public.deletion_jobs
  where id = p_job_id and (p_user_id is null or user_id = p_user_id) for update;
  if not found then raise exception 'Deletion job unavailable' using errcode = 'P0002'; end if;
  if job.status = 'failed' and job.parent_job_id is null then
    update public.deletion_jobs set status = 'pending', next_attempt_at = null, lease_token = null,
      auto_retry_count = 0
    where id = job.id returning * into job;
  end if;
  return job;
end;
$$;

revoke all on function public.claim_deletion_job(uuid),
  public.heartbeat_deletion_job(uuid, uuid), public.retry_deletion_job(uuid, uuid)
  from public, anon, authenticated;
grant execute on function public.claim_deletion_job(uuid),
  public.heartbeat_deletion_job(uuid, uuid), public.retry_deletion_job(uuid, uuid) to service_role;

notify pgrst, 'reload schema';
commit;
