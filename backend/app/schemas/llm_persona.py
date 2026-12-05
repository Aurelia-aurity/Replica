"""개인화 AI 요청·응답의 전송 스키마."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

MAX_HISTORY_PAIRS = 20
MAX_TEXT_CHARS = 16000
MAX_BODY_BYTES = 256 * 1024
DEFAULT_MAX_NEW_TOKENS = 160


def _nonblank(value: str) -> str:
    if not value.strip():
        raise PydanticCustomError("blank_text", "공백만 있는 입력")
    return value


def _unique(items: tuple[str, ...]) -> tuple[str, ...]:
    if len(set(items)) != len(items):
        raise PydanticCustomError("duplicate_items", "중복 항목")
    return items


WireId = Annotated[str, Field(pattern=r"\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z")]
Text = Annotated[str, Field(min_length=1, max_length=MAX_TEXT_CHARS), AfterValidator(_nonblank)]
Name = Annotated[str, Field(min_length=1, max_length=50), AfterValidator(_nonblank)]
Label = Annotated[str, Field(min_length=1, max_length=512), AfterValidator(_nonblank)]
StyleItems = Annotated[tuple[Label, ...], Field(max_length=16, strict=False), AfterValidator(_unique)]
Revision = Annotated[int, Field(ge=0)]
Version = Annotated[int, Field(ge=1)]
FinishReason = Literal["stop", "length"]


class WireModel(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class PersonaIdentity(WireModel):
    display_name: Name
    provider_address: Name | None


class SpeechStyle(WireModel):
    tone: StyleItems
    address_terms: StyleItems
    sentence_endings: StyleItems
    frequent_expressions: StyleItems


class StyleContent(WireModel):
    schema_version: Annotated[int, Field(ge=1, le=1)]
    speech_style: SpeechStyle
    conversation_habits: StyleItems
    limitations: StyleItems


class ProfileVersion(WireModel):
    id: WireId
    version: Version
    source_revision: Revision


class StyleProfile(ProfileVersion):
    source_snapshot_id: WireId
    content: StyleContent


class Evidence(WireModel):
    chunk_id: WireId
    record_id: WireId
    text_version_id: WireId
    speaker_role: Literal["persona", "provider", "other"]
    content: Text


class HistoryPair(WireModel):
    user: Text
    assistant: Text


class PersonaRequest(WireModel):
    request_id: WireId
    persona_id: WireId
    persona: PersonaIdentity
    source_revision: Revision
    message: Text
    history: Annotated[tuple[HistoryPair, ...], Field(max_length=MAX_HISTORY_PAIRS, strict=False)]
    max_new_tokens: Annotated[int, Field(ge=1, le=1024)]
    style_profile: StyleProfile
    evidence: Annotated[tuple[Evidence, ...], Field(max_length=10, strict=False)]

    @model_validator(mode="after")
    def verify_context(self) -> "PersonaRequest":
        if self.source_revision != self.style_profile.source_revision:
            raise PydanticCustomError("profile_revision", "프로필 원본 개정 불일치")
        if len({row.chunk_id for row in self.evidence}) != len(self.evidence):
            raise PydanticCustomError("duplicate_evidence", "근거 ID 중복")
        return self


class HistoryContext(WireModel):
    used_history_turns: Annotated[int, Field(ge=0, le=MAX_HISTORY_PAIRS)]
    dropped_history_turns: Annotated[int, Field(ge=0, le=MAX_HISTORY_PAIRS)]


class PersonaSuccess(WireModel):
    request_id: WireId
    message: Text
    finish_reason: FinishReason
    ai_generated: bool
    context: HistoryContext
    applied_profile: ProfileVersion
    evidence_used: tuple[WireId, ...]
    model_name: Label
