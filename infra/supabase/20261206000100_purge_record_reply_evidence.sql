begin;

create or replace function public.finish_persona_chat_turn_with_evidence(
  p_user_id uuid, p_turn_id uuid, p_request_id uuid, p_attempt integer,
  p_ok boolean, p_text text, p_ms integer, p_error_code text, p_total_ms integer,
  p_finish_reason text, p_evidence jsonb)
returns public.chat_turns language plpgsql security invoker set search_path = '' as $$
declare t public.chat_turns; ready_items jsonb;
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
  -- The finish RPC holds the persona and turn locks until this transaction ends.
  select coalesce(jsonb_agg(i.item order by i.ordinal), '[]'::jsonb) into ready_items
    from jsonb_array_elements(p_evidence->'items') with ordinality i(item,ordinal)
    join public.chat_sessions s on s.id=t.session_id and s.user_id=p_user_id
    join public.records r on r.id::text=i.item->>'record_id' and r.user_id=p_user_id
      and r.persona_id=s.persona_id and r.status='ready';
  update public.chat_turns set evidence = jsonb_build_object(
    'status',case when ready_items='[]'::jsonb then 'none' else 'available' end, 'items',ready_items)
    where id = t.id and user_id = p_user_id returning * into strict t;
  return t;
end;
$$;

-- An unlinked item from a pre-release snapshot cannot be checked or retained.
update public.chat_turns set evidence='{"status":"none","items":[]}'::jsonb
  where evidence->>'status'='available' and exists (
    select from jsonb_array_elements(evidence->'items') i where i->>'record_id' is null);

-- The existing record guard requires the Storage step to be complete. Clean
-- up derived turn evidence on row deletion, alongside the FK cascades.
create function replica_private.purge_record_reply_evidence() returns trigger
language plpgsql security invoker set search_path='' as $$
begin
  update public.chat_turns t set evidence=(
    select jsonb_build_object('status',case when count(*)=0 then 'none' else 'available' end,
      'items',coalesce(jsonb_agg(i.item order by i.ordinal),'[]'::jsonb))
    from jsonb_array_elements(t.evidence->'items') with ordinality i(item,ordinal)
    where i.item->>'record_id' is distinct from old.id::text)
    where t.user_id=old.user_id
      and t.evidence->'items' @> jsonb_build_array(jsonb_build_object('record_id',old.id));
  return old;
end;
$$;
revoke all on function replica_private.purge_record_reply_evidence() from public,anon,authenticated;
grant execute on function replica_private.purge_record_reply_evidence() to service_role;
create trigger purge_record_reply_evidence after delete on public.records
  for each row execute function replica_private.purge_record_reply_evidence();

notify pgrst,'reload schema';
commit;
