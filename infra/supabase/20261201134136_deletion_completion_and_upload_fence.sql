-- Apply after deletion_job_workflow. Connect register_record_upload before enabling the worker.
begin;

alter table public.records add column upload_signature_expires_at timestamptz;

create function replica_private.lock_deletion_owner(p_user_id uuid) returns void
language sql security invoker set search_path = '' as $$
  select pg_advisory_xact_lock(hashtextextended(p_user_id::text, 123))
$$;

-- Keep a registered deadline across retries. Existing jobs have a flat manifest.
create function replica_private.deletion_paths(p_manifest jsonb, p_legacy_deadline timestamptz)
returns jsonb language plpgsql security invoker set search_path = '' as $$
begin
  if jsonb_typeof(p_manifest) is distinct from 'object' then
    raise exception 'Invalid storage manifest' using errcode = '22023';
  end if;
  if p_manifest ? 'paths' then
    if jsonb_typeof(p_manifest->'paths') is distinct from 'array' then
      raise exception 'Invalid storage manifest' using errcode = '22023';
    end if;
    return p_manifest->'paths';
  end if;
  if p_manifest ? 'object_path' then
    return jsonb_build_array(p_manifest || jsonb_build_object('write_deadline', p_legacy_deadline));
  end if;
  if p_manifest <> '{}'::jsonb then
    raise exception 'Unknown storage manifest' using errcode = '22023';
  end if;
  return '[]'::jsonb;
end;
$$;

create function replica_private.guard_deletion_insert() returns trigger
language plpgsql security invoker set search_path = '' as $$
begin
  perform replica_private.lock_deletion_owner(new.user_id);
  if exists(select 1 from public.deletion_jobs
      where user_id = new.user_id and target_type = 'account' and status <> 'completed') then
    raise exception 'Account unavailable' using errcode = 'P0002';
  end if;
  if tg_table_name = 'records' then
    perform 1 from public.personas where id = new.persona_id and user_id = new.user_id and status = 'active'
      for update;
    if not found or exists(select 1 from public.deletion_jobs
        where user_id = new.user_id and target_type = 'record' and target_id = new.id) then
      raise exception 'Record unavailable' using errcode = 'P0002';
    end if;
  elsif exists(select 1 from public.deletion_jobs
      where user_id = new.user_id and target_type = 'persona' and target_id = new.id) then
    raise exception 'Persona unavailable' using errcode = 'P0002';
  end if;
  return new;
end;
$$;

create trigger guard_deletion_persona_insert before insert on public.personas
  for each row execute function replica_private.guard_deletion_insert();
create trigger guard_deletion_record_insert before insert on public.records
  for each row execute function replica_private.guard_deletion_insert();

create function public.register_record_upload(p_user_id uuid, p_record_id uuid, p_expires_at timestamptz)
returns public.records language plpgsql security invoker set search_path = '' as $$
declare r public.records;
begin
  perform replica_private.lock_deletion_owner(p_user_id);
  select * into r from public.records where id = p_record_id and user_id = p_user_id;
  if not found then raise exception 'Record unavailable' using errcode = 'P0002'; end if;
  perform 1 from public.personas where id = r.persona_id and user_id = p_user_id and status = 'active'
    for update;
  if not found then raise exception 'Record unavailable' using errcode = 'P0002'; end if;
  select * into r from public.records where id = p_record_id and user_id = p_user_id
    and status = 'uploading' for update;
  if not found then raise exception 'Record unavailable' using errcode = 'P0002'; end if;
  if p_expires_at is null or not isfinite(p_expires_at) or p_expires_at <= clock_timestamp() then
    raise exception 'Invalid upload signature expiry' using errcode = '22023';
  end if;
  if r.upload_signature_expires_at is null or p_expires_at > r.upload_signature_expires_at then
    update public.records set upload_signature_expires_at = p_expires_at where id = r.id returning * into r;
  end if;
  return r;
end;
$$;

