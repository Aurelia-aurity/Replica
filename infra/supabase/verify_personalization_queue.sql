-- No network or model. Exercise the real authorization and transition owners.
begin;
insert into auth.users(id) values('00000000-0000-4000-a000-000000000113'),('00000000-0000-4000-a000-000000000114');
set local role service_role;
do $$
declare
  u uuid:='00000000-0000-4000-a000-000000000113'; p uuid:=gen_random_uuid(); r uuid:=gen_random_uuid();
  v uuid:=gen_random_uuid(); alias uuid:=gen_random_uuid(); node uuid:=gen_random_uuid(); req uuid:=gen_random_uuid();
  j public.personalization_jobs; new_job jsonb; replay jsonb; snap jsonb; chunk jsonb; node_input jsonb;
  bind jsonb:='{"runtime":{"model":"m","tokenizer":"t","template":"v"},"masking_policy_version":"fixture"}';
  until_at timestamptz:=clock_timestamp()+interval '1 hour'; result jsonb;
  u2 uuid:='00000000-0000-4000-a000-000000000114'; p2 uuid:=gen_random_uuid(); r2 uuid:=gen_random_uuid();
  v2 uuid:=gen_random_uuid(); mutation text; action text; role_name text; fn regprocedure; relation regclass;
begin
  insert into public.personas(id,user_id,name) values(p,u,'queue fixture');
  insert into public.records(id,user_id,persona_id,kind,original_name,object_path,mime_type,status,consent_at,consent_version)
    values(r,u,p,'text','fixture.txt',u::text||'/'||r::text||'/original','text/plain','ready',now(),'fixture');
  insert into public.record_text_versions(id,user_id,persona_id,record_id,revision,content) values(v,u,p,r,1,'abc');
  perform public.confirm_record_text_v2(u,v,'plain','[{"start":0,"end":3}]','{}');
  new_job:=public.enqueue_personalization_job(u,p,null,until_at);
  insert into public.personas(id,user_id,name) values(p2,u2,'second synthetic user');
  begin
    perform public.enqueue_personalization_job(u2,p,null,until_at);
    raise exception 'Foreign enqueue';
  exception when no_data_found then null; end;
  begin
    perform public.get_personalization_status(u2,p);
    raise exception 'Foreign status';
  exception when no_data_found then null; end;
  begin
    perform public.enqueue_personalization_job(u2,p2,(new_job#>>'{job,operation_id}')::uuid,until_at);
    raise exception 'Cross-owner operation reuse';
  exception when sqlstate '55000' then null; end;
  replay:=public.enqueue_personalization_job(u,p,alias,until_at);
  if replay->'created'<>'false' or replay->'job'<>new_job->'job' then raise exception 'Duplicate queue'; end if;
  begin
    update public.personalization_jobs set deadline=clock_timestamp()-interval '1 second' where persona_id=p;
    result:=public.get_personalization_status(u,p);
    if result#>>'{analysis,status}' is distinct from 'failed'
      or (public.claim_personalization_job(30)).operation_id is not null then
      raise exception 'G2: unclaimed deadline left inconsistent app state';
    end if;
    raise exception 'Restore unclaimed fixture' using errcode='P1299';
  exception when sqlstate 'P1299' then null; end;
  j:=public.claim_personalization_job(60);
  if j.generation<>1 or (public.claim_personalization_job(60)).operation_id is not null then raise exception 'Double claim'; end if;
  perform public.renew_personalization_job(j.operation_id,1,60);
  snap:=public.run_personalization_step(j.operation_id,1,'snapshot',bind);
  perform public.run_personalization_step(j.operation_id,1,'start_index','{"model":"local","revision":"r1","dimensions":2}');
  begin
    perform public.run_personalization_step(j.operation_id,1,'reserve_publish',jsonb_build_object('root_node_id',node));
    begin
      perform public.run_personalization_step(j.operation_id,1,'publish',jsonb_build_object('root_node_id',node));
      raise exception 'Empty build activated';
    exception when sqlstate '55000' then
      if sqlerrm<>'Build does not cover the snapshot exactly once' then raise; end if;
    end;
    raise exception 'Restore build before chunk append' using errcode='P1299';
  exception when sqlstate 'P1299' then null; end;
  chunk:=jsonb_build_object('id',gen_random_uuid(),'content','abc','chunk_no',0,'embedding','[1,0]'::jsonb,
    'coverage',jsonb_build_array(jsonb_build_object('unit_id',snap->'manifest'->0->>'id','start',0,'end',3)));
  perform public.run_personalization_step(j.operation_id,1,'append_index',jsonb_build_object('chunks',jsonb_build_array(chunk)));
  node_input:=jsonb_build_object('node_id',node,'request_id',req,'kind','analyze','ranges',chunk->'coverage','children','[]'::jsonb);
  if public.run_personalization_step(j.operation_id,1,'start_node',node_input)->'send'<>'true' then raise exception 'Missing dispatch'; end if;
  -- Each subtransaction begins just after approval, with its source still current.
  foreach mutation in array array['delete','withdraw'] loop
    begin
      if mutation='delete' then perform public.request_record_deletion(u,r);
      else update public.records set status='uploaded',consent_scopes='{}',consent_at=null where id=r; end if;
      foreach action in array array['start_node','begin_send','begin_retry'] loop
        begin
          perform public.run_personalization_step(j.operation_id,1,action,node_input);
          raise exception 'Invalidated operation accepted: %',action;
        exception when sqlstate '55000' then
          if sqlerrm <> 'Lease or source changed' then raise; end if;
        end;
      end loop;
      raise exception 'Restore source' using errcode='P1299';
    exception when sqlstate 'P1299' then null; end;
  end loop;
  perform public.run_personalization_step(j.operation_id,1,'begin_send',node_input);
  begin
    perform public.run_personalization_step(j.operation_id,1,'begin_send',node_input);
    raise exception 'Double dispatch';
  exception when sqlstate '55000' then null; end;
  begin
    perform public.request_record_deletion(u,r);
    delete from public.personalization_snapshots where id=j.snapshot_id;
    if not exists(select from public.personalization_jobs where operation_id=j.operation_id
      and attempt is null and status='unknown' and lease_until is null) then raise exception 'Missing quarantine'; end if;
    begin
      perform public.get_profile_analysis_result(u,j.operation_id,1);
      raise exception 'Missing receipt treated as proof';
    exception when no_data_found then null; end;
    insert into public.records(id,user_id,persona_id,kind,original_name,object_path,mime_type,status,consent_at,consent_version)
      values(r2,u2,p2,'text','fixture.txt',u2::text||'/'||r2::text||'/original','text/plain','ready',now(),'fixture');
    insert into public.record_text_versions(id,user_id,persona_id,record_id,revision,content) values(v2,u2,p2,r2,1,'xyz');
    perform public.confirm_record_text_v2(u2,v2,'plain','[{"start":0,"end":3}]','{}');
    perform public.enqueue_personalization_job(u2,p2,null,until_at);
    -- Also reproduce a dangling historical row created before the cleanup trigger existed.
    update public.personalization_jobs set status='running',attempt=1,deadline=clock_timestamp(),lease_until=clock_timestamp()
      where operation_id=j.operation_id;
    if (public.claim_personalization_job(30)).user_id is distinct from u2
      or (public.claim_personalization_job(30)).operation_id is not null then raise exception 'Cleanup blocked another owner'; end if;
    raise exception 'Restore snapshot' using errcode='P1299';
  exception when sqlstate 'P1299' then null; end;
  begin
    update public.personalization_jobs set deadline=clock_timestamp(),lease_until=clock_timestamp() where operation_id=j.operation_id;
    update public.profile_analysis_attempts set deadline=clock_timestamp() where operation_id=j.operation_id;
    result:=public.get_personalization_status(u,p);
    if result#>>'{analysis,status}' is distinct from 'unknown' or not exists(select from public.profile_analysis_nodes
        where operation_id=j.operation_id and node_id=node and status='unknown')
      or public.get_profile_analysis_result(u,j.operation_id,1)->>'publication_state' is distinct from 'not_committed'
      or (public.claim_personalization_job(30)).operation_id is not null then
      raise exception 'G3: lost dispatch not closed independently of publication';
    end if;
    raise exception 'Restore sent fixture' using errcode='P1299';
  exception when sqlstate 'P1299' then null; end;
  -- A lost send acknowledgement gives NO second send after lease expiry.
  begin
    update public.personalization_jobs set lease_until=clock_timestamp() where operation_id=j.operation_id;
    j:=public.claim_personalization_job(60);
    result:=public.run_personalization_step(j.operation_id,j.generation,'start_node',node_input);
    if result->'send'<>'false' or result#>>'{node,status}'<>'unknown' then raise exception 'Unknown was resent'; end if;
    perform public.finish_personalization_job(j.operation_id,2,'unknown');
    if public.enqueue_personalization_job(u,p,null,until_at)->'created'<>'false' then raise exception 'Automatic retry'; end if;
    if public.enqueue_personalization_job(u,p,gen_random_uuid(),until_at)->'created'<>'true' then raise exception 'Manual retry missing'; end if;
    if public.enqueue_personalization_job(u,p,alias,until_at)#>>'{job,operation_id}'<>j.operation_id::text then raise exception 'Alias lost'; end if;
    raise exception 'Restore pending node' using errcode='P1299';
  exception when sqlstate 'P1299' then null; end;
  perform public.run_personalization_step(j.operation_id,1,'finish_node',node_input||
    jsonb_build_object('status','done','content','{"schema_version":1}'::jsonb,'runtime',bind->'runtime','model_name','m'));
  update public.personalization_jobs set lease_until=clock_timestamp() where operation_id=j.operation_id;
  j:=public.claim_personalization_job(60);
  perform public.run_personalization_step(j.operation_id,2,'reserve_publish',jsonb_build_object('root_node_id',node));
  -- Same completed root, reservation and current generation in all three cases.
  -- Roll the successful control back so the negative cases cannot reuse a receipt.
  begin
    perform public.run_personalization_step(j.operation_id,2,'publish',jsonb_build_object('root_node_id',node));
    if public.get_profile_analysis_result(u,j.operation_id,j.attempt)->>'publication_state' is distinct from 'committed'
      then raise exception 'Unchanged source control did not publish'; end if;
    raise exception 'Restore reserved root' using errcode='P1299';
  exception when sqlstate 'P1299' then null; end;
  foreach mutation in array array['delete','withdraw'] loop
    begin
      if mutation='delete' then perform public.request_record_deletion(u,r);
      else update public.records set status='uploaded',consent_scopes='{}',consent_at=null where id=r; end if;
      begin
        perform public.run_personalization_step(j.operation_id,2,'publish',jsonb_build_object('root_node_id',node));
        raise exception 'Reserved root published after %',mutation;
      exception when sqlstate '55000' then
        if sqlerrm <> 'Lease or source changed' then raise; end if;
      end;
      raise exception 'Restore reserved root' using errcode='P1299';
    exception when sqlstate 'P1299' then null; end;
  end loop;
  begin
    perform public.run_personalization_step(j.operation_id,1,'publish',jsonb_build_object('root_node_id',node));
    raise exception 'Stale generation published';
  exception when sqlstate '55000' then null; end;
  begin
    perform public.advance_personalization_source(u,p,j.source_stamp);
    perform public.run_personalization_step(j.operation_id,2,'publish',jsonb_build_object('root_node_id',node));
    raise exception 'Stale source published';
  exception when sqlstate '55000' then null; end;
  perform public.run_personalization_step(j.operation_id,2,'publish',jsonb_build_object('root_node_id',node));
  -- Lose publication response. Recover without a second publish.
  if public.run_personalization_step(j.operation_id,2,'result','{}')->>'publication_state'<>'committed' then raise exception 'Missing receipt'; end if;
  perform public.finish_personalization_job(j.operation_id,2,'succeeded');
  result:=public.get_personalization_status(u,p);
  if result->>'profile_state'<>'ready' or result#>>'{analysis,status}'<>'succeeded' then raise exception 'Bad projection'; end if;
  -- A prior usable pair exists for the same confirmed source stamp. Seed a
  -- deliberate re-analysis to isolate build/activation behavior from enqueue policy.
  declare old_context jsonb; refreshed jsonb; retry public.personalization_jobs;
  begin
    old_context:=public.read_persona_context(u,p,'local','r1','[1,0]'::extensions.vector,1,0);
    insert into public.personalization_jobs(user_id,persona_id,operation_id,source_stamp,deadline,created_at)
      values(u,p,gen_random_uuid(),j.source_stamp,until_at,clock_timestamp()+interval '1 second');
    retry:=public.claim_personalization_job(60);
    snap:=public.run_personalization_step(retry.operation_id,1,'snapshot',bind);
    perform public.run_personalization_step(retry.operation_id,1,'start_index','{"model":"local","revision":"r1","dimensions":2}');
    chunk:=jsonb_set(jsonb_set(chunk,'{id}',to_jsonb(gen_random_uuid())), '{coverage,0,unit_id}',snap->'manifest'->0->'id');
    perform public.run_personalization_step(retry.operation_id,1,'append_index',jsonb_build_object('chunks',jsonb_build_array(chunk)));
    node_input:=node_input||jsonb_build_object('ranges',chunk->'coverage','request_id',gen_random_uuid());
    perform public.run_personalization_step(retry.operation_id,1,'start_node',node_input);
    perform public.run_personalization_step(retry.operation_id,1,'begin_send',node_input);
    perform public.run_personalization_step(retry.operation_id,1,'finish_node',node_input||
      jsonb_build_object('status','failed','runtime',bind->'runtime','error_code','ai_failed'));
    perform public.finish_personalization_job(retry.operation_id,1,'failed');
    begin
      refreshed:=public.read_persona_context(u,p,'local','r1','[1,0]'::extensions.vector,1,0);
    exception when sqlstate '55000' then
      raise exception 'Failed re-analysis lost the previously published chat context';
    end;
    if refreshed is distinct from old_context then raise exception 'Failed re-analysis changed chat context'; end if;
    result:=public.get_personalization_status(u,p);
    if result->>'profile_state' is distinct from 'ready' or result#>>'{analysis,status}' is distinct from 'failed'
      then raise exception 'Usable prior profile masked the new analysis failure'; end if;
  end;
  foreach fn in array array[
    'public.enqueue_personalization_job(uuid,uuid,uuid,timestamptz)'::regprocedure,
    'public.claim_personalization_job(integer)','public.renew_personalization_job(uuid,bigint,integer)',
    'public.finish_personalization_job(uuid,bigint,text)','public.run_personalization_step(uuid,bigint,text,jsonb)',
    'public.get_personalization_status(uuid,uuid,uuid)','public.get_record_reflection(uuid,uuid)',
    'replica_private.lock_personalization_job(uuid,bigint)',
    'replica_private.profile_inference_skips(uuid,integer,uuid)',
    'replica_private.expire_personalization_job(uuid)','replica_private.quarantine_deleted_attempt()'] loop
    if not has_function_privilege('service_role',fn,'execute') then raise exception 'Service denied: %',fn; end if;
    foreach role_name in array array['anon','authenticated'] loop
      if has_function_privilege(role_name,fn,'execute') then raise exception 'Exposed function: %',fn; end if;
    end loop;
  end loop;
  foreach relation in array array['public.personalization_jobs'::regclass,'public.personalization_job_requests'] loop
    if not (select relrowsecurity from pg_class where oid=relation) then raise exception 'Queue RLS disabled: %',relation; end if;
    foreach role_name in array array['anon','authenticated'] loop
      if has_table_privilege(role_name,relation,'select,insert,update,delete,truncate,references,trigger') then
        raise exception 'Exposed queue relation: %',relation; end if;
    end loop;
    foreach action in array array['select','insert','update','delete'] loop
      if not has_table_privilege('service_role',relation,action) then raise exception 'Service denied: %',relation; end if;
    end loop;
  end loop;
end;
$$;
rollback;
