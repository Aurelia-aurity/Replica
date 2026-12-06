begin;
alter table public.profile_analysis_nodes add column if not exists dispatch_phase text not null default 'approved'
  check (dispatch_phase in ('approved','in_flight','retry_ready','retry_in_flight'));
alter table public.profile_analysis_nodes add column skip_label text check (skip_label = 'INFERENCE_FAILED');
create function replica_private.profile_inference_skips(p_operation_id uuid, p_attempt integer, p_snapshot_id uuid)
returns jsonb language sql stable security invoker set search_path='' as $$
  with snapshot as (select manifest from public.personalization_snapshots where id=p_snapshot_id), failures as (
    select f.*,case when f.kind='analyze' then f.coverage else incoming.coverage end as dropped
    from public.profile_analysis_nodes f left join public.profile_analysis_nodes incoming
      on incoming.operation_id=f.operation_id and incoming.attempt=f.attempt and incoming.node_id=f.children[2]
    where f.operation_id=p_operation_id and f.attempt=p_attempt and f.skip_label is not null
  )
  select coalesce(jsonb_agg(jsonb_build_object('stage',f.kind,'node_id',f.node_id,'request_id',f.request_id,
      'label',f.skip_label,'http_status',500,'utterances',(select jsonb_agg(
         jsonb_build_object('utterance_id',r->>'unit_id','record_id',u->>'record_id') order by r->>'unit_id')
        from jsonb_array_elements(f.dropped) r join jsonb_array_elements((select manifest from snapshot)) u on u->>'id'=r->>'unit_id'))
      order by f.finished_at,f.node_id),'[]'::jsonb) from failures f;
$$;
revoke all on function replica_private.profile_inference_skips(uuid,integer,uuid) from public,anon,authenticated;
grant execute on function replica_private.profile_inference_skips(uuid,integer,uuid) to service_role;
-- Fixed operations only. The caller cannot select a user, snapshot, build,
-- attempt or deadline. No transaction spans encoding or inference.
create function public.run_personalization_step(p_operation_id uuid,p_generation bigint,
  p_step text,p_input jsonb) returns jsonb
language plpgsql security invoker set search_path='' as $$
declare
  j public.personalization_jobs;
  a public.profile_analysis_attempts;
  n public.profile_analysis_nodes;
  s public.personalization_snapshots;
  b public.record_index_builds;
  profile public.style_profiles;
  kids uuid[];
  skips jsonb; omitted jsonb;
  analyses integer; merges integer; analysis_skips integer; merge_skips integer;
