"""저장 답변을 응답 및 음성 합성에 넘기는 검증 경계."""

from dataclasses import dataclass

from pydantic import ValidationError

from app.core.errors import INTERNAL_MESSAGE, AppError
from app.db import Row
from app.schemas.chat import ChatTextResponse, ReplyEvidence, Timings
from app.services.persona_turn import PersonaAttempt
from app.services.turn_binding import InvalidStageRow, StageClaim


def validate_saved_reply(turn: Row, fallback_model: str, total_ms: int) -> ChatTextResponse:
    """최초 저장·복구와 재사용에 같은 응답 검증을 적용한다."""
    try:
        legacy = turn["llm_request_id"] is None
        finish_reason, llm_ms = turn["finish_reason"], turn["llm_ms"]
        model_name = turn.get("model_name") if legacy else turn["model_name"]
        reply = ChatTextResponse(
            turn_id=turn["id"], answer=turn["answer"],
            finish_reason="stop" if legacy and finish_reason is None else finish_reason,
            model_name=model_name or fallback_model, timings=Timings(llm_ms=llm_ms, total_ms=total_ms),
            evidence=turn.get("evidence"),
        )
    except (KeyError, ValidationError):
        raise AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm") from None
    if not reply.answer.strip() or (reply.timings.llm_ms is None and not legacy) or (
        reply.timings.llm_ms is not None and reply.timings.llm_ms < 0
    ):
        raise AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm")
    return reply


@dataclass(frozen=True, slots=True)
class LlmStageResult:
    text: str
    finish_reason: str
    model_name: str
    llm_ms: int
    attempt: int
    evidence: ReplyEvidence | None = None

    @classmethod
    def from_saved(cls, saved: Row, attempt: PersonaAttempt, fallback_model: str) -> "LlmStageResult":
        """음성 합성과 앱 응답에는 현재 시도의 저장된 답변만 넘긴다."""
        if not attempt.matches(saved) or saved.get("answer_status") != "done":
            raise InvalidStageRow("llm")
        reply = validate_saved_reply(saved, fallback_model, 0)
        if reply.timings.llm_ms is None:
            raise InvalidStageRow("llm")
        return cls(reply.answer, reply.finish_reason, reply.model_name, reply.timings.llm_ms,
                   attempt.number, reply.evidence)


@dataclass(frozen=True, slots=True)
class TtsStageResult:
    ok: bool
    audio_base64: str | None
    audio_format: str | None
    tts_ms: int
    claim: StageClaim | None = None  # 재합성 또는 저장 불명인 경우에는 쓰지 않는다.
