-- Run with psql -X -v ON_ERROR_STOP=1 after the E3 migration on a scratch DB.
begin;
set local statement_timeout = '20s';

do $$
declare proc regprocedure;
begin
  foreach proc in array array[
    'replica_private.lock_text_record(uuid,uuid)'::regprocedure,
    'replica_private.lock_current_draft(uuid,uuid,timestamptz)'::regprocedure,
    'replica_private.confirm_text_with_candidates(uuid,uuid,text,jsonb,jsonb,jsonb)'::regprocedure,
    'public.edit_text_draft(uuid,uuid,timestamptz,text)'::regprocedure,
    'public.confirm_record_text_v2(uuid,uuid,text,jsonb,jsonb)'::regprocedure,
    'public.confirm_current_record_text(uuid,uuid,timestamptz,text,jsonb,jsonb)'::regprocedure,
    'public.finish_record_processing(uuid,uuid,timestamptz,jsonb)'::regprocedure
  ] loop
    if exists (
      select 1 from pg_proc p
      cross join lateral aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
      where p.oid=proc and a.grantee=0 and a.privilege_type='EXECUTE'
    ) or has_function_privilege('anon',proc,'EXECUTE')
      or has_function_privilege('authenticated',proc,'EXECUTE')
      or not has_function_privilege('service_role',proc,'EXECUTE')
    then raise exception 'Unexpected EXECUTE privileges: %', proc; end if;
  end loop;
end;
$$;

insert into auth.users(id) values
  ('a3030000-0000-4000-8000-000000000001'),
  ('a3030000-0000-4000-8000-000000000002');
insert into public.personas(id,user_id,name) values
  ('b3030000-0000-4000-8000-000000000001','a3030000-0000-4000-8000-000000000001','Synthetic');

set local role service_role;
do $$
declare
  owner_id constant uuid := 'a3030000-0000-4000-8000-000000000001';
  other_id constant uuid := 'a3030000-0000-4000-8000-000000000002';
  persona constant uuid := 'b3030000-0000-4000-8000-000000000001';
  rid uuid; ready_record uuid; v public.record_text_versions; saved public.records;
  expected_at timestamptz;
  spans constant jsonb := '[{"start":0,"end":1}]';
  -- First utterance crosses the 4096-code-point boundary; NBSP and ideographic spaces are blank.
  content constant text := repeat(U&'\3000',4095) || U&'\00A0' || '🌱' || chr(10) || '나';
  kakao_spans constant jsonb := '[{"start":4094,"end":4097,"speaker":"A"},{"start":4098,"end":4099,"speaker":"B"}]';