begin
  j:=replica_private.lock_personalization_job(p_operation_id,p_generation);
  if jsonb_typeof(p_input) is distinct from 'object' then raise exception 'Invalid input' using errcode='22023'; end if;
  if j.publishing_root is not null and p_step not in ('publish','result') then
    raise exception 'Publication already reserved' using errcode='55000';
  end if;
  case p_step
  when 'snapshot' then
    s:=public.capture_personalization_snapshot(j.user_id,j.persona_id,j.snapshot_id,p_input->>'masking_policy_version');
    a:=public.start_profile_analysis(j.user_id,s.id,j.operation_id,j.deadline,p_input->'runtime');
    update public.personalization_jobs set attempt=a.attempt where operation_id=j.operation_id;
    return jsonb_build_object('manifest',s.manifest,'source_revision',s.source_revision,'attempt',a.attempt,
      'versions',(select jsonb_object_agg(v.id,v.revision) from public.record_text_versions v
        where v.id in (select (u->>'text_version_id')::uuid from jsonb_array_elements(s.manifest) u)));
  when 'start_index' then
    b:=public.start_record_index_build(j.user_id,j.snapshot_id,j.build_id,p_input->>'model',p_input->>'revision',
      (p_input->>'dimensions')::integer);
    return to_jsonb(b.status);
  when 'append_index' then
    return to_jsonb(public.append_record_index_chunks(j.user_id,j.build_id,p_input->'chunks'));
  when 'activate_index' then
    b:=public.activate_record_index_build(j.user_id,j.build_id);
    return to_jsonb(b.status);
  when 'fail_index' then
    b:=public.fail_record_index_build(j.user_id,j.build_id);
    return to_jsonb(b.status);
  when 'start_node' then
    if not exists(select from public.record_index_builds where id=j.build_id and snapshot_id=j.snapshot_id and status='ready')
    then raise exception 'Index not ready' using errcode='55000'; end if;
    -- There is no "probably unsent" state. Claiming a pending dispatch after
    -- a crash seals the old node as unknown; it NEVER grants another send.
    select * into n from public.profile_analysis_nodes where operation_id=j.operation_id and status='pending';
    if found then
      select * into strict a from public.profile_analysis_attempts where operation_id=j.operation_id;
      n:=public.finish_profile_analysis_node(j.user_id,j.operation_id,j.attempt,n.node_id,n.request_id,
        a.runtime,'unknown',null,null,'dispatch_unknown');
      return jsonb_build_object('send',false,'node',to_jsonb(n));
    end if;
    select array(select value::uuid from jsonb_array_elements_text(p_input->'children')) into kids;
    n:=public.start_profile_analysis_node(j.user_id,j.operation_id,j.attempt,(p_input->>'node_id')::uuid,
      (p_input->>'request_id')::uuid,p_input->>'kind',p_input->'ranges',kids);
    return jsonb_build_object('send',n.status='pending','node',to_jsonb(n));
  when 'finish_node' then
    n:=public.finish_profile_analysis_node(j.user_id,j.operation_id,j.attempt,(p_input->>'node_id')::uuid,
      (p_input->>'request_id')::uuid,p_input->'runtime',p_input->>'status',p_input->'content',
      p_input->>'model_name',p_input->>'error_code');
    return to_jsonb(n);
  when 'begin_send','slot_rejected','begin_retry' then
    -- Linearization point for each individual HTTP transmission. The same
    -- persona lock orders deletion/consent commits; a prior permit is never
    -- a permit for a second POST, even if the first one returned 429.
    update public.profile_analysis_nodes set dispatch_phase=case p_step
      when 'begin_send' then 'in_flight' when 'slot_rejected' then 'retry_ready' else 'retry_in_flight' end
      where operation_id=j.operation_id and attempt=j.attempt and node_id=(p_input->>'node_id')::uuid
        and request_id=(p_input->>'request_id')::uuid and status='pending'
        and dispatch_phase=case p_step when 'begin_send' then 'approved' when 'slot_rejected' then 'in_flight'
          else 'retry_ready' end;
    if not found then raise exception 'Dispatch not available' using errcode='55000'; end if;
    return 'true'::jsonb;
  when 'skip_inference_node' then
    if j.publishing_root is not null
      or p_input->'http_status' is distinct from '500'::jsonb
      or p_input->>'error_code' is distinct from 'INFERENCE_FAILED' then
      raise exception 'Invalid inference skip' using errcode='22023';
    end if;
    perform replica_private.current_analysis(j.user_id,j.operation_id,j.attempt);
    update public.profile_analysis_nodes set status='failed', error_code='inference_skipped',
      skip_label='INFERENCE_FAILED',
      finished_at=clock_timestamp()
      where operation_id=j.operation_id and attempt=j.attempt
        and node_id=(p_input->>'node_id')::uuid and request_id=(p_input->>'request_id')::uuid
        and status='pending' and dispatch_phase in ('in_flight','retry_in_flight');
    if not found then raise exception 'Inference dispatch not available' using errcode='55000'; end if;
    return 'true'::jsonb;
  when 'reserve_publish' then
    update public.personalization_jobs set publishing_root=(p_input->>'root_node_id')::uuid
      where operation_id=j.operation_id;
    return 'true'::jsonb;
  when 'publish' then
    if j.publishing_root is null or j.publishing_root is distinct from (p_input->>'root_node_id')::uuid then
      raise exception 'Publication not reserved' using errcode='55000';
    end if;
    if not exists(select from public.record_index_builds where id=j.build_id and snapshot_id=j.snapshot_id and status='ready')
    then raise exception 'Index not ready' using errcode='55000'; end if;
    skips:=replica_private.profile_inference_skips(j.operation_id,j.attempt,j.snapshot_id);
    if skips='[]'::jsonb then
      profile:=public.publish_analysis_profile(j.user_id,j.operation_id,j.attempt,j.publishing_root);
      return to_jsonb(profile.id);
    end if;
    select * into strict a from public.profile_analysis_attempts where operation_id=j.operation_id and attempt=j.attempt;
    if a.status='completed' then
      if a.published_root_node_id is distinct from j.publishing_root then
        raise exception 'Publication root changed' using errcode='55000';
      end if;
      return to_jsonb(a.published_profile_id);
    end if;
    a:=replica_private.current_analysis(j.user_id,j.operation_id,j.attempt);
    s:=replica_private.current_snapshot(j.user_id,j.snapshot_id);
    select * into n from public.profile_analysis_nodes where operation_id=j.operation_id and attempt=j.attempt
      and node_id=j.publishing_root and status='done';
    select count(*) filter(where kind='analyze'), count(*) filter(where kind='merge'),
      count(*) filter(where kind='analyze' and skip_label is not null),
      count(*) filter(where kind='merge' and skip_label is not null)
      into analyses,merges,analysis_skips,merge_skips
      from public.profile_analysis_nodes where operation_id=j.operation_id and attempt=j.attempt;
    select coalesce(jsonb_agg(r),'[]'::jsonb) into omitted
      from jsonb_array_elements(skips) f cross join lateral jsonb_array_elements(f->'utterances') u
      join lateral (select jsonb_build_object('unit_id',v->>'id','start',0,'end',char_length(v->>'text')) r
        from jsonb_array_elements(s.manifest) v where v->>'id'=u->>'utterance_id') spans on true;
    if n.node_id is null or analyses<>(select count(*) from jsonb_array_elements(s.manifest) u where u->>'role'='persona')
      or merges<>analyses-analysis_skips-1 or analysis_skips*5>analyses or merge_skips*5>merges
      or exists(select from public.profile_analysis_nodes where operation_id=j.operation_id and attempt=j.attempt
        and status<>'done' and skip_label is null)
      or not replica_private.coverage_complete(s.manifest,n.coverage||omitted,'persona')
      or not exists(select from public.record_index_builds where id=j.build_id and snapshot_id=j.snapshot_id and status='ready')
    then raise exception 'Invalid partial publication coverage' using errcode='55000'; end if;
    update public.style_profiles set status='stale' where persona_id=a.persona_id and user_id=j.user_id and status='ready';
    insert into public.style_profiles(user_id,persona_id,version,source_revision,content,model_name,source_snapshot_id)
      select j.user_id,a.persona_id,coalesce(max(version),0)+1,s.source_revision,n.content,n.model_name,s.id
        from public.style_profiles where persona_id=a.persona_id returning * into profile;
    insert into public.profile_sources(profile_id,text_version_id,user_id,persona_id)
      select distinct profile.id,(u->>'text_version_id')::uuid,j.user_id,a.persona_id
      from jsonb_array_elements(s.manifest) u
      where exists(select from jsonb_array_elements(n.coverage) r where r->>'unit_id'=u->>'id');
    update public.profile_analysis_attempts set status='completed',published_profile_id=profile.id,
      published_root_node_id=n.node_id,finished_at=clock_timestamp()
      where operation_id=j.operation_id and attempt=j.attempt;
    return to_jsonb(profile.id);
  when 'result' then
    return public.get_profile_analysis_result(j.user_id,j.operation_id,j.attempt) || jsonb_build_object(
      'skips',replica_private.profile_inference_skips(j.operation_id,j.attempt,j.snapshot_id));
  when 'abort_before_publish' then
    -- Only for a definite local/input/index failure, never for a lost reply.
    if exists(select from public.profile_analysis_nodes where operation_id=j.operation_id and status='pending')
      or exists(select from public.profile_analysis_attempts where operation_id=j.operation_id and status<>'running') then
      raise exception 'Result must be reconciled' using errcode='55000';
    end if;
    update public.profile_analysis_attempts set status='failed',finished_at=clock_timestamp(),error_code=case
      when p_input->>'reason'='inference_skip_limit' then 'inference_skip_limit' else 'input_or_index_failed' end
      where operation_id=j.operation_id and attempt=j.attempt;
    j:=public.finish_personalization_job(j.operation_id,j.generation,'failed');
    return to_jsonb(j.status);
  else raise exception 'Unknown step' using errcode='22023';
  end case;
end;
$$;
revoke all on function public.run_personalization_step(uuid,bigint,text,jsonb) from public,anon,authenticated;
grant execute on function public.run_personalization_step(uuid,bigint,text,jsonb) to service_role;
notify pgrst,'reload schema';
commit;
