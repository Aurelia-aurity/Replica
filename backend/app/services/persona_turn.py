"""결속된 개인화 턴을 발송하고 같은 시도에만 결과를 저장한다."""

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError

from app import db
from app.clients.llm import PersonaLLM
from app.core.errors import INTERNAL_MESSAGE, AppError
from app.schemas.chat import EvidenceNone, StoredEvidenceAvailable, StoredEvidenceItem, StoredReplyEvidence
from app.services.input_masking import mask_text
from app.schemas.llm_persona import DEFAULT_MAX_NEW_TOKENS, PersonaRequest
from app.services.persona_readiness import PersonaContext, confirm_persona_identity, source_changed
from app.services.persona_request import PreparedPersonaRequest, payload_error, prepare_persona_request
from app.services.turn_binding import InvalidStageRow, TurnKey

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PersonaAttempt:
    turn: TurnKey
    request_id: UUID
    number: int

    @property
    def turn_id(self) -> UUID | str:
        return self.turn.id

    def matches(self, row: db.Row) -> bool:
        return (
            self.turn.matches(row)
            and row.get("llm_request_id") == str(self.request_id)
            and type(row.get("llm_attempt")) is int
            and row["llm_attempt"] == self.number
        )


@dataclass(frozen=True, slots=True)
class PersonaTurnInput:
    context: PersonaContext
    message: str
    history: tuple[db.Row, ...]


async def reconcile_llm_save(
    user_db: db.UserDatabase, attempt: PersonaAttempt, error: Exception,
) -> db.Row | None:
    """명시적 거절 또는 확정 실패만 None으로 돌려준다."""
    if isinstance(error, AppError) or (
        isinstance(error, db.DatabaseError) and not error.outcome_unknown
        and error.code not in {"invalid_response", "owner_mismatch"}
    ):
        return None
    try:
        saved = await user_db.get_turn(attempt.turn_id)
    except Exception as lookup_error:
        logger.warning("대화 저장 결과 조회 실패 type=%s", type(lookup_error).__name__)
        raise AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm") from None
    if attempt.matches(saved):
        status = saved.get("answer_status")
        if status == "done":
            return saved
        if status == "failed" and "answer" in saved and saved["answer"] is None:
            return None
    # 진행 중이거나 일치하지 않는 행은 이 저장의 확정 실패를 뜻하지 않는다.
    raise AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm") from None


async def reply_evidence(user_db: db.UserDatabase, prepared: PreparedPersonaRequest,
                         used_ids: tuple[str, ...]) -> StoredReplyEvidence:
    """Resolve only cited chunks, using the same masked excerpt the model saw."""
    if not used_ids:
        return EvidenceNone()
    request = prepared.request
    sent = {item.chunk_id: item for item in request.evidence}
    records: dict[str, db.Row] = {}
    items: list[StoredEvidenceItem] = []
    for chunk_id in used_ids:
        cited = sent[chunk_id]
        if cited.record_id not in records:
            record = await user_db.get_record(cited.record_id)
            if record["persona_id"] != request.persona_id or record["status"] != "ready":
                raise source_changed()
            records[cited.record_id] = record
        record = records[cited.record_id]
        items.append(StoredEvidenceItem(record_id=UUID(cited.record_id), file_name=mask_text(record["original_name"]),
                                  date=datetime.fromisoformat(record["created_at"]).date(),
                                  excerpt=cited.content))
    return StoredEvidenceAvailable(items=tuple(items))


async def run_persona_turn(
    user_db: db.UserDatabase, llm: PersonaLLM, attempt: PersonaAttempt, *,  # DB, 모델, 실행권, 입력은 독립 계약이다.
    inputs: PersonaTurnInput,
) -> db.Row:
    """필드 검증과 마스킹을 마친 뒤에만 DB 확인과 단일 POST를 실행한다."""
    started = time.perf_counter()
    source = inputs.context.source
    bound = False
    saving = False
    try:
        # 요청 준비 실패도 이후 기본 답변으로 바뀌지 않도록 문맥 결속을 먼저 남긴다.
        binding = await user_db.bind_persona_chat_turn(
            attempt.turn_id, request_id=attempt.request_id, snapshot_id=source.source_snapshot_id,
            build_id=source.index_build_id, profile_id=source.profile.id,
        )
        if (binding.get("turn_id"), binding.get("request_id"), binding.get("attempt")) != (
            str(attempt.turn_id), str(attempt.request_id), attempt.number,
        ) or type(binding.get("attempt")) is not int:
            raise InvalidStageRow("llm")
        bound = True
        try:
            request = PersonaRequest.model_validate({
                "request_id": str(attempt.request_id), "persona_id": inputs.context.persona_id,
                "persona": inputs.context.identity, "source_revision": source.source_revision,
                "message": inputs.message, "history": inputs.history,
                "max_new_tokens": DEFAULT_MAX_NEW_TOKENS,
                "style_profile": source.profile, "evidence": source.evidence,
            })
        except ValidationError as exc:
            raise payload_error(exc) from None
        prepared = prepare_persona_request(request)
        await user_db.check_persona_chat_turn(
            attempt.turn_id, request_id=attempt.request_id, attempt=attempt.number,
        )
        await confirm_persona_identity(user_db, inputs.context, prepared.request.persona)
        result = await llm.generate_persona(prepared)
        evidence = await reply_evidence(user_db, prepared, result.evidence_used)
        ms = int((time.perf_counter() - started) * 1000)
        saving = True
        return await user_db.finish_persona_chat_turn(
            attempt.turn_id, request_id=attempt.request_id, attempt=attempt.number,
            ok=True, text=result.text, elapsed_ms=ms, finish_reason=result.finish_reason,
            evidence=evidence,
        )
    except InvalidStageRow:
        raise
    except Exception as exc:  # 실행권을 획득한 시도를 실패 처리하고 예기치 않은 예외는 숨긴다.
        if saving:
            saved = await reconcile_llm_save(user_db, attempt, exc)
            if saved is not None:
                return saved
        match exc:
            case AppError():
                diagnostic = exc.db_error_code or "llm_failed"
                translated = None
            case db.ConflictError(code="55000"):
                translated = source_changed()
                diagnostic = translated.db_error_code or "llm_failed"
            case db.DatabaseError(outcome_unknown=True) if saving:
                translated = AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm")
                diagnostic = "llm_failed"
            case db.DatabaseError():
                translated = None
                diagnostic = "llm_failed"
            case _:
                translated = AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm")
                diagnostic = "llm_failed"
        try:
            ms = int((time.perf_counter() - started) * 1000)
            if bound:
                await user_db.finish_persona_chat_turn(
                    attempt.turn_id, request_id=attempt.request_id, attempt=attempt.number,
                    ok=False, error_code=diagnostic, elapsed_ms=ms,
                )
            else:
                await user_db.finish_chat_stage(
                    attempt.turn_id, "llm", request_id=attempt.request_id, attempt=attempt.number,
                    ok=False, error_code=diagnostic, elapsed_ms=ms,
                )
        except Exception as record_error:
            logger.warning("개인화 실패 기록 저장 실패 type=%s", type(record_error).__name__)
        if translated is not None:
            raise translated from None
        raise
