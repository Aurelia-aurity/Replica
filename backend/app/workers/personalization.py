"""One poll of the separate profile worker; never invoked by the HTTP app."""
from dataclasses import dataclass
from typing import Literal, assert_never
from uuid import UUID

from encoding_types import EncodingError
from profile_contract import ProfileError
from pydantic import BaseModel

from app.clients.profile_analysis import BudgetExceeded, NodeFailure, ProfileClient
from app.db import ConflictError, Database, DatabaseError, ValidationError
from app.db.worker_queue import Job, Snapshot, claim, parse_worker_row
from app.services.profile_analysis import Analysis, Binding, SkipLimit
from app.services.query_encoder import QueryEncoderUnavailable
from app.services.record_index import EncoderBindingError, RecordEncoder, prepare_index


class Receipt(BaseModel, frozen=True, hide_input_in_errors=True):
    publication_state: Literal["committed", "not_committed", "unresolved"]
    status: Literal["running", "failed", "unknown", "completed"]

    @classmethod
    async def read(cls, job: Job) -> "Receipt":
        return parse_worker_row(cls, await job.step("result", {}), DatabaseError(code="invalid_receipt"))


@dataclass(frozen=True, slots=True)
class Worker:
    encoder: RecordEncoder
    client: ProfileClient
    binding: Binding
    masking_policy_version: str
    synthetic_personas: frozenset[UUID] | None = None  # Optional isolated fixture scope.

    async def run_once(self, database: Database, lease_seconds: int) -> bool:
        """Poll once. Run serially; no implicit retry loop."""
        job = await claim(database, lease_seconds)
        if job is None:
            return False
        try:
            await self._process(job)
        except ConflictError as error:
            if error.code != "55000":
                raise
            await job.finish("conflict")
        return True

    async def _process(self, job: Job) -> None:
        if self.synthetic_personas is not None and job.lease.persona_id not in self.synthetic_personas:
            # Do not read a transcript, contact AI, or infer that a prior publication failed.
            await job.finish("failed" if job.lease.attempt is None else "unknown")
            return
        if job.lease.attempt is not None:
            receipt = await Receipt.read(job)
            if job.lease.publishing_root or receipt.publication_state != "unresolved":
                await self._close(job, receipt)
                return
        try:
            snapshot = Snapshot.from_rpc(await job.step("snapshot", {"runtime": self.binding.model_dump(),
                "masking_policy_version": self.masking_policy_version}))
            await prepare_index(job, snapshot, self.encoder)
            root = await Analysis(job, self.client, self.binding).root(snapshot)
        except (BudgetExceeded, EncodingError, ProfileError, QueryEncoderUnavailable, EncoderBindingError, ValidationError):
            await job.step("abort_before_publish", {})
            return
        except SkipLimit:
            await job.step("abort_before_publish", {"reason": "inference_skip_limit"})
            return
        except NodeFailure as exc:
            await job.finish(exc.status)
            return
        await job.step("reserve_publish", {"root_node_id": root})
        try:
            await job.step("publish", {"root_node_id": root})
        except DatabaseError:
            # A failed receipt read propagates. The durable reservation ensures
            # reclaim can only reconcile; neither publish nor AI is replayed.
            receipt = await Receipt.read(job)
            await self._close(job, receipt)
        else:
            await job.finish("succeeded")

    async def _close(self, job: Job, receipt: Receipt) -> None:
        match receipt.publication_state:
            case "committed":
                await job.finish("succeeded")
            case "not_committed":
                await job.finish("unknown" if receipt.status == "unknown" else "failed")
            case "unresolved":
                await job.finish("unknown")
            case unreachable:
                assert_never(unreachable)
