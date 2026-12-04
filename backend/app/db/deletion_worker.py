"""Run a claimed deletion job from a trusted backend worker."""
from __future__ import annotations

from .errors import DatabaseError, DatabaseUnavailableError, NotFoundError
from .repository import Database, Identifier, Row, _id, _one


def _record_paths(job: Row) -> list[str]:
    manifest = job.get("manifest")
    if not isinstance(manifest, dict):
        raise DatabaseError(code="invalid_response")
    entries = manifest.get("paths", [manifest] if "object_path" in manifest else [])
    if not isinstance(entries, list) or not entries:
        raise DatabaseError(code="invalid_response")

    target = _id(job.get("target_id"))
    target_type = job.get("target_type")
    if target_type not in ("record", "persona", "account"):
        raise DatabaseError(code="invalid_response")
    owner = job.get("user_id") or manifest.get("owner_id")
    if target_type == "account":
        owner = owner or target
        if _id(owner) != target:
            raise DatabaseError(code="invalid_response")
    result = []
    for entry in entries:
        if (not isinstance(entry, dict) or entry.get("bucket_id") != "replica-records"
                or not isinstance(entry.get("object_path"), str)):
            raise DatabaseError(code="invalid_response")
        path = entry["object_path"]
        parts = path.split("/")
        if len(parts) != 3 or parts[2] != "original" or _id(parts[0]) != parts[0] or _id(parts[1]) != parts[1]:
            raise DatabaseError(code="invalid_response")
        # Old record manifests kept only a path, even when Auth cascades had cleared user_id.
        if ((owner is not None and parts[0] != _id(owner))
                or (owner is None and target_type != "record")
                or (target_type == "record" and parts[1] != target)
                or (target_type == "persona" and _id(entry.get("persona_id")) != target)):
            raise DatabaseError(code="invalid_response")
        result.append(path)
    return result


class DeletionWorker:
    """Execute work for claims from the DB, never IDs or storage paths supplied by the app."""

    def __init__(self, database: Database):
        self._database = database

    async def _rpc(self, name: str, **body):
        return await self._database._request("POST", "/rest/v1/rpc/" + name, server=True, body=body)

    async def _heartbeat(self, job_id: str, lease: str) -> None:
        await self._rpc("heartbeat_deletion_job", p_job_id=job_id, p_lease_token=lease)

    async def _effect(self, job: Row, job_id: str, lease: str, step: str) -> str | None:
        if step == "database":
            # SQL performs the row deletions and advances the step in one transaction.
            return None
        if step in ("external_index", "adapter"):
            # No such store is configured. Preserve the step if an existing job requests it.
            return step + "_error"
        if step not in ("storage", "auth"):
            raise DatabaseError(code="invalid_response")

        if step == "storage":
            try:
                paths = _record_paths(job)
            except DatabaseError:
                return "storage_error"
            for path in paths:
                await self._heartbeat(job_id, lease)
                try:
                    await self._database._request("DELETE", "/storage/v1/object/replica-records",
                        server=True, body={"prefixes": [path]})
                except DatabaseUnavailableError:
                    return "storage_unavailable"
                except DatabaseError:
                    return "storage_error"
            return None

        target = _id(job.get("target_id"))
        if job.get("target_type") != "account" or job.get("user_id") not in (None, target):
            return "auth_error"
        if job.get("user_id") is None:
            return None  # ON DELETE SET NULL proves that Auth is already gone.
        await self._heartbeat(job_id, lease)
        try:
            await self._database._request("DELETE", "/auth/v1/admin/users/" + target,
                server=True, body={"should_soft_delete": False})
        except NotFoundError as error:
            if error.code != "user_not_found":
                return "auth_error"
        except DatabaseError:
            return "auth_error"
        return None

    async def run_once(self, *, job_id: Identifier | None = None) -> Row | None:
        """Claim one job and process it until it completes, fails, or must wait."""
        data = await self._rpc("claim_deletion_job", p_job_id=None if job_id is None else _id(job_id))
        if data is None or data == [] or data == [None]:
            return None
        job = _one(data, empty_error=DatabaseError)
        if "id" in job and job["id"] is None:
            return None
        current_id, lease = _id(job.get("id")), _id(job.get("lease_token"))
        while job.get("status") == "running":
            steps = job.get("remaining_steps")
            if not isinstance(steps, list) or not steps or not isinstance(steps[0], str):
                raise DatabaseError(code="invalid_response")
            step = steps[0]
            error = await self._effect(job, current_id, lease, step)
            updated = _one(await self._rpc("finish_deletion_step", p_job_id=current_id, p_lease_token=lease,
                p_step=step, p_ok=error is None, p_error_code=error), empty_error=DatabaseError)
            if updated.get("id") != current_id or updated.get("status") not in ("running", "pending", "failed", "completed"):
                raise DatabaseError(code="invalid_response")
            if updated["status"] == "running" and (
                updated.get("lease_token") != lease or updated.get("remaining_steps") != steps[1:]
            ):
                raise DatabaseError(code="invalid_response")
            job = updated
        return job
