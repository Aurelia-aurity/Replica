-- 기존 배포 SQL은 유지한다. 아래 호출은 기존 단계 함수와 같은 트랜잭션에서 행 잠금을 공유한다.
begin;

create function replica_private.lock_tts_turn(
  p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint
)
returns integer language plpgsql security invoker set search_path = '' as $$
declare t public.chat_turns;
begin
  if p_expected_turn_no is null or p_expected_turn_no < 1 then
    raise exception 'Invalid turn number' using errcode = '22023';
  end if;
  select c.* into t
    from public.chat_turns c
    join public.chat_sessions s on s.id = c.session_id and s.user_id = c.user_id
    join public.personas p on p.id = s.persona_id and p.user_id = s.user_id
    where c.id = p_turn_id and c.user_id = p_user_id and p.status = 'active'
    for update of c;
  if not found then raise exception 'Turn unavailable' using errcode = 'P0002'; end if;
  if t.turn_no is distinct from p_expected_turn_no then
    raise exception 'Turn incarnation changed' using errcode = '55000';
  end if;
  return t.tts_attempt;
end;
$$;

create function public.start_chat_tts_guarded(
  p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_min_attempt integer
)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
begin
  if p_min_attempt is null or p_min_attempt < 0 then
    raise exception 'Invalid attempt' using errcode = '22023';
  end if;
  -- 시작은 실행권을 새로 발급한다. 사전 조회 뒤 끝난 시도가 있으면 현재 번호가 더 클 수 있다.
  if replica_private.lock_tts_turn(p_user_id, p_turn_id, p_expected_turn_no) < p_min_attempt then
    raise exception 'Attempt regressed' using errcode = '55000';
  end if;
  return public.start_chat_stage(p_user_id, p_turn_id, 'tts');
end;
$$;

create function public.finish_chat_tts_guarded(
  p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_attempt integer,
  p_ok boolean, p_ms integer, p_error_code text
)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
begin
  perform replica_private.lock_tts_turn(p_user_id, p_turn_id, p_expected_turn_no);
  return public.finish_chat_stage(p_user_id, p_turn_id, 'tts', p_attempt, p_ok, null, p_ms, p_error_code);
end;
$$;

create function public.record_chat_tts_total_guarded(
  p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_attempt integer, p_total_ms integer
)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
begin
  perform replica_private.lock_tts_turn(p_user_id, p_turn_id, p_expected_turn_no);
  return public.record_turn_total_ms(p_user_id, p_turn_id, 'tts', p_attempt, p_total_ms);
end;
$$;

revoke all on function replica_private.lock_tts_turn(uuid,uuid,bigint) from public, anon, authenticated;
revoke all on function public.start_chat_tts_guarded(uuid,uuid,bigint,integer) from public, anon, authenticated;
revoke all on function public.finish_chat_tts_guarded(uuid,uuid,bigint,integer,boolean,integer,text)
  from public, anon, authenticated;
revoke all on function public.record_chat_tts_total_guarded(uuid,uuid,bigint,integer,integer)
  from public, anon, authenticated;
grant execute on function replica_private.lock_tts_turn(uuid,uuid,bigint) to service_role;
grant execute on function public.start_chat_tts_guarded(uuid,uuid,bigint,integer) to service_role;
grant execute on function public.finish_chat_tts_guarded(uuid,uuid,bigint,integer,boolean,integer,text) to service_role;
grant execute on function public.record_chat_tts_total_guarded(uuid,uuid,bigint,integer,integer) to service_role;
notify pgrst, 'reload schema';
commit;
