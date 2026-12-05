-- 20261205105400_tts_turn_incarnation.sql 이후 적용한다.
begin;

create function public.start_chat_input_guarded(
  p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_stage text, p_min_attempt integer,
  p_model_name text, p_with_audio boolean, p_request_id uuid
)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
declare current_attempt integer;
begin
  if p_min_attempt is null or p_min_attempt < 0 or p_with_audio is null
    or p_stage is null or p_stage not in ('stt', 'llm')
    or (p_stage = 'stt' and (p_model_name is not null or p_request_id is not null or p_with_audio))
    or (p_stage = 'llm' and p_request_id is null)
  then raise exception 'Invalid input-stage claim' using errcode = '22023'; end if;

  -- 기존 TTS 잠금 함수의 반환값은 쓰지 않는다. 이 잠금으로 STT·LLM 번호도 보호한다.
  perform replica_private.lock_tts_turn(p_user_id, p_turn_id, p_expected_turn_no);
  select case p_stage when 'stt' then c.stt_attempt else c.llm_attempt end into current_attempt
    from public.chat_turns c where c.id = p_turn_id and c.user_id = p_user_id;
  if current_attempt < p_min_attempt
  then raise exception 'Attempt regressed' using errcode = '55000'; end if;
  if p_stage = 'stt' then
    return public.start_chat_stage(p_user_id, p_turn_id, 'stt');
  end if;
  return public.start_chat_stage_v2(p_user_id, p_turn_id, 'llm', p_model_name, p_with_audio, p_request_id);
end;
$$;

create function public.finish_chat_stt_guarded(
  p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_attempt integer,
  p_ok boolean, p_text text, p_ms integer, p_error_code text
)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
begin
  perform replica_private.lock_tts_turn(p_user_id, p_turn_id, p_expected_turn_no);
  return public.finish_chat_stage(p_user_id, p_turn_id, 'stt', p_attempt, p_ok, p_text, p_ms, p_error_code);
end;
$$;

create function public.record_chat_llm_total_guarded(
  p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_attempt integer, p_total_ms integer
)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
begin
  perform replica_private.lock_tts_turn(p_user_id, p_turn_id, p_expected_turn_no);
  return public.record_turn_total_ms(p_user_id, p_turn_id, 'llm', p_attempt, p_total_ms);
end;
$$;

revoke all on function public.start_chat_input_guarded(uuid,uuid,bigint,text,integer,text,boolean,uuid)
  from public, anon, authenticated;
revoke all on function public.finish_chat_stt_guarded(uuid,uuid,bigint,integer,boolean,text,integer,text)
  from public, anon, authenticated;
revoke all on function public.record_chat_llm_total_guarded(uuid,uuid,bigint,integer,integer)
  from public, anon, authenticated;
grant execute on function public.start_chat_input_guarded(uuid,uuid,bigint,text,integer,text,boolean,uuid)
  to service_role;
grant execute on function public.finish_chat_stt_guarded(uuid,uuid,bigint,integer,boolean,text,integer,text)
  to service_role;
grant execute on function public.record_chat_llm_total_guarded(uuid,uuid,bigint,integer,integer) to service_role;
notify pgrst, 'reload schema';
commit;
