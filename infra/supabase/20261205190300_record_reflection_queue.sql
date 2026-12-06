begin;
-- Keep the lifecycle rules for eligibility and completed reflection. Only the
-- queue knows about the interval between confirmation and the first snapshot.
do $$
begin
  if to_regprocedure('replica_private.get_record_reflection(uuid,uuid)') is null then
    alter function public.get_record_reflection(uuid,uuid) set schema replica_private;
  end if;
end;
$$;
create or replace function public.get_record_reflection(p_user_id uuid,p_record_id uuid)
returns text language plpgsql security invoker set search_path='' as $$
declare reflection text; j public.personalization_jobs;
begin
  reflection:=replica_private.get_record_reflection(p_user_id,p_record_id);
  if reflection in ('none','reflected') then return reflection; end if;
  -- The lifecycle reader already holds the active owner's persona lock.
  select jobs.* into j from public.records r join public.personas p on p.id=r.persona_id
    join public.personalization_jobs jobs on jobs.persona_id=p.id and jobs.source_stamp=p.source_stamp
    where r.user_id=p_user_id and r.id=p_record_id order by jobs.created_at desc,jobs.operation_id limit 1;
  if not found then return reflection; end if;
  if j.status in ('queued','running') and j.deadline<=clock_timestamp() then
    j:=replica_private.expire_personalization_job(j.operation_id);
  end if;
  if j.status in ('failed','unknown') then return 'failed'; end if;
  -- 'reflected' above wins for any included utterance from a mixed record.
  -- The app contract has no separate skipped state.
  if exists(select from public.profile_analysis_attempts a where a.operation_id=j.operation_id
    and a.attempt=j.attempt and a.status='completed') and exists(
      select from jsonb_array_elements(replica_private.profile_inference_skips(j.operation_id,j.attempt,j.snapshot_id)) skip
      cross join lateral jsonb_array_elements(skip->'utterances') utterance
      where utterance->>'record_id'=p_record_id::text)
    then return 'failed'; end if;
  -- A newly queued retry has no attempt/index yet; an older attempt's failure
  -- is not this job's failure.
  if j.attempt is null and j.status in ('queued','running') then return 'pending'; end if;
  return reflection;
end;
$$;
revoke all on function public.get_record_reflection(uuid,uuid) from public,anon,authenticated;
grant execute on function public.get_record_reflection(uuid,uuid) to service_role;
notify pgrst,'reload schema';
commit;
