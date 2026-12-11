-- Run on a disposable DB. The transaction rolls back all synthetic data.
begin;
insert into auth.users(id) values ('d1230000-0000-4000-8000-000000000011'),
  ('d1230000-0000-4000-8000-000000000012');
create table public.synthetic_delete_blocker(record_id uuid references public.records(id) on delete restrict);
grant select, insert, delete on public.synthetic_delete_blocker to service_role;
set local role service_role;

do $$
declare
  u uuid := 'd1230000-0000-4000-8000-000000000011';
  other_user uuid := 'd1230000-0000-4000-8000-000000000012';
  p uuid := gen_random_uuid(); other_p uuid := gen_random_uuid(); removed_p uuid := gen_random_uuid();
  r uuid := gen_random_uuid(); keep uuid := gen_random_uuid();
  legacy_record uuid := gen_random_uuid();
  v uuid := gen_random_uuid(); v_keep uuid := gen_random_uuid();
  profile_id uuid := gen_random_uuid(); keep_profile uuid := gen_random_uuid();
  snapshot_id uuid := gen_random_uuid(); keep_snapshot uuid := gen_random_uuid();
  build_id uuid := gen_random_uuid(); keep_build uuid := gen_random_uuid();
  session_id uuid := gen_random_uuid(); turn_id uuid := gen_random_uuid();
  a public.deletion_jobs; child public.deletion_jobs; j public.deletion_jobs;
  exp timestamptz := clock_timestamp()+interval '2 hours';
  path text := u::text || '/' || r::text || '/original';
