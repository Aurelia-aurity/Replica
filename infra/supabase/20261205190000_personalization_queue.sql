-- Queue identities contain no transcript, credentials or inference results.
begin;
create table if not exists public.personalization_jobs (
  operation_id uuid primary key,
  user_id uuid not null,
  persona_id uuid not null,
  source_stamp uuid not null,
  snapshot_id uuid not null unique default gen_random_uuid(),
  build_id uuid not null unique default gen_random_uuid(),
  attempt integer,
  publishing_root uuid,
  status text not null default 'queued'
    check (status in ('queued','running','failed','unknown','succeeded')),
  generation bigint not null default 0,
  lease_until timestamptz,
  created_at timestamptz not null default clock_timestamp(),
  updated_at timestamptz not null default clock_timestamp(),
  deadline timestamptz not null,
  check ((status='running') = (lease_until is not null)),
  foreign key (persona_id,user_id) references public.personas(id,user_id) on delete cascade
);
create unique index if not exists personalization_jobs_active on public.personalization_jobs(persona_id,source_stamp)
  where status in ('queued','running');
create index if not exists personalization_jobs_history on public.personalization_jobs(persona_id,source_stamp,created_at desc);
create index if not exists personalization_jobs_claim on public.personalization_jobs(created_at,operation_id)
  where status in ('queued','running');

-- Preserve even an operation_id that joined someone else's active job.
create table if not exists public.personalization_job_requests (
  request_id uuid primary key,
  operation_id uuid not null references public.personalization_jobs on delete cascade
);
create index if not exists personalization_job_requests_job on public.personalization_job_requests(operation_id);

-- A snapshot cascade destroys the attempt and its receipt. Never interpret
-- that absence as permission to retry, even for an already failed queue row.
create function replica_private.quarantine_deleted_attempt() returns trigger
language plpgsql security definer set search_path='' as $$
begin
  -- The queue owner performs only this fixed write. Do not grant the Auth
  -- login queue access or let another trigger supply a fabricated OLD row.
  if tg_relid <> 'public.profile_analysis_attempts'::regclass or tg_op <> 'DELETE'
    or tg_when <> 'AFTER' or tg_level <> 'ROW' then
    raise exception 'Unexpected trigger source' using errcode='55000';
  end if;
  update public.personalization_jobs set attempt=null,lease_until=null,updated_at=clock_timestamp(),
    status=case when old.status='completed' then 'succeeded' else 'unknown' end
    where operation_id=old.operation_id and attempt=old.attempt and user_id=old.user_id and persona_id=old.persona_id;
  return old;
end;
$$;
create trigger quarantine_deleted_attempt after delete on public.profile_analysis_attempts
  for each row execute function replica_private.quarantine_deleted_attempt();
revoke all on function replica_private.quarantine_deleted_attempt() from public,anon,authenticated;
grant execute on function replica_private.quarantine_deleted_attempt() to service_role;

-- The persona is already locked by the caller. Terminal transitions may close
-- an expired attempt, but never use an expired lease to grant another send.
create function replica_private.expire_personalization_job(p_operation_id uuid)
returns public.personalization_jobs language plpgsql security invoker set search_path='' as $$
declare j public.personalization_jobs; a public.profile_analysis_attempts; terminal text:='failed';
begin
  select * into strict j from public.personalization_jobs where operation_id=p_operation_id for update;
  if j.status not in ('queued','running') or j.deadline>clock_timestamp() then return j; end if;
  if j.attempt is not null then
    select * into a from public.profile_analysis_attempts
      where operation_id=j.operation_id and attempt=j.attempt for update;
    if not found then terminal:='unknown'; j.attempt:=null;
    elsif a.status='completed' then terminal:='succeeded'; -- preserve durable receipt
    elsif a.status='unknown' then terminal:='unknown';
    elsif a.status='running' then
      update public.profile_analysis_nodes set status='unknown',error_code='dispatch_unknown',finished_at=clock_timestamp()
        where operation_id=j.operation_id and attempt=j.attempt and status='pending';
      if found then terminal:='unknown'; end if;
      update public.profile_analysis_attempts set status=terminal,finished_at=clock_timestamp(),
        error_code=case when terminal='unknown' then 'dispatch_unknown' else 'deadline' end
        where operation_id=j.operation_id and attempt=j.attempt;
    end if;
  end if;
  update public.personalization_jobs set status=terminal,attempt=j.attempt,lease_until=null,updated_at=clock_timestamp()
    where operation_id=j.operation_id returning * into j;
  return j;
