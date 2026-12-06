-- Synthetic owner isolation and selective purge at the real record delete boundary.
begin;
insert into auth.users(id) values ('00000000-0000-4000-8000-000000000131'),('00000000-0000-4000-8000-000000000132');
set local role service_role;
do $$
declare owner_id uuid:='00000000-0000-4000-8000-000000000131';
  other_id uuid:='00000000-0000-4000-8000-000000000132';
  p uuid:=gen_random_uuid(); other_p uuid:=gen_random_uuid();
  s uuid:=gen_random_uuid(); other_s uuid:=gen_random_uuid();
  deleted uuid:=gen_random_uuid(); retained uuid:=gen_random_uuid();
  only_turn uuid:=gen_random_uuid(); mixed_turn uuid:=gen_random_uuid(); foreign_turn uuid:=gen_random_uuid();
  removed jsonb; kept jsonb; foreign_original jsonb;
begin
  insert into public.personas(id,user_id,name) values(p,owner_id,'owner'),(other_p,other_id,'other');
  insert into public.chat_sessions(id,user_id,persona_id,ai_notice_ack_at)
    values(s,owner_id,p,now()),(other_s,other_id,other_p,now());
  insert into public.records(id,user_id,persona_id,kind,original_name,object_path,mime_type,status,consent_at,consent_version)
    values(deleted,owner_id,p,'text','removed.txt',owner_id||'/'||deleted||'/original','text/plain','ready',now(),'fixture'),
          (retained,owner_id,p,'text','retained.txt',owner_id||'/'||retained||'/original','text/plain','ready',now(),'fixture');
  removed:=jsonb_build_object('record_id',deleted,'file_name','removed.txt','date','2026-01-01','excerpt','deleted excerpt');
  kept:=jsonb_build_object('record_id',retained,'file_name','retained.txt','date','2026-01-01','excerpt','retained excerpt');
  foreign_original:=jsonb_build_object('status','available','items',jsonb_build_array(removed));
  -- The foreign row deliberately has a colliding sentinel ID to prove the owner filter.
  insert into public.chat_turns(id,user_id,session_id,input_mode,question,question_status,answer,answer_status,evidence)
    values(only_turn,owner_id,s,'text','question','done','answer','done',foreign_original),
      (mixed_turn,owner_id,s,'text','question','done','answer','done',
        jsonb_build_object('status','available','items',jsonb_build_array(removed,kept))),
      (foreign_turn,other_id,other_s,'text','question','done','answer','done',foreign_original);
  perform public.request_record_deletion(owner_id,deleted);
  update public.deletion_jobs set remaining_steps=array['database'] where target_id=deleted and user_id=owner_id;
  delete from public.records where id=deleted and user_id=owner_id;
  if (select evidence from public.chat_turns where id=only_turn) is distinct from '{"status":"none","items":[]}'::jsonb
    then raise exception 'Deleted record evidence is still stored'; end if;
  if (select evidence from public.chat_turns where id=mixed_turn) is distinct from
    jsonb_build_object('status','available','items',jsonb_build_array(kept))
    then raise exception 'Unrelated evidence was removed'; end if;
  if (select evidence from public.chat_turns where id=foreign_turn) is distinct from foreign_original
    then raise exception 'Another user evidence was changed'; end if;
end;
$$;
rollback;