begin
  insert into public.personas(id,user_id,name) values(p,u,'synthetic'),(other_p,other_user,'unrelated');
  insert into public.records(id,user_id,persona_id,kind,original_name,mime_type,object_path)
    values(r,u,p,'text','synthetic.txt','text/plain',path),
          (keep,u,p,'text','unrelated.txt','text/plain',u::text||'/'||keep::text||'/original');
  insert into public.record_text_versions(id,user_id,persona_id,record_id,revision,content)
    values(v,u,p,r,1,'synthetic former source'),(v_keep,u,p,keep,1,'synthetic unrelated source');
  insert into public.style_profiles(id,user_id,persona_id,version,source_revision,content,model_name,status)
    values(profile_id,u,p,1,0,'{"synthetic":true}','model','stale'),
          (keep_profile,u,p,2,0,'{"synthetic":true}','model','stale');
  insert into public.profile_sources(profile_id,text_version_id,user_id,persona_id)
    values(profile_id,v,u,p),(keep_profile,v_keep,u,p);
  if to_regclass('public.personalization_snapshots') is not null then
    insert into public.personalization_snapshots(id,user_id,persona_id,source_stamp,source_revision,masking_policy_version,manifest)
      select t.id,u,p,q.source_stamp,q.data_revision,'synthetic',jsonb_build_array(jsonb_build_object('record_id',t.record_id))
      from public.personas q cross join (values (snapshot_id,r),(keep_snapshot,keep)) t(id,record_id) where q.id=p;
    insert into public.record_index_builds(id,user_id,persona_id,snapshot_id,embedding_model,embedding_revision,dimensions)
      values(build_id,u,p,snapshot_id,'synthetic','v1',2),(keep_build,u,p,keep_snapshot,'synthetic','v1',2);
  end if;
  insert into public.chat_sessions(id,user_id,persona_id,ai_notice_ack_at) values(session_id,u,p,now());
  perform public.create_chat_turn(u,session_id,turn_id,'text','synthetic stored conversation');
  if (public.register_record_upload(u,r,exp)).upload_signature_expires_at is distinct from exp
    or (public.register_record_upload(u,r,exp-interval '1 minute')).upload_signature_expires_at is distinct from exp
  then raise exception 'Signature expiry did not preserve the maximum'; end if;
  begin
    perform public.register_record_upload(other_user,r,exp);
    raise exception 'Foreign registration succeeded';
  exception when sqlstate 'P0002' then null;
  end;
  a := public.request_record_deletion(u,r);
  if (a.manifest#>>'{paths,0,write_deadline}')::timestamptz is distinct from exp+interval '5 minutes'
  then raise exception 'Storage write boundary does not match registered expiry'; end if;
  begin
    perform public.register_record_upload(u,r,exp+interval '1 minute');
    raise exception 'A signature was registered after deletion began';
  exception when sqlstate 'P0002' then null;
  end;
  begin
    delete from public.records where id=r;
    raise exception 'Old metadata delete bypassed Storage';
  exception when sqlstate '55000' then null;
  end;
  j := public.claim_deletion_job(a.id);
  begin
    perform public.finish_deletion_step(j.id,j.lease_token,'database',true,null);
    raise exception 'Worker skipped Storage';
  exception when invalid_parameter_value then null;
  end;
  j := public.finish_deletion_step(j.id,j.lease_token,'storage',true,null);
  if j.status is distinct from 'pending' or j.next_attempt_at is distinct from exp+interval '5 minutes'
    or j.last_error_code is not null or j.lease_token is not null or j.auto_retry_count <> 0
  then raise exception 'Waiting for Storage was reported as incomplete/error incorrectly'; end if;
  -- Advance the synthetic deadline and simulate an object still present after waiting.
  update public.deletion_jobs set manifest=jsonb_set(manifest,'{paths,0,write_deadline}',to_jsonb(now()-interval '1 hour')),
    next_attempt_at=null where id=a.id;
  insert into storage.objects(bucket_id,name) values('replica-records',path);
  j := public.claim_deletion_job(a.id);
  j := public.finish_deletion_step(j.id,j.lease_token,'storage',true,null);
  if j.status is distinct from 'pending' or j.last_error_code is distinct from 'storage_error'
    or j.auto_retry_count <> 1 or j.remaining_steps[1] is distinct from 'storage'
  then raise exception 'A still-present object allowed Storage completion'; end if;
  -- Only the local synthetic DB uses direct Storage metadata writes.
  delete from storage.objects where bucket_id='replica-records' and name=path;
  update public.deletion_jobs set next_attempt_at=null where id=j.id;
  j := public.claim_deletion_job(a.id);
  j := public.finish_deletion_step(j.id,j.lease_token,'storage',true,null);
  insert into public.synthetic_delete_blocker values(r);
  j := public.finish_deletion_step(j.id,j.lease_token,'database',true,null);
  if j.last_error_code is distinct from 'database_error' or j.remaining_steps is distinct from array['database']
    or not exists(select 1 from public.style_profiles where id=profile_id)
  then raise exception 'Database failure did not roll back and retain the pending step'; end if;
  delete from public.synthetic_delete_blocker where record_id=r;
  update public.deletion_jobs set next_attempt_at=null where id=j.id;
  j := public.claim_deletion_job(a.id);
  j := public.finish_deletion_step(j.id,j.lease_token,'database',true,null);
  if j.status is distinct from 'completed' or j.manifest <> '{}'::jsonb or cardinality(j.remaining_steps)<>0
    or exists(select 1 from public.records where id=r)
    or exists(select 1 from public.record_text_versions where id=v)
    or exists(select 1 from public.style_profiles where id=profile_id)
    or not exists(select 1 from public.style_profiles where id=keep_profile)
    or not exists(select 1 from public.chat_turns where id=turn_id)
  then raise exception 'Record-only deletion failed or removed unrelated data'; end if;
  if to_regclass('public.personalization_snapshots') is not null then
    if exists(select 1 from public.personalization_snapshots s where s.id=snapshot_id)
      or exists(select 1 from public.record_index_builds b where b.id=build_id)
      or not exists(select 1 from public.personalization_snapshots s where s.id=keep_snapshot)
      or not exists(select 1 from public.record_index_builds b where b.id=keep_build)
    then raise exception 'Record deletion did not limit personalized artifacts to the affected source'; end if;
  end if;
  begin
    insert into public.records(id,user_id,persona_id,kind,original_name,mime_type,object_path)
      values(r,u,p,'text','reuse.txt','text/plain',path);
    raise exception 'Deleted record reused an old Storage path';
  exception when sqlstate 'P0002' then null;
  end;

  insert into public.personas(id,user_id,name) values(removed_p,other_user,'synthetic standalone persona');
  insert into public.records(id,user_id,persona_id,kind,original_name,mime_type,object_path)
    values(legacy_record,other_user,removed_p,'text','legacy.txt','text/plain',other_user::text||'/'||legacy_record::text||'/original');
  a := public.request_record_deletion(other_user,legacy_record);
  -- Simulate a job queued by the first migration, whose manifest had no deadline.
  update public.deletion_jobs set manifest=(manifest->'paths'->0)-'write_deadline'-'owner_id' where id=a.id;
  j := public.claim_deletion_job(a.id);
  j := public.finish_deletion_step(j.id,j.lease_token,'storage',true,null);
  if j.status is distinct from 'pending' or j.next_attempt_at < now()+interval '2 hours 5 minutes'
    or (j.manifest#>>'{paths,0,write_deadline}')::timestamptz is distinct from j.next_attempt_at
  then raise exception 'Converted legacy job lost its conservative write boundary'; end if;
  a := public.request_persona_deletion(other_user,removed_p);
  if (a.manifest#>>'{paths,0,write_deadline}')::timestamptz < j.next_attempt_at then
    raise exception 'Persona job shortened the absorbed write boundary';
  end if;
  update public.deletion_jobs set manifest=jsonb_set(manifest,'{paths,0,write_deadline}',to_jsonb(now()-interval '1 hour'))
    where id=a.id;
  j := public.claim_deletion_job(a.id);
  j := public.finish_deletion_step(j.id,j.lease_token,'storage',true,null);
  j := public.finish_deletion_step(j.id,j.lease_token,'database',true,null);
  if j.status is distinct from 'completed' then raise exception 'Standalone persona job did not complete'; end if;
  begin
    insert into public.personas(id,user_id,name) values(removed_p,other_user,'reuse');
    raise exception 'Deleted persona reused an old ID';
  exception when sqlstate 'P0002' then null;
  end;

  child := public.request_record_deletion(u,keep);
  child := public.claim_deletion_job(child.id);
  a := public.request_persona_deletion(u,p);
  if (select parent_job_id from public.deletion_jobs where id=child.id) is distinct from a.id
    or (select lease_token from public.deletion_jobs where id=child.id) is not null
  then raise exception 'Parent did not absorb in-progress record deletion'; end if;
  j := public.request_account_deletion(u);
  if (select parent_job_id from public.deletion_jobs where id=child.id) is distinct from j.id
    or (select parent_job_id from public.deletion_jobs where id=a.id) is distinct from j.id
    or jsonb_array_length(j.manifest->'paths')<>1
  then raise exception 'Account deletion did not flatten and preserve the path'; end if;
  begin
    perform public.finish_deletion_step(child.id,child.lease_token,'storage',true,null);
    raise exception 'Absorbed worker could still advance the job';
  exception when sqlstate '55000' then null;
  end;
  begin
    insert into public.personas(user_id,name) values(u,'new during delete');
    raise exception 'A new persona was created during account deletion';
  exception when sqlstate 'P0002' then null;
  end;

  update public.deletion_jobs set manifest=jsonb_set(manifest,'{paths,0,write_deadline}',to_jsonb(now()-interval '1 hour'))
    where id=j.id;
  j := public.claim_deletion_job(j.id);
  j := public.finish_deletion_step(j.id,j.lease_token,'storage',true,null);
  j := public.finish_deletion_step(j.id,j.lease_token,'database',true,null);
  if j.remaining_steps is distinct from array['auth'] or j.status is distinct from 'running'
    or exists(select 1 from public.personas where user_id=u)
    or exists(select 1 from public.chat_turns where id=turn_id)
    or not exists(select 1 from public.personas where id=other_p)
    or exists(select 1 from public.deletion_jobs where parent_job_id=j.id and (status<>'completed' or manifest<>'{}'))
  then raise exception 'Account database phase did not clean or complete child jobs safely'; end if;
  j := public.finish_deletion_step(j.id,j.lease_token,'auth',true,null);
  if j.status is distinct from 'pending' or j.last_error_code is distinct from 'auth_error'
  then raise exception 'Account completed while Auth user still exists'; end if;
  perform set_config('replica.test.account_delete_job',j.id::text,true);
end $$;

reset role;
delete from auth.users where id='d1230000-0000-4000-8000-000000000011';
set local role service_role;
do $$
declare j public.deletion_jobs; target uuid:=current_setting('replica.test.account_delete_job')::uuid;
begin
  update public.deletion_jobs set next_attempt_at=null where id=target;
  j := public.claim_deletion_job(target);
  if j.user_id is not null then raise exception 'Auth deletion did not orphan the job'; end if;
  j := public.finish_deletion_step(j.id,j.lease_token,'auth',true,null);
  if j.status is distinct from 'completed' or j.manifest<>'{}' or j.finished_at is null
  then raise exception 'Account could not finalize after Auth removal'; end if;
end $$;
rollback;
