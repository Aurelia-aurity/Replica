"""개인화 입력을 마스킹하고 보낼 바이트를 확정한다."""

from dataclasses import dataclass
from typing import Final

from pydantic import Field, ValidationError

from app.clients.llm import to_history_pairs
from app.core.errors import AppError
from app.schemas.chat import ChatTurn
from app.schemas.llm_persona import MAX_BODY_BYTES, HistoryPair, PersonaRequest, Text, WireModel
from app.services import input_masking

_SAFE_MESSAGE: Final = "답변을 만들지 못했어요. 잠시 후 다시 시도해 주세요."


def payload_error(exc: ValidationError) -> AppError:
    oversized = any(entry["type"] in {"string_too_long", "too_long"}
                    for entry in exc.errors(include_input=False, include_context=False))
    return AppError(502, "AI_FAILED", _SAFE_MESSAGE, retryable=False, stage="llm",
                    db_error_code="llm_payload_too_large" if oversized else "llm_invalid_request")


@dataclass(frozen=True, slots=True)
class PreparedPersonaRequest:
    request: PersonaRequest
    body: bytes


class _MaskedBaseline(WireModel):
    message: Text
    history: tuple[HistoryPair, ...] = Field(max_length=20, strict=False)


def mask_baseline_request(message: str, history: list[ChatTurn]) -> tuple[str, list[ChatTurn]]:
    """기존 기본 답변 이력 규칙을 적용한 뒤, 전송에 쓸 질문과 이력을 마스킹한다."""
    try:
        masked = input_masking.mask_request_fields(
            message, [{"user": pair["user"], "assistant": pair["assistant"]} for pair in to_history_pairs(history)], [],
        )
        raw_history = masked["history"]
        if not isinstance(raw_history, (list, tuple)):
            raise TypeError("masked history must be a list or tuple")
        validated = _MaskedBaseline.model_validate({
            "message": masked["message"], "history": raw_history,
        })
        return validated.message, [
            turn for pair in validated.history
            for turn in (ChatTurn(role="user", content=pair.user), ChatTurn(role="assistant", content=pair.assistant))
        ]
    except Exception:  # 개인정보 마스킹 경계에서 예외의 원문 전파를 막는다.
        raise AppError(502, "AI_FAILED", _SAFE_MESSAGE, retryable=False, stage="llm",
                       db_error_code="llm_masking_failed") from None


def prepare_persona_request(request: PersonaRequest) -> PreparedPersonaRequest:
    """이미 필드 한도를 검증한 입력만 마스커에 전달한다."""
    try:
        masked = input_masking.mask_request_fields(
            request.message,
            [{"user": pair.user, "assistant": pair.assistant} for pair in request.history],
            [item.model_dump() for item in request.evidence],
            style_profile=request.style_profile.model_dump(),
            persona={"display_name": request.persona.display_name, "provider_address": request.persona.provider_address},
        )
        # 본문에 포함되는 다섯 입력 필드는 원본 객체에서 가져오지 않는다.
        masked_dto = PersonaRequest.model_validate({
            "request_id": request.request_id, "persona_id": request.persona_id,
            "source_revision": request.source_revision, "max_new_tokens": request.max_new_tokens,
            "message": masked["message"], "history": masked["history"], "evidence": masked["evidence"],
            "style_profile": masked["style_profile"], "persona": masked["persona"],
        })
    except Exception:  # 마스커/반환값은 개인정보 경계다. 종류와 무관하게 원문·예외를 모두 차단한다.
        raise AppError(502, "AI_FAILED", _SAFE_MESSAGE, retryable=False, stage="llm",
                       db_error_code="llm_masking_failed") from None

    try:
        for drop in range(len(masked_dto.history) + 1):
            # 검증된 DTO에서 이력의 접두부를 제거해도 필드 스키마는 유지된다.
            outgoing = masked_dto if drop == 0 else masked_dto.model_copy(
                update={"history": masked_dto.history[drop:]},
            )
            body = outgoing.model_dump_json().encode("utf-8")
            if len(body) <= MAX_BODY_BYTES:
                return PreparedPersonaRequest(outgoing, body)
    except (UnicodeError, ValueError):
        raise AppError(502, "AI_FAILED", _SAFE_MESSAGE, retryable=False, stage="llm",
                       db_error_code="llm_invalid_request") from None
    raise AppError(502, "AI_FAILED", _SAFE_MESSAGE, retryable=False, stage="llm",
                   db_error_code="llm_payload_too_large")
