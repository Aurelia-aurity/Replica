-- No network or model. Exercise the real authorization and transition owners.
begin;
insert into auth.users(id) values('00000000-0000-4000-a000-000000000113'),('00000000-0000-4000-a000-000000000114');
set local role service_role;
do $$
declare
  u uuid:='00000000-0000-4000-a000-000000000113'; p uuid:=gen_random_uuid(); r uuid:=gen_random_uuid();
  v uuid:=gen_random_uuid();
  until_at timestamptz:=clock_timestamp()+interval '1 hour'; result jsonb;
begin
  insert into public.personas(id,user_id,name) values(p,u,'queue fixture');
  insert into public.records(id,user_id,persona_id,kind,original_name,object_path,mime_type,status,consent_at,consent_version)
    values(r,u,p,'text','fixture.txt',u::text||'/'||r::text||'/original','text/plain','ready',now(),'fixture');
  insert into public.record_text_versions(id,user_id,persona_id,record_id,revision,content) values(v,u,p,r,1,'abc');
  perform public.confirm_record_text_v2(u,v,'plain','[{"start":0,"end":3}]','{}');
  perform public.enqueue_personalization_job(u,p,null,until_at);
    if public.get_record_reflection(u,r) is distinct from 'pending' then raise exception 'Live queue not pending'; end if;
    update public.personalization_jobs set deadline=clock_timestamp()-interval '1 second' where persona_id=p;
    result:=public.get_personalization_status(u,p);
    if result#>>'{analysis,status}' is distinct from 'failed' or public.get_record_reflection(u,r) is distinct from 'failed'
      or (public.claim_personalization_job(30)).operation_id is not null then
      raise exception 'G2: unclaimed deadline left inconsistent app state';
    end if;
  if has_function_privilege('anon','replica_private.get_record_reflection(uuid,uuid)','execute')
    or has_function_privilege('authenticated','replica_private.get_record_reflection(uuid,uuid)','execute')
    then raise exception 'Private reflection helper exposed'; end if;
end;
$$;
rollback;
