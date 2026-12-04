"""삭제 작업 응답 형식 (contracts/app-backend/api-spec.md '삭제 작업 객체').

경로 목록(`manifest`)·소유 토큰(`lease_token`)·`user_id` 등 앱에 보내지 않는 필드는 응답 모델에 두지 않는다.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class DeletionJobOut(BaseModel):
    id: UUID
    target_type: Literal["record", "session", "persona", "account"]
    target_id: UUID
    status: Literal["pending", "running", "failed", "completed"]
    remaining_steps: list[str]
    attempt_count: int
    last_error_code: str | None
    next_attempt_at: datetime | None = None
    parent_job_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class DeletionJobList(BaseModel):
    items: list[DeletionJobOut]
    limit: int
    offset: int