create function replica_private.request_scoped_deletion(p_user_id uuid, p_type text, p_target_id uuid)
returns public.deletion_jobs language plpgsql security invoker set search_path = '' as $$
declare
  v_persona_id uuid;
  v_persona_ids uuid[];
  v_record_ids uuid[];
  v_children uuid[] := '{}'::uuid[];
  v_paths jsonb;
  v_now timestamptz;
  v_steps text[] := array['database'];
  result public.deletion_jobs;
begin
  if p_user_id is null or p_target_id is null or p_type not in ('record','persona','account') then
    raise exception 'Deletion target unavailable' using errcode = 'P0002';
  end if;
  perform replica_private.lock_deletion_owner(p_user_id);
  select * into result from public.deletion_jobs where user_id = p_user_id and target_type = p_type
    and target_id = p_target_id and status <> 'completed';
  if found then return result; end if;

  if exists(select 1 from public.deletion_jobs where user_id = p_user_id
      and target_type = 'account' and status <> 'completed') then
    raise exception 'Deletion target unavailable' using errcode = 'P0002';
  end if;

  if p_type = 'record' then
    select persona_id into v_persona_id from public.records where id = p_target_id and user_id = p_user_id;
    if not found then raise exception 'Record unavailable' using errcode = 'P0002'; end if;
  elsif p_type = 'persona' then
    v_persona_id := p_target_id;
  else
    if p_target_id is distinct from p_user_id then
      raise exception 'Account unavailable' using errcode = 'P0002';
    end if;
    -- The job FK checks that the Auth user exists, even if they have no persona.
    v_steps := v_steps || 'auth'::text;
  end if;
  select array(select id from public.personas where user_id = p_user_id
    and (p_type = 'account' or (id = v_persona_id and status = 'active'))
    order by id for update) into v_persona_ids;
  if p_type <> 'account' and cardinality(v_persona_ids) = 0 then
    raise exception 'Deletion target unavailable' using errcode = 'P0002';
  end if;
  select array(select id from public.records where user_id = p_user_id and persona_id = any(v_persona_ids)
    and (p_type <> 'record' or id = p_target_id) order by id for update) into v_record_ids;
  if p_type = 'record' and cardinality(v_record_ids) = 0 then
    raise exception 'Record unavailable' using errcode = 'P0002';
  end if;

  if p_type <> 'record' then
    select array(select j.id from public.deletion_jobs j
      where j.user_id = p_user_id and j.status <> 'completed' and (
        (p_type = 'account' and j.target_type in ('record','persona'))
        or (p_type = 'persona' and j.target_type = 'record'
          and (j.target_id = any(v_record_ids) or j.manifest->>'persona_id' = v_persona_id::text)))
      order by j.id for update) into v_children;
  end if;
  v_now := clock_timestamp();
  select coalesce(jsonb_agg(to_jsonb(paths) order by paths.object_path), '[]'::jsonb) into v_paths
  from (
    select distinct on (entry->>'object_path')
      entry->>'bucket_id' as bucket_id, entry->>'object_path' as object_path,
      entry->>'persona_id' as persona_id, (entry->>'write_deadline')::timestamptz as write_deadline
    from (
      select jsonb_build_object('bucket_id', r.bucket_id, 'object_path', r.object_path, 'persona_id', r.persona_id,
        'write_deadline', case when r.upload_signature_expires_at is not null
          then r.upload_signature_expires_at + interval '5 minutes'
          else (case when r.status in ('uploading','deleting') then v_now else r.updated_at end)
            + interval '2 hours 5 minutes' end) as entry
      from public.records r where r.id = any(v_record_ids)
      union all
      select e.value from public.deletion_jobs j cross join lateral
        jsonb_array_elements(replica_private.deletion_paths(j.manifest, v_now + interval '2 hours 5 minutes')) e
      where j.id = any(v_children)
    ) entries
    -- An unknown deadline must not get replaced by an earlier known deadline.
    order by entry->>'object_path', (entry->>'write_deadline')::timestamptz desc nulls first
  ) paths;
  if jsonb_array_length(v_paths) > 0 then v_steps := 'storage'::text || v_steps; end if;
  -- When a future external store is configured, preserve any outstanding child steps.
  if exists(select 1 from public.deletion_jobs where id = any(v_children) and 'adapter' = any(remaining_steps)) then
    v_steps := v_steps[1:array_position(v_steps,'database')-1] || 'adapter'::text
      || v_steps[array_position(v_steps,'database'):cardinality(v_steps)];
  end if;
  if exists(select 1 from public.deletion_jobs where id = any(v_children) and 'external_index' = any(remaining_steps)) then
    if v_steps[1] = 'storage' then v_steps := array['storage','external_index'] || v_steps[2:cardinality(v_steps)];
    else v_steps := 'external_index'::text || v_steps; end if;
  end if;

  insert into public.deletion_jobs(user_id,target_type,target_id,manifest,remaining_steps)
    values(p_user_id,p_type,p_target_id,
      jsonb_build_object('paths',v_paths,'persona_id',v_persona_id,'owner_id',p_user_id),v_steps)
    returning * into result;
  update public.deletion_jobs set parent_job_id = result.id, lease_token = null where id = any(v_children);
  update public.records set status = 'deleting' where id = any(v_record_ids) and status <> 'deleting';
  if p_type <> 'record' then
    update public.personas set status = 'deleting' where id = any(v_persona_ids) and status <> 'deleting';
  end if;
  return result;
