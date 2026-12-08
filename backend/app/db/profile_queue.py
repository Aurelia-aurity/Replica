"""Request-side queue adapter. The verified request supplies the owner, never the body."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ValidationError

from app.db.errors import DatabaseError
from app.db.repository import UserDatabase
from app.schemas.profile_status import AnalysisStatus, ProfileStatus


class JobIdentity(BaseModel, frozen=True, hide_input_in_errors=True):
    operation_id: UUID
    persona_id: UUID
    user_id: UUID


class Enqueued(BaseModel, frozen=True, hide_input_in_errors=True):
    created: bool
    job: JobIdentity


class ProfileQueue:
    def __init__(self, db: UserDatabase, persona_id: UUID) -> None:
        self.db = db
        self.persona_id = persona_id

    async def status(self, operation_id: UUID | None = None) -> ProfileStatus:
        raw = await self.db._rpc("get_personalization_status", p_persona_id=str(self.persona_id),
                                 p_operation_id=str(operation_id) if operation_id else None)
        try:
            return ProfileStatus.model_validate(raw)
        except ValidationError:
            raise DatabaseError(code="invalid_response") from None

    async def request(self, operation_id: UUID | None, deadline: datetime) -> tuple[bool, AnalysisStatus]:
        raw = await self.db._rpc("enqueue_personalization_job", p_persona_id=str(self.persona_id),
                                 p_operation_id=str(operation_id) if operation_id else None, p_deadline=deadline.isoformat())
        try:
            result = Enqueued.model_validate(raw)
        except ValidationError:
            raise DatabaseError(code="invalid_response") from None
        if result.job.persona_id != self.persona_id or str(result.job.user_id) != self.db.user_id:
            raise DatabaseError(code="owner_mismatch")
        analysis = (await self.status(result.job.operation_id)).analysis
        if analysis is None or analysis.operation_id != result.job.operation_id:
            raise DatabaseError(code="invalid_response")
        return result.created, analysis
