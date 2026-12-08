-- Keep both successful LLM completion paths in persona-before-turn lock order.
begin;

create or replace function public.finish_chat_stage_v2(p_user_id uuid, p_turn_id uuid, p_stage text,
  p_attempt integer, p_ok boolean, p_text text default null, p_ms integer default null,
  p_error_code text default null, p_total_ms integer default null, p_finish_reason text default null,
  p_request_id uuid default null)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
declare t public.chat_turns;
begin
  if p_total_ms < 0 or (p_finish_reason is not null and
    (p_stage is distinct from 'llm' or p_ok is distinct from true or p_finish_reason not in ('stop', 'length')))
    or (p_request_id is not null and p_stage is distinct from 'llm')
  then raise exception 'Invalid generation metadata' using errcode = '22023'; end if;
  -- The personalisation guard can lock the persona when a bound reply is saved.
  -- Take that lock before the turn, including on the legacy entry point.
  if p_stage = 'llm' and p_ok is true then
    perform 1
      from public.personas p
      join public.chat_sessions s on s.persona_id = p.id and s.user_id = p.user_id
      join public.chat_turns c on c.session_id = s.id and c.user_id = s.user_id
      where c.id = p_turn_id and p.user_id = p_user_id and p.status = 'active'
      for update of p;
    if not found then raise exception 'Turn unavailable' using errcode = 'P0002'; end if;
  end if;
  select c.* into t from public.chat_turns c join public.chat_sessions s on s.id = c.session_id
    join public.personas p on p.id = s.persona_id
    where c.id = p_turn_id and c.user_id = p_user_id and p.status = 'active' for update of c;
  if not found then raise exception 'Turn unavailable' using errcode = 'P0002'; end if;
  if p_stage = 'llm' and p_request_id is distinct from t.llm_request_id
  then raise exception 'Request association changed' using errcode = '55000'; end if;
  if p_attempt is null or p_attempt < 1 or p_ok is null or p_ms < 0
    or (p_ok and p_stage in ('stt','llm') and (p_text is null or length(btrim(p_text)) = 0))
  then raise exception 'Invalid stage result' using errcode = '22023'; end if;
  if p_stage = 'stt' and t.question_status = 'pending' and t.stt_attempt = p_attempt then
    update public.chat_turns set question_status = case when p_ok then 'done' else 'failed' end,
      question = case when p_ok then p_text end, stt_ms = p_ms, total_ms = p_total_ms,
      error_message = case when p_ok then null else left(coalesce(p_error_code,'stt_failed'),256) end
      where id = t.id returning * into t;
  elsif p_stage = 'llm' and t.answer_status = 'pending' and t.llm_attempt = p_attempt then
    update public.chat_turns set answer_status = case when p_ok then 'done' else 'failed' end,
      answer = case when p_ok then p_text end, llm_ms = p_ms, total_ms = p_total_ms,
      finish_reason = p_finish_reason,
      error_message = case when p_ok then null else left(coalesce(p_error_code,'llm_failed'),256) end
      where id = t.id returning * into t;
  elsif p_stage = 'tts' and t.tts_status = 'pending' and t.tts_attempt = p_attempt then
    update public.chat_turns set tts_status = case when p_ok then 'ready' else 'failed' end,
      tts_ms = p_ms, total_ms = p_total_ms,
      error_message = case when p_ok then null else left(coalesce(p_error_code,'tts_failed'),256) end
      where id = t.id returning * into t;
  else raise exception 'Stale result or invalid stage' using errcode = '55000'; end if;
  return t;
end;
$$;

notify pgrst, 'reload schema';
commit;
