begin;
-- Run against an isolated database; all fixtures roll back.
insert into auth.users(id) values ('00000000-0000-4000-a000-000000000197');
set local role service_role;
do $$
declare
  owner_id uuid:='00000000-0000-4000-a000-000000000197';
  persona uuid:=gen_random_uuid();
  rec uuid;
  ver uuid;
  j public.personalization_jobs;
  runtime jsonb:='{"model":"fixture","tokenizer":"t","template":"v"}';
  snap jsonb;
  unit jsonb;
  payload jsonb;
  ranges jsonb;
  ident uuid;
  kept uuid;
  dropped uuid;
  skipped_record uuid;
  included_record uuid;
  request uuid;
  profile jsonb:='{"schema_version":1,"speech_style":{"tone":[],"address_terms":[],"sentence_endings":[],"frequent_expressions":[]},"conversation_habits":[],"limitations":[]}';
  receipt jsonb;
  pos integer:=0;
  invalid_payload jsonb;
  analysis_status jsonb;
begin
  insert into public.personas(id,user_id,name) values(persona,owner_id,'skip fixture');
  for i in 1..5 loop
    rec:=gen_random_uuid();
    ver:=gen_random_uuid();
    insert into public.records(id,user_id,persona_id,kind,original_name,object_path,mime_type,status,consent_at,consent_version)
      values(rec,owner_id,persona,'text','fixture.txt',owner_id||'/'||rec||'/original','text/plain','ready',now(),'fixture');
    insert into public.record_text_versions(id,user_id,persona_id,record_id,revision,content)
      values(ver,owner_id,persona,rec,1,'abc');
    perform public.confirm_record_text_v2(owner_id,ver,'plain','[{"start":0,"end":3}]','{}');
  end loop;
  perform public.enqueue_personalization_job(owner_id,persona,null,clock_timestamp()+interval '1 hour');
  j:=public.claim_personalization_job(60);
  if j.persona_id is distinct from persona then raise exception 'Wrong claim'; end if;
  snap:=public.run_personalization_step(j.operation_id,1,'snapshot',
    jsonb_build_object('runtime',runtime,'masking_policy_version','fixture'));
  perform public.run_personalization_step(j.operation_id,1,'start_index','{"model":"local","revision":"r1","dimensions":2}');
  for unit in select value from jsonb_array_elements(snap->'manifest') loop
    ranges:=jsonb_build_array(jsonb_build_object('unit_id',unit->>'id','start',0,'end',3));
    perform public.run_personalization_step(j.operation_id,1,'append_index',jsonb_build_object('chunks',
      jsonb_build_array(jsonb_build_object('id',gen_random_uuid(),'content','abc','chunk_no',pos,
        'embedding','[1,0]'::jsonb,'coverage',ranges))));
    pos:=pos+1;
  end loop;
  perform public.run_personalization_step(j.operation_id,1,'activate_index','{}');
  pos:=0;
  for unit in select value from jsonb_array_elements(snap->'manifest') loop
    ident:=gen_random_uuid();
    request:=gen_random_uuid();
    ranges:=jsonb_build_array(jsonb_build_object('unit_id',unit->>'id','start',0,'end',3));
    payload:=jsonb_build_object('node_id',ident,'request_id',request,'kind','analyze','ranges',ranges,'children','[]'::jsonb);
    perform public.run_personalization_step(j.operation_id,1,'start_node',payload);
    perform public.run_personalization_step(j.operation_id,1,'begin_send',payload);
    pos:=pos+1;
    if pos=1 then
      dropped:=(unit->>'id')::uuid;
      skipped_record:=(unit->>'record_id')::uuid;
      for invalid_payload in select value from jsonb_array_elements('[
        {"http_status":502,"error_code":"INFERENCE_FAILED"},
        {"http_status":503,"error_code":"INFERENCE_FAILED"},
        {"http_status":504,"error_code":"INFERENCE_FAILED"},
        {"http_status":500,"error_code":"OTHER"},
        {"http_status":500}
      ]'::jsonb) loop
        begin
          perform public.run_personalization_step(j.operation_id,1,'skip_inference_node',
            payload||invalid_payload);
          raise exception 'Unexpected inference skip';
        exception when sqlstate '22023' then
                    if sqlerrm <> 'Invalid inference skip' then raise; end if;
        end;
      end loop;
      perform public.run_personalization_step(j.operation_id,1,'skip_inference_node',
        payload||'{"http_status":500,"error_code":"INFERENCE_FAILED"}');
      continue;
    end if;
    perform public.run_personalization_step(j.operation_id,1,'finish_node',payload||jsonb_build_object(
      'status','done','runtime',runtime,'content',profile,'model_name','fixture'));
    if kept is null then kept:=ident; included_record:=(unit->>'record_id')::uuid; continue; end if;
    payload:=jsonb_build_object('node_id',gen_random_uuid(),'request_id',gen_random_uuid(),'kind','merge',
      'ranges','[]'::jsonb,'children',jsonb_build_array(kept,ident));
    perform public.run_personalization_step(j.operation_id,1,'start_node',payload);
    perform public.run_personalization_step(j.operation_id,1,'begin_send',payload);
    perform public.run_personalization_step(j.operation_id,1,'finish_node',payload||jsonb_build_object(
      'status','done','runtime',runtime,'content',profile,'model_name','fixture'));
    kept:=(payload->>'node_id')::uuid;
  end loop;
  payload:=jsonb_build_object('root_node_id',kept);
  perform public.run_personalization_step(j.operation_id,1,'reserve_publish',payload);
  perform public.run_personalization_step(j.operation_id,1,'publish',payload);
  receipt:=public.run_personalization_step(j.operation_id,1,'result','{}');
  if receipt->>'publication_state' is distinct from 'committed'
    or (receipt#>>'{skips,0,utterances,0,utterance_id}')::uuid is distinct from dropped
    or receipt#>>'{skips,0,label}' is distinct from 'INFERENCE_FAILED'
    or (select count(*) from public.profile_sources where profile_id=(receipt->>'profile_id')::uuid)<>4
    then raise exception 'Incorrect partial-publication provenance'; end if;
  perform public.finish_personalization_job(j.operation_id,1,'succeeded');
  analysis_status:=public.get_personalization_status(owner_id,persona,j.operation_id)->'analysis';
  if analysis_status->>'status' is distinct from 'succeeded'
    or analysis_status->'skips' is distinct from receipt->'skips'
    then raise exception 'Status does not retain partial-publication provenance'; end if;
  if public.get_record_reflection(owner_id,skipped_record) is distinct from 'failed' then
    raise exception 'Completely skipped record has no terminal reflection state'; end if;
  if public.get_record_reflection(owner_id,included_record) is distinct from 'reflected' then
    raise exception 'Included record lost reflected state'; end if;
  raise notice 'E4_SKIP_DB_OK';
end;
$$;
rollback;
