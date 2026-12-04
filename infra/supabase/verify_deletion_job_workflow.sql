-- Run with a database owner after the workflow migration. All fixtures roll back.
begin;
insert into auth.users(id) values ('d1230000-0000-4000-8000-000000000001'),
                                  ('d1230000-0000-4000-8000-000000000002');

set local role service_role;
do $$
declare
  owner uuid := 'd1230000-0000-4000-8000-000000000001';
  other_user uuid := 'd1230000-0000-4000-8000-000000000002';
  persona uuid := gen_random_uuid();
  record_id uuid := gen_random_uuid();
  recovery_id uuid := gen_random_uuid();
  child_id uuid := gen_random_uuid();
  delayed_id uuid := gen_random_uuid();
  retry_id uuid := gen_random_uuid();
  orphan_id uuid := gen_random_uuid();
  queued public.deletion_jobs;
  claimed public.deletion_jobs;
  next_job public.deletion_jobs;
begin
  insert into public.personas(id,user_id,name) values (persona,owner,'synthetic deletion target');
  insert into public.records(id,user_id,persona_id,kind,original_name,mime_type,object_path)
  values (record_id,owner,persona,'text','synthetic.txt','text/plain',owner::text||'/'||record_id::text||'/original');
  queued := public.request_record_deletion(owner,record_id);
  if queued.manifest->>'persona_id' is distinct from persona::text
    or (select status from public.records where id=record_id) is distinct from 'deleting'
  then raise exception 'Record deletion did not capture and hide its target'; end if;
  perform set_config('replica.test.deletion_job',queued.id::text,true);
  begin
    perform public.request_record_deletion(other_user,record_id);
    raise exception 'Foreign account could repeat deletion';
  exception when sqlstate 'P0002' then null;
  end;

  -- Use the existing row-deletion guard to represent a worker that already removed
  -- the object and metadata but lost the response before the job was completed.
  update public.deletion_jobs set remaining_steps=array['database'] where id=queued.id;
  delete from public.records where id=record_id;
  if (public.request_record_deletion(owner,record_id)).id is distinct from queued.id
  then raise exception 'Retry after row removal did not return the original job'; end if;

  claimed := public.claim_deletion_job(queued.id);
  if claimed.status is distinct from 'running' or claimed.lease_token is null or claimed.attempt_count <> 1
    or (public.claim_deletion_job(queued.id)).id is not null
  then raise exception 'First claim was not exclusive'; end if;
  if (public.heartbeat_deletion_job(queued.id,claimed.lease_token)).lease_token is distinct from claimed.lease_token
  then raise exception 'Current worker could not keep the lease'; end if;
  begin
    perform public.heartbeat_deletion_job(queued.id,gen_random_uuid());
    raise exception 'Foreign lease refreshed the job';
  exception when sqlstate '55000' then null;
  end;

  insert into public.deletion_jobs(id,user_id,target_type,target_id,status,updated_at,lease_token,attempt_count)
  values (recovery_id,owner,'record',gen_random_uuid(),'running',clock_timestamp()-interval '6 minutes',claimed.lease_token,2);
  next_job := public.claim_deletion_job(recovery_id);
  if next_job.attempt_count <> 3 or next_job.lease_token is null or next_job.lease_token = claimed.lease_token
  then raise exception 'Stale worker was not replaced'; end if;

  insert into public.deletion_jobs(id,user_id,target_type,target_id,status,parent_job_id,next_attempt_at,auto_retry_count)
  values (child_id,owner,'record',gen_random_uuid(),'failed',queued.id,null,3),
         (delayed_id,owner,'record',gen_random_uuid(),'pending',null,clock_timestamp()+interval '10 minutes',1),
         (retry_id,owner,'record',gen_random_uuid(),'failed',null,null,3),
         (orphan_id,null,'account',gen_random_uuid(),'failed',null,null,3);
  if (public.claim_deletion_job(child_id)).id is not null or (public.claim_deletion_job(delayed_id)).id is not null
    or (public.claim_deletion_job(retry_id)).id is not null
  then raise exception 'Absorbed, scheduled or still-owned failed work was claimed'; end if;
  if (public.retry_deletion_job(owner,child_id)).status is distinct from 'failed'
  then raise exception 'Absorbed child was restarted'; end if;
  begin
    perform public.retry_deletion_job(other_user,retry_id);
    raise exception 'Foreign account retried a deletion';
  exception when sqlstate 'P0002' then null;
  end;
  next_job := public.retry_deletion_job(owner,retry_id);
  if next_job.status is distinct from 'pending' or next_job.auto_retry_count <> 0
    or next_job.remaining_steps is distinct from array['storage','database']::text[]
  then raise exception 'Retry lost remaining steps or did not reset the retry budget'; end if;
  next_job := public.claim_deletion_job(orphan_id);
  if next_job.status is distinct from 'running' or next_job.auto_retry_count <> 0
  then raise exception 'Orphaned failed work was not recovered'; end if;
end $$;

set local role authenticated;
set local request.jwt.claim.sub = 'd1230000-0000-4000-8000-000000000002';
do $$
begin
  if exists (select 1 from public.deletion_jobs where id=current_setting('replica.test.deletion_job')::uuid)
  then raise exception 'Foreign deletion job exposed by RLS'; end if;
  if has_column_privilege(current_user,'public.deletion_jobs','lease_token','select')
    or has_function_privilege(current_user,'public.claim_deletion_job(uuid)','execute')
    or has_function_privilege(current_user,'public.heartbeat_deletion_job(uuid,uuid)','execute')
    or has_function_privilege(current_user,'public.retry_deletion_job(uuid,uuid)','execute')
  then raise exception 'Worker credentials or RPC exposed to the app'; end if;
end $$;
rollback;