end;
$$;

create or replace function public.request_record_deletion(p_user_id uuid, p_record_id uuid)
returns public.deletion_jobs language sql security invoker set search_path = '' as $$
  select replica_private.request_scoped_deletion(p_user_id, 'record', p_record_id)
$$;

create function public.request_persona_deletion(p_user_id uuid, p_persona_id uuid)
returns public.deletion_jobs language sql security invoker set search_path = '' as $$
  select replica_private.request_scoped_deletion(p_user_id, 'persona', p_persona_id)
$$;

create function public.request_account_deletion(p_user_id uuid)
returns public.deletion_jobs language sql security invoker set search_path = '' as $$
  select replica_private.request_scoped_deletion(p_user_id, 'account', p_user_id)
$$;

create or replace function replica_private.guard_record_delete() returns trigger
language plpgsql security invoker set search_path = '' as $$
begin
  if old.status <> 'deleting' or not exists(select 1 from public.deletion_jobs j
    where j.user_id = old.user_id and j.parent_job_id is null and j.status in ('pending','running','failed')
      and not ('storage' = any(j.remaining_steps))
      and ((j.target_type='record' and j.target_id=old.id)
        or (j.target_type='persona' and j.target_id=old.persona_id)
        or (j.target_type='account' and j.target_id=old.user_id))) then
    raise exception 'Delete Storage object via API before deleting record metadata' using errcode = '55000';
  end if;
  return old;
end;
$$;

create function replica_private.purge_deletion_rows(p_job public.deletion_jobs) returns void
language plpgsql security invoker set search_path = '' as $$
declare
  v_owner uuid := coalesce(p_job.user_id, (p_job.manifest->>'owner_id')::uuid,
    case when p_job.target_type = 'account' then p_job.target_id end);
  v_persona_ids uuid[];
  v_record_ids uuid[];