begin
  foreach rid in array array[gen_random_uuid(),gen_random_uuid(),gen_random_uuid()] loop
    insert into public.records(id,user_id,persona_id,kind,original_name,object_path,mime_type,
      status,consent_at,consent_version,target_speaker,provider_speaker)
    values(rid,owner_id,persona,'text','synthetic.txt',owner_id||'/'||rid||'/original',
      'text/plain','uploaded',now(),'synthetic','A','B') returning updated_at into expected_at;
    if ready_record is null then
      ready_record := rid;
      update public.records set status='ready',target_speaker=null,provider_speaker=null where id=rid;
      insert into public.record_text_versions(user_id,persona_id,record_id,revision,content,status)
        values(owner_id,persona,rid,1,'x','draft') returning * into v;
    elsif saved.id is null then
      saved := public.finish_record_processing(owner_id,rid,expected_at,
        jsonb_build_object('source_format','kakao','content',content,'units',kakao_spans,
                           'speaker_candidates','["A","B"]'::jsonb));
      if saved.status is distinct from 'ready' or not exists (
        select from public.record_text_versions
        where record_id=rid and status='confirmed' and source_units#>>'{0,start}'='4094'
          and source_units#>>'{0,end}'='4097' and source_units#>>'{1,ordinal}'='1'
      ) then raise exception 'Valid cross-chunk source did not confirm'; end if;
    else
      begin
        perform public.finish_record_processing(other_id,rid,expected_at,'{"error_code":"record_invalid_text"}');
        raise exception 'Foreign processing was accepted';
      exception when no_data_found then null;
      end;
      update public.records set status='deleting' where id=rid returning updated_at into expected_at;
      begin
        perform public.finish_record_processing(owner_id,rid,expected_at,'{"error_code":"record_invalid_text"}');
        raise exception 'Deleting processing was accepted';
      exception when no_data_found then null;
      end;
      update public.records set status='uploaded' where id=rid returning updated_at into expected_at;
      -- A span crossing chunks but stopping at the emoji must stay blank.
      saved := public.finish_record_processing(owner_id,rid,expected_at,
        jsonb_build_object('source_format','kakao','content',replace(content,'🌱',U&'\3000'),
          'units',kakao_spans,'speaker_candidates','["A","B"]'::jsonb));
      if saved.status is distinct from 'failed' or saved.error_code is distinct from 'record_invalid_text'
        or saved.source_format is not null or exists(select from public.record_text_versions where record_id=rid)
      then raise exception '22023 did not roll back provisional ready/version'; end if;
      saved := public.finish_record_processing(owner_id,rid,expected_at,'{}');
      if saved.status is distinct from 'failed' or saved.error_code is distinct from 'record_invalid_text'
      then raise exception 'Failed processing was not terminal'; end if;
    end if;
  end loop;

  begin
    perform public.edit_text_draft(other_id,v.id,v.updated_at,'foreign');
    raise exception 'Foreign edit was accepted';
  exception when no_data_found then null;
  end;
  begin
    perform public.confirm_current_record_text(other_id,v.id,v.updated_at,'plain',spans,null);
    raise exception 'Foreign confirmation was accepted';
  exception when no_data_found then null;
  end;
  update public.records set status='deleting' where id=ready_record;
  begin
    perform public.edit_text_draft(owner_id,v.id,v.updated_at,'deleting');
    raise exception 'Deleting edit was accepted';
  exception when no_data_found then null;
  end;
  begin
    perform public.confirm_current_record_text(owner_id,v.id,v.updated_at,'plain',spans,null);
    raise exception 'Deleting confirmation was accepted';
  exception when no_data_found then null;
  end;
  update public.records set status='ready' where id=ready_record;
  begin
    perform public.edit_text_draft(owner_id,v.id,v.updated_at-interval '1 microsecond','stale');
    raise exception 'Stale edit was accepted';
  exception when object_not_in_prerequisite_state then null;
  end;
  begin
    perform public.confirm_current_record_text(owner_id,v.id,v.updated_at-interval '1 microsecond','plain',spans,null);
    raise exception 'Stale confirmation was accepted';
  exception when object_not_in_prerequisite_state then null;
  end;
  v := public.confirm_current_record_text(owner_id,v.id,v.updated_at,'plain',spans,null);
  if v.status is distinct from 'confirmed' or v.content is distinct from 'x' or v.confirmed_at is null
  then raise exception 'Matched owner confirmation did not preserve the original'; end if;
  begin
    perform public.confirm_current_record_text(owner_id,v.id,v.updated_at,'plain',spans,null);
    raise exception 'Double confirmation was accepted';
  exception when object_not_in_prerequisite_state then null;
  end;
  if not exists (select from public.record_text_versions t where t.id=v.id
    and t.updated_at=v.updated_at and t.confirmed_at=v.confirmed_at and t.source_units=v.source_units)
  then raise exception 'Failed confirmation changed the committed revision'; end if;

  insert into public.record_text_versions(user_id,persona_id,record_id,revision,content,status)
    values(owner_id,persona,ready_record,2,'older','draft') returning * into v;
  insert into public.record_text_versions(user_id,persona_id,record_id,revision,content,status)
    values(owner_id,persona,ready_record,3,'newer','draft');
  begin
    perform public.edit_text_draft(owner_id,v.id,v.updated_at,'replaced');
    raise exception 'Superseded draft edit was accepted';
  exception when object_not_in_prerequisite_state then null;
  end;
  begin
    perform public.confirm_current_record_text(owner_id,v.id,v.updated_at,'plain',spans,null);
    raise exception 'Superseded draft confirmation was accepted';
  exception when object_not_in_prerequisite_state then null;
  end;
end;
$$;
rollback;