end;
$$;
revoke all on function replica_private.expire_personalization_job(uuid) from public,anon,authenticated;
grant execute on function replica_private.expire_personalization_job(uuid) to service_role;

create function public.enqueue_personalization_job(p_user_id uuid,p_persona_id uuid,
  p_operation_id uuid,p_deadline timestamptz) returns jsonb
language plpgsql security invoker set search_path='' as $$
declare p public.personas; j public.personalization_jobs; created boolean:=false;
  receipt jsonb; key uuid:=coalesce(p_operation_id,gen_random_uuid());
begin
  select * into p from public.personas where id=p_persona_id and user_id=p_user_id and status='active' for update;
  if not found then raise exception 'Persona unavailable' using errcode='P0002'; end if;
  select jobs.* into j from public.personalization_job_requests r join public.personalization_jobs jobs
    using(operation_id) where r.request_id=key;
  if found then
    if j.persona_id<>p.id or j.user_id<>p.user_id then
      raise exception 'Operation unavailable' using errcode='55000';
    end if;
    if j.status in ('queued','running') and j.deadline<=clock_timestamp() then
      j:=replica_private.expire_personalization_job(j.operation_id);
    end if;
    return jsonb_build_object('created',false,'job',to_jsonb(j));
  end if;
  select * into j from public.personalization_jobs where persona_id=p.id and source_stamp=p.source_stamp
    order by created_at desc,operation_id limit 1 for update;
  if found and j.status in ('queued','running') and j.deadline<=clock_timestamp() then
    j:=replica_private.expire_personalization_job(j.operation_id);
  end if;
  if j.status='unknown' and j.attempt is not null then
    receipt:=public.get_profile_analysis_result(j.user_id,j.operation_id,j.attempt);
    if receipt->>'publication_state'='committed' then
      update public.personalization_jobs set status='succeeded',updated_at=clock_timestamp()
        where operation_id=j.operation_id returning * into j;
    end if;
  end if;
  if j.operation_id is null or (p_operation_id is not null and
    (j.status='failed' or (j.status='unknown' and receipt->>'publication_state'='not_committed'))) then
    if not exists(select from public.records r join public.record_text_versions v on v.record_id=r.id
      where r.persona_id=p.id and r.user_id=p_user_id and r.status='ready' and r.consent_at is not null
        and 'personalization'=any(r.consent_scopes) and v.status='confirmed'
        and v.source_units @> '[{"role":"persona"}]'::jsonb) then
      raise exception 'Confirmed input required' using errcode='22023';
    end if;
    if p_deadline is null or not isfinite(p_deadline) or p_deadline<=clock_timestamp() then
      raise exception 'Future deadline required' using errcode='22023';
    end if;
    insert into public.personalization_jobs(operation_id,user_id,persona_id,source_stamp,deadline)
      values(key,p.user_id,p.id,p.source_stamp,p_deadline) returning * into j;
    created:=true;
  end if;
  if created or p_operation_id is not null then
    insert into public.personalization_job_requests values(key,j.operation_id);
  end if;
  return jsonb_build_object('created',created,'job',to_jsonb(j));
end;
$$;

create function public.claim_personalization_job(p_lease_seconds integer)
returns public.personalization_jobs language plpgsql security invoker set search_path='' as $$
declare j public.personalization_jobs;
begin
  if p_lease_seconds is null or p_lease_seconds<1 then raise exception 'Invalid lease' using errcode='22023'; end if;
  -- Bounded cleanup even if nobody reads app state. Match worker lock order.
  select jobs.* into j from public.personalization_jobs jobs join public.personas p on p.id=jobs.persona_id
    where jobs.status in ('queued','running') and jobs.deadline<=clock_timestamp()
    order by jobs.deadline,jobs.operation_id limit 1 for update of p skip locked;
  if found then perform replica_private.expire_personalization_job(j.operation_id); end if;
  select jobs.* into j from public.personalization_jobs jobs join public.personas p on p.id=jobs.persona_id
    where jobs.status in ('queued','running') and jobs.deadline>clock_timestamp()
      and p.status='active' and p.source_stamp=jobs.source_stamp
      and (jobs.status='queued' or jobs.lease_until<=clock_timestamp())
    order by jobs.created_at,jobs.operation_id limit 1 for update of jobs skip locked;
  if not found then return null; end if;
  update public.personalization_jobs set generation=generation+1,status='running',updated_at=clock_timestamp(),
    lease_until=least(deadline,clock_timestamp()+make_interval(secs=>p_lease_seconds))
    where operation_id=j.operation_id returning * into j;
  return j;
end;
$$;

