begin;

create function replica_private.lock_text_record(p_user_id uuid, p_record_id uuid)
returns public.records language plpgsql security invoker set search_path = '' as $$
declare parent_id uuid; r public.records;
begin
  select persona_id into parent_id from public.records where id=p_record_id and user_id=p_user_id;
  perform 1 from public.personas where id=parent_id and user_id=p_user_id and status='active' for update;
  if not found then raise exception 'Record unavailable' using errcode='P0002'; end if;
  select * into r from public.records where id=p_record_id and user_id=p_user_id
    and persona_id=parent_id and status<>'deleting' for update;
  if not found then raise exception 'Record unavailable' using errcode='P0002'; end if;
  return r;
end;
$$;

create function replica_private.lock_current_draft(p_user_id uuid, p_text_version_id uuid,
  p_expected_updated_at timestamptz)
returns public.record_text_versions language plpgsql security invoker set search_path = '' as $$
declare v public.record_text_versions;
begin
  select * into v from public.record_text_versions where id=p_text_version_id and user_id=p_user_id;
  if not found then raise exception 'Text unavailable' using errcode='P0002'; end if;
  perform replica_private.lock_text_record(p_user_id,v.record_id);
  select * into v from public.record_text_versions where id=p_text_version_id and user_id=p_user_id for update;
  if not found then raise exception 'Text unavailable' using errcode='P0002'; end if;
  if v.status<>'draft' or v.updated_at is distinct from p_expected_updated_at
    or exists(select from public.record_text_versions
      where record_id=v.record_id and user_id=p_user_id and revision>v.revision)
  then raise exception 'Text changed' using errcode='55000'; end if;
  return v;
end;
$$;

create function public.edit_text_draft(p_user_id uuid, p_text_version_id uuid,
  p_expected_updated_at timestamptz, p_content text)
returns public.record_text_versions language plpgsql security invoker set search_path = '' as $$
declare v public.record_text_versions;
begin
  v := replica_private.lock_current_draft(p_user_id,p_text_version_id,p_expected_updated_at);
  update public.record_text_versions set content=p_content where id=v.id returning * into v;
  return v;
end;
$$;

-- 업로드와 검토 확정의 후보 집합은 빈 메시지의 화자도 포함한다.
create function replica_private.confirm_text_with_candidates(p_user_id uuid, p_text_version_id uuid,
  p_source_format text, p_units jsonb, p_speakers jsonb, p_candidates jsonb)
returns public.record_text_versions
language plpgsql security invoker set search_path = '' as $$
declare
  v public.record_text_versions; r public.records; prior public.record_text_versions;
  item jsonb; units jsonb := '[]'; labels text[]; target text; provider text;
  first_pos integer; end_pos integer; last_pos integer := 0; content_length integer; label text; key text;
  body_bytes bytea; byte_count integer;
  byte_pos integer := 0; byte_end integer;
  piece text; piece_start integer := 0; piece_end integer := 0;
  slice_start integer; slice_end integer; nonblank boolean;
