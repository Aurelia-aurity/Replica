"""현재 DB 스냅샷에서 개인화 요청에 쓸 자료를 읽는다."""

import logging
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, ValidationError

from app import db
from app.core.errors import AppError
from app.schemas.llm_persona import (
    Evidence, PersonaIdentity, Revision, StyleProfile, Version, WireId, WireModel,
)
from app.services.persona_request import payload_error
from app.services.query_encoder import QueryEncoderUnavailable, get_query_encoder
from app.services.turn_binding import InvalidStageRow

logger = logging.getLogger(__name__)


class _RowModel(WireModel):
    model_config = ConfigDict(extra="ignore")


class _PersonaRow(_RowModel):
    id: WireId
    source_stamp: WireId
    data_revision: Revision
    name: str
    display_name: str | None
    provider_address: str | None


class _PublishedProfile(_RowModel):
    id: WireId
    source_snapshot_id: WireId
    source_revision: Revision
    version: Version


class _Profile(StyleProfile):
    model_config = ConfigDict(extra="ignore")


class _Evidence(Evidence):
    model_config = ConfigDict(extra="ignore")


class SourceContext(_RowModel):
    source_stamp: WireId
    source_revision: Revision
    source_snapshot_id: WireId
    index_build_id: WireId
    profile: _Profile
    evidence: tuple[_Evidence, ...] = Field(max_length=10, strict=False)


@dataclass(frozen=True, slots=True)
class PersonaContext:
    persona_id: str
    identity: PersonaIdentity
    source: SourceContext


@dataclass(frozen=True, slots=True)
class BaselineCandidate:
    persona_id: WireId


def source_changed() -> AppError:
    return AppError(409, "CONFLICT", "자료가 변경됐어요. 새로고침 후 다시 시도해 주세요.",
                    retryable=False, stage="llm", db_error_code="llm_source_changed")


async def confirm_persona_identity(user_db: db.UserDatabase, context: PersonaContext, identity: PersonaIdentity) -> None:
    """스탬프에 반영되지 않는 이름·호칭 변경도 발송 직전에 확인한다."""
    raw = await user_db.get_persona(context.persona_id)
    try:
        row = _PersonaRow.model_validate(raw)
    except ValidationError as exc:
        raise payload_error(exc) from None
    if (
        (row.id, row.source_stamp, row.data_revision)
        != (context.persona_id, context.source.source_stamp, context.source.source_revision)
        or (row.display_name or row.name, row.provider_address) != (identity.display_name, identity.provider_address)
    ):
        raise source_changed()


def _encoder_unavailable(diagnostic: Literal["llm_encoder_unavailable", "llm_encoder_mismatch"]) -> AppError:
    logger.warning("개인화 검색을 사용할 수 없습니다 diagnostic=%s", diagnostic)
    return AppError(503, "AI_UNAVAILABLE", "개인화 검색을 사용할 수 없어요.",
                    stage="llm", retryable=False)


async def resolve_persona_context(
    user_db: db.UserDatabase, session_id: UUID | str, question: str,
) -> PersonaContext | BaselineCandidate:
    """게시 프로필이 없으면 발송 전 재확인할 대상을 반환한다."""
    session = await user_db.get_session(session_id)
    if session.get("id") != str(session_id):
        raise InvalidStageRow("llm")
    try:
        persona = _PersonaRow.model_validate(await user_db.get_persona(session["persona_id"]))
        if str(persona.id) != session["persona_id"]:
            raise InvalidStageRow("llm")
        published = await user_db.get_current_style_profile(persona.id)
        if published is None:
            latest = _PersonaRow.model_validate(await user_db.get_persona(persona.id))
            if (persona.source_stamp, persona.data_revision) != (latest.source_stamp, latest.data_revision):
                raise source_changed()
            return BaselineCandidate(persona.id)
        profile = _PublishedProfile.model_validate(published)
    except ValidationError as exc:
        raise payload_error(exc) from None
    if profile.source_revision != persona.data_revision:
        raise source_changed()
    try:
        identity = PersonaIdentity(display_name=persona.display_name or persona.name,
                                   provider_address=persona.provider_address)
    except ValidationError as exc:
        # 앱이 이름(SC-13)과 호칭(SC-07) 중 어디를 고칠지 알 수 있게 필드 이름만 알린다. 둘 다 틀리면 이름이 먼저다.
        field = exc.errors(include_input=False)[0]["loc"][0]
        raise AppError(422, "INVALID_INPUT", "대화 상대의 이름과 호칭을 확인해 주세요.",
                       stage="llm", retryable=False, field=str(field)) from None
    try:
        encoder = get_query_encoder()
        if encoder is None:
            raise QueryEncoderUnavailable
        embedding = await encoder.encode(question)
    except Exception:  # 로컬 어댑터 경계. 질문이나 모델 예외 원문을 노출하지 않는다.
        raise _encoder_unavailable("llm_encoder_unavailable") from None
    try:
        row = await user_db.read_persona_context(
            persona.id, embedding_model=embedding.model_id, embedding_revision=embedding.revision,
            query_embedding=embedding.vector, limit=10, min_similarity=0.5,
        )
    except db.ConflictError as exc:
        if exc.code == "55000":
            raise source_changed() from None
        raise
    except db.ValidationError:
        raise _encoder_unavailable("llm_encoder_mismatch") from None
    try:
        source = SourceContext.model_validate(row)
    except ValidationError as exc:
        raise payload_error(exc) from None
    if (
        (source.source_stamp, source.source_revision) != (persona.source_stamp, persona.data_revision)
        or source.source_snapshot_id != source.profile.source_snapshot_id
        or source.source_revision != source.profile.source_revision
        or (source.profile.id, source.profile.version, source.source_snapshot_id)
        != (profile.id, profile.version, profile.source_snapshot_id)
    ):
        raise source_changed()
    return PersonaContext(persona.id, identity, source)