-- All worker mutations must take this fence *inside their transaction*.
create function replica_private.lock_personalization_job(p_operation_id uuid,p_generation bigint)
returns public.personalization_jobs language plpgsql security invoker set search_path='' as $$
declare j public.personalization_jobs; stamp uuid;
begin
  select p.source_stamp into stamp from public.personas p join public.personalization_jobs jobs on jobs.persona_id=p.id
    where jobs.operation_id=p_operation_id and p.status='active' for update of p;
  select * into j from public.personalization_jobs where operation_id=p_operation_id for update;
  if stamp is null or stamp<>j.source_stamp or j.status<>'running' or j.generation is distinct from p_generation
    or j.lease_until<=clock_timestamp() or j.deadline<=clock_timestamp() then
    raise exception 'Lease or source changed' using errcode='55000';
  end if;
  return j;
end;
$$;

create function public.renew_personalization_job(p_operation_id uuid,p_generation bigint,p_lease_seconds integer)
returns timestamptz language plpgsql security invoker set search_path='' as $$
declare j public.personalization_jobs;
begin
  j:=replica_private.lock_personalization_job(p_operation_id,p_generation);
  if p_lease_seconds is null or p_lease_seconds<1 then raise exception 'Invalid lease' using errcode='22023'; end if;
  update public.personalization_jobs set lease_until=least(deadline,clock_timestamp()+make_interval(secs=>p_lease_seconds)),
    updated_at=clock_timestamp() where operation_id=j.operation_id returning * into j;
  return j.lease_until;
end;
$$;

create function public.finish_personalization_job(p_operation_id uuid,p_generation bigint,p_status text)
returns public.personalization_jobs language plpgsql security invoker set search_path='' as $$
declare j public.personalization_jobs; outcome text;
begin
  if p_status='conflict' then
    -- A stale worker may retire its own claim, never a successor's. Do not
    -- require a current stamp to *close* work invalidated by a new stamp.
    perform 1 from public.personas p join public.personalization_jobs jobs on jobs.persona_id=p.id
      where jobs.operation_id=p_operation_id for update of p;
    select * into j from public.personalization_jobs where operation_id=p_operation_id for update;
    if j.status='running' and j.generation=p_generation then
      if j.attempt is not null then
        select case when a.status='completed' then 'succeeded' else 'unknown' end into outcome
          from public.profile_analysis_attempts a where a.operation_id=j.operation_id and a.attempt=j.attempt;
      end if;
      update public.personalization_jobs set lease_until=null,updated_at=clock_timestamp(),
        status=case when j.attempt is null then 'failed' else coalesce(outcome,'unknown') end
        where operation_id=j.operation_id returning * into j;
    end if;
    return j;
  end if;
  j:=replica_private.lock_personalization_job(p_operation_id,p_generation);
  if p_status is null or p_status not in ('failed','succeeded','unknown') then
    raise exception 'Invalid result' using errcode='22023';
  end if;
  if j.attempt is not null then
    outcome:=public.get_profile_analysis_result(j.user_id,j.operation_id,j.attempt)->>'publication_state';
  end if;
  if (p_status='succeeded' and outcome is distinct from 'committed')
    or (p_status='failed' and j.attempt is not null and outcome is distinct from 'not_committed')
    or (p_status='unknown' and (j.attempt is null or outcome='committed')) then
    raise exception 'Result not established' using errcode='55000';
  end if;
  update public.personalization_jobs set status=p_status,lease_until=null,updated_at=clock_timestamp()
    where operation_id=j.operation_id returning * into j;
  return j;
end;
$$;

alter table public.personalization_jobs enable row level security;
alter table public.personalization_job_requests enable row level security;
revoke all on public.personalization_jobs,public.personalization_job_requests from public,anon,authenticated,service_role;
grant select,insert,update,delete on public.personalization_jobs,public.personalization_job_requests to service_role;
revoke all on function public.enqueue_personalization_job(uuid,uuid,uuid,timestamptz),
  public.claim_personalization_job(integer),public.renew_personalization_job(uuid,bigint,integer),
  public.finish_personalization_job(uuid,bigint,text),replica_private.lock_personalization_job(uuid,bigint)
  from public,anon,authenticated;
grant execute on function public.enqueue_personalization_job(uuid,uuid,uuid,timestamptz),
  public.claim_personalization_job(integer),public.renew_personalization_job(uuid,bigint,integer),
  public.finish_personalization_job(uuid,bigint,text),replica_private.lock_personalization_job(uuid,bigint)
  to service_role;
notify pgrst,'reload schema';
commit;