begin
  -- Auth cascade removes personas/sessions, and RESTRICT prevents it while records still exist.
  if v_owner is null then return; end if;
  select array(select id from public.personas where user_id=v_owner
    and (p_job.target_type='account' or (p_job.target_type='persona' and id=p_job.target_id)
      or (p_job.target_type='record' and id=coalesce(
        (select persona_id from public.records where id=p_job.target_id and user_id=v_owner),
        (p_job.manifest->>'persona_id')::uuid))) order by id for update) into v_persona_ids;
  if p_job.target_type = 'record' then
    v_record_ids := array[p_job.target_id];
  else
    select array(select id from public.records where user_id=v_owner and persona_id=any(v_persona_ids)
      order by id) into v_record_ids;
  end if;

  -- Pick the dependent profiles before removing the text and its provenance links.
  delete from public.style_profiles p using public.profile_sources s, public.record_text_versions v
    where p.id=s.profile_id and s.text_version_id=v.id and p.user_id=v_owner
      and s.user_id=v_owner and v.user_id=v_owner and v.record_id=any(v_record_ids);
  if to_regclass('public.personalization_snapshots') is not null then
    -- #134 adds these tables. Snapshot cascade removes attempts, nodes, indexes and bindings;
    -- the recorded chat turn itself remains when deleting a single record.
    delete from public.personalization_snapshots s where s.user_id=v_owner and (
      (p_job.target_type <> 'record' and s.persona_id=any(v_persona_ids))
      or exists(select 1 from jsonb_array_elements(s.manifest) u where u->>'record_id'=p_job.target_id::text
        and p_job.target_type='record'));
  end if;
  delete from public.records where user_id=v_owner and id=any(v_record_ids);
  if p_job.target_type <> 'record' then
    delete from public.personas where user_id=v_owner and id=any(v_persona_ids);
  end if;
end;
$$;

create function public.finish_deletion_step(
  p_job_id uuid, p_lease_token uuid, p_step text, p_ok boolean, p_error_code text
)
returns public.deletion_jobs language plpgsql security invoker set search_path = '' as $$
declare
  job public.deletion_jobs;
  v_owner uuid;
  v_paths jsonb;
  v_deadline timestamptz;
  v_now timestamptz;
  v_error text := p_error_code;
  v_next timestamptz;
  v_attempt integer;
  v_steps text[];
