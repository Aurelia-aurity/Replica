begin;

alter table public.chat_turns add column evidence jsonb;

-- Keep the existing ownership, snapshot, attempt and lock checks. The evidence
-- write is in the same transaction as the successful answer.
create function public.finish_persona_chat_turn_with_evidence(
  p_user_id uuid, p_turn_id uuid, p_request_id uuid, p_attempt integer,
  p_ok boolean, p_text text, p_ms integer, p_error_code text, p_total_ms integer,
  p_finish_reason text, p_evidence jsonb)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
declare t public.chat_turns;
begin
  if p_ok is distinct from true or jsonb_typeof(p_evidence) is distinct from 'object'
    or coalesce(p_evidence->>'status', '') not in ('available', 'none')
    or jsonb_typeof(p_evidence->'items') is distinct from 'array'
  then
    raise exception 'Invalid reply evidence' using errcode = '22023';
  end if;
  if (p_evidence->>'status' = 'none' and jsonb_array_length(p_evidence->'items') <> 0)
    or (p_evidence->>'status' = 'available' and jsonb_array_length(p_evidence->'items') not between 1 and 10)
  then
    raise exception 'Invalid reply evidence items' using errcode = '22023';
  end if;
  t := public.finish_persona_chat_turn(p_user_id, p_turn_id, p_request_id, p_attempt,
    p_ok, p_text, p_ms, p_error_code, p_total_ms, p_finish_reason);
  update public.chat_turns set evidence = p_evidence
    where id = t.id and user_id = p_user_id returning * into strict t;
  return t;
end;
$$;

revoke all on function public.finish_persona_chat_turn_with_evidence(
  uuid, uuid, uuid, integer, boolean, text, integer, text, integer, text, jsonb)
  from public, anon, authenticated;
grant execute on function public.finish_persona_chat_turn_with_evidence(
  uuid, uuid, uuid, integer, boolean, text, integer, text, integer, text, jsonb)
  to service_role;

notify pgrst, 'reload schema';
commit;
