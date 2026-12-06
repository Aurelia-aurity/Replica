from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue


class AnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation_id: UUID | None = None


class SkippedUtterance(BaseModel, frozen=True):
    utterance_id: UUID
    record_id: UUID


class InferenceSkip(BaseModel, frozen=True):
    stage: Literal["analyze", "merge"]
    node_id: UUID
    request_id: UUID
    label: Literal["INFERENCE_FAILED"]
    http_status: Literal[500]
    utterances: tuple[SkippedUtterance, ...]


class AnalysisStatus(BaseModel, frozen=True, hide_input_in_errors=True):
    operation_id: UUID
    attempt: int | None
    status: Literal["running", "succeeded", "failed", "unknown"]
    error_code: str | None
    started_at: datetime
    updated_at: datetime
    skips: tuple[InferenceSkip, ...] = ()


class PublishedProfile(BaseModel, frozen=True, hide_input_in_errors=True):
    id: UUID
    persona_id: UUID
    version: int
    source_revision: int
    status: Literal["ready"]
    content: dict[str, JsonValue]
    model_name: str
    created_at: datetime
    updated_at: datetime


class ProfileStatus(BaseModel, frozen=True, hide_input_in_errors=True):
    profile: PublishedProfile | None
    profile_state: Literal["none", "building", "ready", "stale"]
    analysis: AnalysisStatus | None
