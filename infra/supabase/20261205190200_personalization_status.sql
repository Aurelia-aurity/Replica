begin;
-- Read a single consistent app projection; never expose the lease or transcript.
create function public.get_personalization_status(p_user_id uuid,p_persona_id uuid,p_operation_id uuid default null)
returns jsonb language plpgsql volatile security invoker set search_path='' as $$
declare p public.personas; j public.personalization_jobs; s public.style_profiles;
  a public.profile_analysis_attempts; state text; err text; analysis jsonb; profile jsonb;
begin
  select * into p from public.personas where id=p_persona_id and user_id=p_user_id and status='active' for update;
  if not found then raise exception 'Persona unavailable' using errcode='P0002'; end if;
  select * into j from public.personalization_jobs where persona_id=p.id
    and (p_operation_id is null or operation_id=p_operation_id)
    order by created_at desc,operation_id limit 1;
  if found then
    if j.status in ('queued','running') and j.deadline<=clock_timestamp() then
      j:=replica_private.expire_personalization_job(j.operation_id);
    end if;
    select * into a from public.profile_analysis_attempts where operation_id=j.operation_id and attempt=j.attempt;
    if a.status='completed' then state:='succeeded';
    elsif j.source_stamp<>p.source_stamp then state:='failed'; err:='source_changed';
    elsif a.status in ('unknown','failed') then state:=a.status; err:=a.error_code;
    elsif j.status in ('queued','running') then
      state:='running';
    else state:=j.status; err:=case when state='failed' and j.deadline<=clock_timestamp() then 'deadline' end;
    end if;
    analysis:=jsonb_build_object('operation_id',j.operation_id,'attempt',j.attempt,'status',state,
      'skips',replica_private.profile_inference_skips(j.operation_id,j.attempt,j.snapshot_id),
      'started_at',j.created_at,'updated_at',greatest(j.updated_at,a.finished_at),'error_code',err);
  end if;
  select * into s from public.style_profiles where persona_id=p.id and user_id=p_user_id order by version desc limit 1;
  if s.status='ready' and s.source_revision=p.data_revision and (s.source_snapshot_id is null or exists(
    select from public.personalization_snapshots where id=s.source_snapshot_id and source_stamp=p.source_stamp)) then
    profile:=jsonb_build_object('id',s.id,'persona_id',p.id,'version',s.version,'source_revision',s.source_revision,
      'status',s.status,'content',s.content,'created_at',s.created_at,'updated_at',s.updated_at,'model_name',s.model_name);
  end if;
  return jsonb_build_object('analysis',analysis,'profile',profile,'profile_state',case when profile is not null then 'ready'
    when state='running' then 'building' when s.id is not null then 'stale' else 'none' end);
end;
$$;
revoke all on function public.get_personalization_status(uuid,uuid,uuid) from public,anon,authenticated;
grant execute on function public.get_personalization_status(uuid,uuid,uuid) to service_role;
notify pgrst,'reload schema';
commit;
