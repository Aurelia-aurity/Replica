-- Disposable native Supabase scratch DB only, configured with the documented
-- dev Auth FK. The actual Auth login deletes the committed synthetic fixture.
\set ON_ERROR_STOP on
\set setup_role :USER
begin;
do $$
begin
  if not exists(select from pg_constraint where conrelid='public.personas'::regclass and confrelid='auth.users'::regclass
    and contype='f' and confdeltype='c' and pg_get_constraintdef(oid) like 'FOREIGN KEY (user_id)%')
    then raise exception 'Scratch database requires documented dev persona Auth cascade'; end if;
  if (select relowner from pg_class where oid='auth.users'::regclass) <> 'supabase_auth_admin'::regrole
    then raise exception 'Not the expected local Auth owner'; end if;
  if has_table_privilege('supabase_auth_admin','public.personalization_jobs','select,update')
    or has_any_column_privilege('supabase_auth_admin','public.personalization_jobs','update')
    then raise exception 'Auth login has direct queue access'; end if;
  if not exists(select from pg_proc f join pg_class c on c.oid='public.personalization_jobs'::regclass
    where f.oid='replica_private.quarantine_deleted_attempt()'::regprocedure and f.prosecdef and f.proowner=c.relowner)
    then raise exception 'Unexpected quarantine trigger owner'; end if;
end;
$$;
insert into auth.users(id) values('00000000-0000-4000-a000-000000000115');
set local role service_role;
do $$
declare u uuid:='00000000-0000-4000-a000-000000000115'; p public.personas;
  s uuid:=gen_random_uuid(); op uuid:=gen_random_uuid(); due timestamptz:=clock_timestamp()+interval '1 hour';
  a public.profile_analysis_attempts;
begin
  insert into public.personas(user_id,name) values(u,'synthetic auth cleanup') returning * into p;
  -- Original records have already been removed, but derived state remains.
  insert into public.personalization_snapshots(id,user_id,persona_id,source_stamp,source_revision,masking_policy_version,manifest)
    values(s,u,p.id,p.source_stamp,p.data_revision,'fixture','[{"text":"synthetic"}]');
  a:=public.start_profile_analysis(u,s,op,due,'{"model":"m","tokenizer":"t","template":"v"}');
  insert into public.personalization_jobs(operation_id,user_id,persona_id,source_stamp,snapshot_id,attempt,deadline)
    values(op,u,p.id,p.source_stamp,s,a.attempt,due);
end;
$$;
commit;
\connect - supabase_auth_admin
select session_user,current_user,inet_server_addr(),current_database();
delete from auth.users where id='00000000-0000-4000-a000-000000000115';
\connect - :setup_role
do $$
declare u uuid:='00000000-0000-4000-a000-000000000115';
begin
  if exists(select from auth.users where id=u) or exists(select from public.personas where user_id=u)
    or exists(select from public.profile_analysis_attempts where user_id=u)
    or exists(select from public.personalization_jobs where user_id=u) then raise exception 'Incomplete Auth cascade'; end if;
end;
$$;