begin
  select * into v from public.record_text_versions where id=p_text_version_id and user_id=p_user_id;
  if not found then raise exception 'Text unavailable' using errcode='P0002'; end if;
  r := replica_private.lock_text_record(p_user_id,v.record_id);
  select * into v from public.record_text_versions where id=p_text_version_id and user_id=p_user_id for update;
  if r.status<>'ready' or v.status<>'draft' then raise exception 'Text cannot be confirmed' using errcode='55000'; end if;
  if r.source_format='kakao' and p_source_format is distinct from 'kakao' then
    raise exception 'speaker_not_found' using errcode='P1202';
  end if;
  if p_source_format is null or p_source_format not in ('plain','kakao','audio')
    or (r.kind='audio') <> (p_source_format='audio')
    or (r.source_format is not null and r.source_format<>p_source_format)
    or jsonb_typeof(p_units) is distinct from 'array' or jsonb_array_length(p_units)=0
    or jsonb_typeof(p_speakers) is distinct from 'object'
  then raise exception 'Invalid source metadata' using errcode='22023'; end if;

  select * into prior from public.record_text_versions
    where record_id=r.id and status='confirmed' order by revision desc limit 1;
  target := coalesce(prior.target_speaker,r.target_speaker);
  provider := coalesce(prior.provider_speaker,r.provider_speaker);
  for key in select jsonb_object_keys(p_speakers) loop
    if key not in ('target_speaker','provider_speaker') or jsonb_typeof(p_speakers->key) not in ('string','null')
    then raise exception 'Invalid speaker patch' using errcode='22023'; end if;
    if key='target_speaker' then target:=replica_private.trim_input(p_speakers->>key);
    else provider:=replica_private.trim_input(p_speakers->>key); end if;
  end loop;
  if (target is not null and char_length(target) not between 1 and 100)
    or (provider is not null and char_length(provider) not between 1 and 100)
  then raise exception 'Invalid speaker length' using errcode='22023'; end if;

  if jsonb_array_length(p_units)>10000 then
    raise exception 'Too many source utterances' using errcode='22023';
  end if;
  content_length := char_length(v.content);
  if jsonb_array_length(p_units)>1 and content_length>4096 then
    body_bytes := convert_to(v.content,'UTF8');
    byte_count := octet_length(body_bytes);
  else
    piece := v.content;
    piece_end := content_length;
  end if;
  for item in select value from jsonb_array_elements(p_units) loop
    first_pos := (item->>'start')::integer;
    end_pos := (item->>'end')::integer;
    if jsonb_typeof(item) is distinct from 'object' or first_pos is null or first_pos<last_pos
      or end_pos is null or end_pos<=first_pos or end_pos>content_length
    then raise exception 'Invalid utterance span' using errcode='22023'; end if;
    nonblank := false;
    loop
      if first_pos<piece_end then
        slice_start := greatest(first_pos,piece_start)-piece_start;
        slice_end := least(end_pos,piece_end)-piece_start;
        nonblank := replica_private.trim_input(substring(piece from slice_start+1 for slice_end-slice_start))<>'';
      end if;
      exit when nonblank or end_pos<=piece_end;
      -- Ranges are ordered and disjoint: advance once through the UTF-8 bytes.
      -- Extend the cut past continuation bytes so every piece decodes independently.
      byte_end := least(byte_pos+4096,byte_count);
      while byte_end<byte_count loop
        exit when (get_byte(body_bytes,byte_end) & 192)<>128;
        byte_end := byte_end+1;
      end loop;
      piece := convert_from(substring(body_bytes from byte_pos+1 for byte_end-byte_pos),'UTF8');
      piece_start := piece_end;
      piece_end := piece_start+char_length(piece);
      byte_pos := byte_end;
    end loop;
    if nonblank is distinct from true then
      raise exception 'Blank source utterance' using errcode='22023';
    end if;
    if item->>'date' is not null then
      if item->>'date' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' then
        raise exception 'Invalid utterance date' using errcode='22023';
      end if;
      begin
        perform (item->>'date')::date;
      exception when invalid_datetime_format or datetime_field_overflow then
        raise exception 'Invalid utterance date' using errcode='22023';
      end;
    end if;
    label := replica_private.trim_input(item->>'speaker');
    if (p_source_format='kakao' and (label is null or char_length(label) not between 1 and 100))
      or (p_source_format<>'kakao' and label is not null)
    then raise exception 'Invalid utterance speaker' using errcode='22023'; end if;
    last_pos := end_pos;
  end loop;
  select jsonb_agg(jsonb_build_object(
    'id',gen_random_uuid(),'ordinal',n-1,'start',(u->>'start')::integer,'end',(u->>'end')::integer,
    'speaker',s.label,'date',u->>'date',
    'role',case when p_source_format<>'kakao' or s.label=target then 'persona'
                when s.label=provider then 'provider' else 'other' end) order by n)
    into units
    from jsonb_array_elements(p_units) with ordinality as input(u,n)
    cross join lateral (select replica_private.trim_input(u->>'speaker') as label) s;
  select array_agg(distinct u->>'speaker' order by u->>'speaker') filter(where u->>'speaker' is not null)
    into labels from jsonb_array_elements(units) u;

  if p_candidates is not null then
    if p_source_format<>'kakao' or jsonb_typeof(p_candidates)<>'array'
    then raise exception 'Invalid speaker candidates' using errcode='22023'; end if;
    if jsonb_array_length(p_candidates) not between 1 and 2000 or exists (
      select from jsonb_array_elements(p_candidates) c(value)
      where jsonb_typeof(c.value)<>'string'
        or char_length(c.value#>>'{}') not between 1 and 100
        or replica_private.trim_input(c.value#>>'{}') is distinct from c.value#>>'{}'
    ) then raise exception 'Invalid speaker candidates' using errcode='22023'; end if;
    if not exists(select from jsonb_array_elements(units) u where u->>'role'='persona') then
      raise exception 'speaker_not_found' using errcode='P1202';
    end if;
    if not p_candidates ?& labels then
      raise exception 'Invalid speaker candidates' using errcode='22023';
    end if;
    select array_agg(distinct c order by c) into labels from jsonb_array_elements_text(p_candidates) c;
  end if;
  if p_source_format='kakao' then
    if target is null or (cardinality(labels)>1 and provider is null) then
      raise exception 'speaker_required' using errcode='P1201';
    end if;
    if not (target=any(labels)) or (provider is not null and not(provider=any(labels))) then
      raise exception 'speaker_not_found' using errcode='P1202';
    end if;
    if cardinality(labels)=1 and provider is not null then
      raise exception 'speaker_not_allowed' using errcode='P1203';
    end if;
    if prior.id is not null and prior.speaker_set is distinct from labels and p_speakers='{}'::jsonb then
      raise exception 'speaker_required' using errcode='P1201';
    end if;
    if target=provider then raise exception 'Duplicate speaker' using errcode='22023'; end if;
  elsif target is not null or provider is not null then
    raise exception 'speaker_not_allowed' using errcode='P1203';
  end if;

  update public.records set source_format=p_source_format,target_speaker=target,provider_speaker=provider where id=r.id;
  update public.record_text_versions set source_format=p_source_format,source_units=units,
    speaker_set=labels,target_speaker=target,provider_speaker=provider where id=v.id;
  return public.confirm_record_text(p_user_id,p_text_version_id);
end;
$$;

create or replace function public.confirm_record_text_v2(p_user_id uuid, p_text_version_id uuid,
  p_source_format text, p_units jsonb, p_speakers jsonb)
returns public.record_text_versions
language sql security invoker set search_path = '' as $$
  select * from replica_private.confirm_text_with_candidates(
    p_user_id,p_text_version_id,p_source_format,p_units,p_speakers,null);
$$;

create function public.confirm_current_record_text(p_user_id uuid, p_text_version_id uuid,
  p_expected_updated_at timestamptz, p_source_format text, p_units jsonb, p_speaker_candidates jsonb)
returns public.record_text_versions language plpgsql security invoker set search_path = '' as $$
begin
  perform replica_private.lock_current_draft(p_user_id,p_text_version_id,p_expected_updated_at);
  if p_source_format='kakao' and (p_units='[]'::jsonb or p_speaker_candidates is null) then
    raise exception 'speaker_not_found' using errcode='P1202';
  end if;
  return replica_private.confirm_text_with_candidates(
    p_user_id,p_text_version_id,p_source_format,p_units,'{}',p_speaker_candidates);
end;
$$;

create function public.finish_record_processing(p_user_id uuid, p_record_id uuid,
  p_expected_updated_at timestamptz, p_result jsonb)
returns public.records language plpgsql security invoker set search_path = '' as $$
declare r public.records; version_id uuid; format_name text := p_result->>'source_format';
        failure text := p_result->>'error_code';
begin
  r := replica_private.lock_text_record(p_user_id,p_record_id);
  if r.status in ('ready','failed') then return r; end if;
  if r.status<>'uploaded' or r.updated_at is distinct from p_expected_updated_at then
    raise exception 'Upload changed' using errcode='55000';
  end if;
  if failure is not null then
    if failure not in ('record_source_unavailable','record_invalid_text','record_stt_failed','speaker_required') then
      failure := 'record_invalid_text';
    end if;
    update public.records set status='failed',error_code=failure where id=r.id returning * into r;
    return r;
  end if;
  -- Roll back any provisional revision and ready transition before recording a known validation failure.
  begin
    if format_name is null or format_name not in ('plain','kakao','audio')
      or (r.kind='audio')<>(format_name='audio')
      or (r.kind='text' and (r.target_speaker is not null)<>(format_name='kakao'))
    then raise exception 'Invalid source format' using errcode='22023'; end if;
    insert into public.record_text_versions(user_id,persona_id,record_id,revision,content,status)
      values(p_user_id,r.persona_id,r.id,1,p_result->>'content','draft') returning id into version_id;
    update public.records set status='ready',source_format=format_name,error_code=null
      where id=r.id returning * into r;
    if format_name<>'audio' then
      perform replica_private.confirm_text_with_candidates(
        p_user_id,version_id,format_name,p_result->'units','{}',p_result->'speaker_candidates');
      select * into r from public.records where id=p_record_id;
    end if;
  exception when invalid_parameter_value then
    update public.records set status='failed',error_code='record_invalid_text'
      where id=p_record_id returning * into r;
  end;
  return r;
end;
$$;

revoke all on function replica_private.lock_text_record(uuid,uuid),
  replica_private.confirm_text_with_candidates(uuid,uuid,text,jsonb,jsonb,jsonb),
  replica_private.lock_current_draft(uuid,uuid,timestamptz),
  public.edit_text_draft(uuid,uuid,timestamptz,text),
  public.confirm_current_record_text(uuid,uuid,timestamptz,text,jsonb,jsonb),
  public.finish_record_processing(uuid,uuid,timestamptz,jsonb) from public, anon, authenticated;
grant execute on function replica_private.lock_text_record(uuid,uuid),
  replica_private.confirm_text_with_candidates(uuid,uuid,text,jsonb,jsonb,jsonb),
  replica_private.lock_current_draft(uuid,uuid,timestamptz),
  public.edit_text_draft(uuid,uuid,timestamptz,text),
  public.confirm_current_record_text(uuid,uuid,timestamptz,text,jsonb,jsonb),
  public.finish_record_processing(uuid,uuid,timestamptz,jsonb) to service_role;

notify pgrst, 'reload schema';
commit;
