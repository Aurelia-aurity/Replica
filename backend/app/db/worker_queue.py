"""Service-role client for the fixed queue RPCs; no end-user session or caller-supplied owner."""
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue, ValidationError as ModelError

from app.db import Database, DatabaseError, ValidationError


def parse_worker_row[T: BaseModel](model: type[T], raw: JsonValue, failure: DatabaseError) -> T:
    """Keep malformed service responses out of runner exceptions and tracebacks."""
    try:
        return model.model_validate(raw)
    except ModelError:
        raise failure from None


class Lease(BaseModel, frozen=True, hide_input_in_errors=True):
    operation_id: UUID
    persona_id: UUID
    snapshot_id: UUID
    build_id: UUID
    generation: int = Field(gt=0)
    deadline: datetime
    attempt: int | None
    publishing_root: UUID | None


class Unit(BaseModel, frozen=True, hide_input_in_errors=True):
    id: UUID
    record_id: UUID
    text_version_id: UUID
    ordinal: int
    text: str
    role: Literal["persona", "provider", "other"]
    speaker: str | None
    date: str | None


class Snapshot(BaseModel, frozen=True, hide_input_in_errors=True):
    manifest: tuple[Unit, ...]
    source_revision: int
    attempt: int
    versions: dict[UUID, int]

    @classmethod
    def from_rpc(cls, raw: JsonValue) -> "Snapshot":
        return parse_worker_row(cls, raw, ValidationError(code="invalid_snapshot"))


@dataclass(frozen=True, slots=True)
class Job:
    database: Database
    lease: Lease
    lease_seconds: int

    def _fence(self) -> dict[str, JsonValue]:
        return {"p_operation_id": str(self.lease.operation_id), "p_generation": self.lease.generation}

    async def step(self, name: str, payload: dict[str, JsonValue]) -> JsonValue:
        return await self.database._request("POST", "/rest/v1/rpc/run_personalization_step", server=True,
            body={**self._fence(), "p_step": name, "p_input": payload})

    async def renew(self) -> None:
        await self.database._request("POST", "/rest/v1/rpc/renew_personalization_job", server=True,
            body={**self._fence(), "p_lease_seconds": self.lease_seconds})

    async def finish(self, status: Literal["failed", "succeeded", "unknown", "conflict"]) -> None:
        await self.database._request("POST", "/rest/v1/rpc/finish_personalization_job", server=True,
            body={**self._fence(), "p_status": status})


async def claim(database: Database, seconds: int) -> Job | None:
    raw = await database._request("POST", "/rest/v1/rpc/claim_personalization_job", server=True,
                                  body={"p_lease_seconds": seconds})
    # Composite RPCs are represented as a row or a one-row PostgREST array.
    if isinstance(raw, list):
        if len(raw) > 1:
            raise DatabaseError(code="invalid_response")
        raw = next(iter(raw), None)
    if raw is None or isinstance(raw, dict) and raw.get("operation_id") is None:
        return None
    return Job(database, parse_worker_row(Lease, raw, DatabaseError(code="invalid_lease")), seconds)