begin
  select * into job from public.deletion_jobs where id=p_job_id;
  if not found then raise exception 'Deletion job lease changed' using errcode='55000'; end if;
  -- A job may be absorbed while this call waits. Re-read its lease under lock.
  v_owner := coalesce(job.user_id,(job.manifest->>'owner_id')::uuid,
    case when job.target_type='account' then job.target_id end);
  if v_owner is not null then perform replica_private.lock_deletion_owner(v_owner); end if;
  select * into job from public.deletion_jobs
    where id=p_job_id and status='running' and parent_job_id is null and lease_token=p_lease_token
      and updated_at > clock_timestamp()-interval '5 minutes' for update;
  if not found then raise exception 'Deletion job lease changed' using errcode='55000'; end if;
  if p_ok is null or p_step is null or p_step is distinct from job.remaining_steps[1]
    or p_step not in ('storage','external_index','adapter','database','auth')
    or (p_ok and p_error_code is not null)
    or (not p_ok and (p_error_code is null or p_error_code not in (
      'storage_unavailable','storage_error','database_error','auth_error',
      'external_index_error','adapter_error','worker_interrupted'))) then
    raise exception 'Invalid deletion step result' using errcode='22023';
  end if;
  v_now := clock_timestamp();

  if p_ok and p_step='storage' then
    v_paths := replica_private.deletion_paths(job.manifest, v_now + interval '2 hours 5 minutes');
    if jsonb_array_length(v_paths)=0 or exists(select 1 from jsonb_array_elements(v_paths) e where
        e->>'write_deadline' is null or not isfinite((e->>'write_deadline')::timestamptz)
        or e->>'bucket_id' is distinct from 'replica-records'
        or e->>'object_path' is null
        or e->>'object_path' !~ '^([0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/){2}original$'
        or (v_owner is null and job.target_type <> 'record')
        or (v_owner is not null and split_part(e->>'object_path','/',1) <> v_owner::text)
        or (job.target_type = 'record' and split_part(e->>'object_path','/',2) <> job.target_id::text)
        or (job.target_type = 'persona' and e->>'persona_id' is distinct from job.target_id::text)) then
      v_error := 'storage_error';
    else
      select max((e->>'write_deadline')::timestamptz) into v_deadline from jsonb_array_elements(v_paths) e;
      if v_deadline > v_now then
        update public.deletion_jobs set status='pending', lease_token=null, next_attempt_at=v_deadline,
          last_error_code=null, manifest=manifest || jsonb_build_object('paths',v_paths)
          where id=job.id returning * into job;
        return job;
      end if;
      if exists(select 1 from storage.objects o join jsonb_array_elements(v_paths) e
          on o.bucket_id=e->>'bucket_id' and o.name=e->>'object_path') then
        v_error := 'storage_error';
      end if;
    end if;
  end if;

  if p_ok and p_step='auth' and (job.target_type <> 'account' or job.user_id is not null) then
    v_error := 'auth_error';
  end if;
  if p_ok and p_step='database' then
    if job.target_type not in ('record','persona','account') then
      raise exception 'Unsupported deletion target' using errcode='22023';
    end if;
    begin
      perform replica_private.purge_deletion_rows(job);
    exception when integrity_constraint_violation then
      -- The subtransaction rolls back all rows before recording a retryable failure.
      v_error := 'database_error';
    end;
  end if;
  if not p_ok or v_error is not null then
    v_attempt := job.auto_retry_count;
    if job.user_id is null then v_next := v_now + interval '30 minutes';
    elsif v_attempt < 3 then
      v_attempt := v_attempt + 1;
      v_next := v_now + (array[interval '1 minute',interval '5 minutes',interval '30 minutes'])[v_attempt];
    end if;
    update public.deletion_jobs set status=case when v_next is null then 'failed' else 'pending' end,
      lease_token=null, next_attempt_at=v_next, auto_retry_count=v_attempt, last_error_code=v_error
      where id=job.id returning * into job;
    return job;
  end if;

  if p_step='database' then
    update public.deletion_jobs set status='completed', remaining_steps='{}', manifest='{}', lease_token=null,
      next_attempt_at=null, last_error_code=null, finished_at=clock_timestamp() where parent_job_id=job.id;
  end if;
  v_steps := job.remaining_steps[2:cardinality(job.remaining_steps)];
  update public.deletion_jobs set remaining_steps=v_steps,
    status=case when cardinality(v_steps)=0 then 'completed' else 'running' end,
    manifest=case when cardinality(v_steps)=0 then '{}'::jsonb else manifest end,
    finished_at=case when cardinality(v_steps)=0 then clock_timestamp() else null end,
    lease_token=case when cardinality(v_steps)=0 then null else lease_token end,
    next_attempt_at=null,last_error_code=null
    where id=job.id returning * into job;
  return job;
end;
$$;

revoke all on function public.register_record_upload(uuid,uuid,timestamptz),
  public.request_persona_deletion(uuid,uuid), public.request_account_deletion(uuid),
  public.finish_deletion_step(uuid,uuid,text,boolean,text) from public,anon,authenticated;
grant execute on function public.register_record_upload(uuid,uuid,timestamptz),
  public.request_persona_deletion(uuid,uuid), public.request_account_deletion(uuid),
  public.finish_deletion_step(uuid,uuid,text,boolean,text) to service_role;
revoke all on function replica_private.lock_deletion_owner(uuid),
  replica_private.deletion_paths(jsonb,timestamptz), replica_private.guard_deletion_insert(),
  replica_private.request_scoped_deletion(uuid,text,uuid), replica_private.purge_deletion_rows(public.deletion_jobs)
  from public,anon,authenticated;
grant execute on function replica_private.lock_deletion_owner(uuid),
  replica_private.deletion_paths(jsonb,timestamptz), replica_private.guard_deletion_insert(),
  replica_private.request_scoped_deletion(uuid,text,uuid), replica_private.purge_deletion_rows(public.deletion_jobs)
  to service_role;

notify pgrst, 'reload schema';
commit;
