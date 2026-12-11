"""대화 턴의 단계(STT·LLM·TTS) 처리: 텍스트 대화와 음성 대화가 함께 쓴다.

규칙의 원본은 backend-db 명세 '호출 규칙', backend-ai 명세 '타임아웃과 수동 재시도'다.
- `start_chat_stage`로 실행권을 얻은 요청만 외부(STT·AI·TTS)를 부른다. 자동 재시도는 TTS에만 있다(첫 시도 + 재시도 2번, 앱 대기 3분 안).
- AI 요청 ID는 호출 전에 만들어 DB(`start_chat_stage`)에 먼저 기록하고, 같은 ID로 AI를 부르고, 결과를 저장할 때 확인한다.
- 외부 호출이 실패하면 그 시도 번호로 실패를 기록한다. 질문·답변·예외 원문은 기록하지 않는다.
- 실행 중(pending)인 단계는 제한 시간을 넘긴 것만 실패로 닫고, 아니면 409로 거절한다. TTS는 앱 대기 시간(180초)까지 닫지 않는다.
"""

import asyncio
import base64
import logging
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from app import db
from app.clients.llm import MAX_HISTORY_PAIRS, MAX_TEXT_CHARS, LLMClient, PersonaLLM, to_history_pairs
from app.clients.stt import STTClient
from app.clients.tts import TTSClient
from app.core.config import Settings, get_settings
from app.core.errors import CONFLICT_MESSAGE, INTERNAL_MESSAGE, MESSAGE_TOO_LONG_MESSAGE, AppError, from_database_error
from app.db import UserDatabase
from app.schemas.chat import ChatTurn
from app.services.chat_result import LlmStageResult, TtsStageResult, validate_saved_reply
from app.services.persona_readiness import BaselineCandidate, PersonaContext, resolve_persona_context, source_changed
from app.services.persona_request import mask_baseline_request
from app.services.persona_turn import PersonaAttempt, PersonaTurnInput, reconcile_llm_save, run_persona_turn
from app.services.turn_binding import InvalidStageRow, StageClaim, TtsTarget, TurnKey, saved_transcript
from app.services.turn_writes import record_failure

logger = logging.getLogger(__name__)

# STT·LLM 단계를 멈춘 것으로 보는 최소 시간. 설정값이 없는 mock 모드에서는 이 값을 쓴다.
FALLBACK_STALE_SECONDS = 30.0
# 외부 호출 대기시간 위에 더하는 여유(임시 값). 실행권을 잡은 뒤 호출 앞뒤의 DB 처리까지 단계 시간에 들어간다.
STALE_MARGIN_SECONDS = 30.0

# TTS 자동 재시도: 팀 회의 결정(앱은 응답을 최대 3분 기다리고, 그 안에 첫 시도 + 재시도 2번). 여유 시간은 임시 값이다.
APP_WAIT_SECONDS = 180.0
RESPONSE_MARGIN_SECONDS = 10.0
TTS_MAX_RETRIES = 2
FIRST_TRY_MIN_SECONDS = 10.0  # 앞 단계가 오래 걸려 남은 시간이 없어도 첫 시도가 기다리는 최소 시간
TTS_STALE_SECONDS = APP_WAIT_SECONDS  # 진행 중인 TTS는 앱이 기다리는 시간 안에는 멈춘 것으로 보지 않는다

STT_FAILED_MESSAGE = "음성을 글자로 바꾸지 못했어요. 다시 시도해 주세요."
EMPTY_TRANSCRIPT_MESSAGE = "음성을 인식하지 못했어요. 다시 말씀해 주세요."
TTS_FAILED_MESSAGE = "음성 합성에 실패했어요. 답변 글은 그대로 볼 수 있으니, 잠시 후 다시 시도해 주세요."


def stage_stale_seconds(settings: Settings) -> float:
    """STT·LLM 단계를 멈춘 것으로 보는 시간. 호출 대기시간(타임아웃)보다 항상 길어야 한다.

    DB 함수가 두 단계에 같은 기준을 쓰므로 더 오래 기다리는 쪽에 맞춘다.
    """
    waits = [FALLBACK_STALE_SECONDS]
    if settings.llm_timeout_seconds is not None:
        waits.append(settings.llm_timeout_seconds + STALE_MARGIN_SECONDS)
    if settings.stt_provider == "elevenlabs":
        waits.append(settings.elevenlabs_timeout_seconds + STALE_MARGIN_SECONDS)
    return max(waits)


def elapsed_ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


@contextmanager
def turn_errors(turn_id: UUID):
    """알려진 오류를 앱에 전달하고 예상 밖 예외의 원문은 차단한다."""
    try:
        yield
    except db.DatabaseError as exc:
        error = from_database_error(exc, turn_id=turn_id)
        if error.http_status >= 500:
            code = exc.code if exc.code and re.fullmatch(r"[0-9A-Z]{5}", exc.code) else None
            logger.error("대화 DB 처리 실패 type=%s sqlstate=%s", type(exc).__name__, code)
        raise error from None
    except AppError as exc:
        exc.turn_id = turn_id
        raise
    except Exception as exc:
        logger.error("대화 요청 처리 실패 type=%s", type(exc).__name__)
        raise AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, turn_id=turn_id) from None


# --- 실행 중인 단계 판정 ---


def is_running(turn: dict) -> bool:
    """어느 단계든 지금 실행 중인지. 질문이 pending이어도 STT를 시작한 적이 없으면 실행 중이 아니다."""
    stt_running = turn["question_status"] == "pending" and (turn.get("stt_attempt") or 0) > 0
    return stt_running or turn["answer_status"] == "pending" or turn.get("tts_status") == "pending"


async def refresh_if_stale(user_db: UserDatabase, turn: db.Row, expected: TurnKey | None = None) -> db.Row:
    """실행 중인 단계가 제한 시간을 넘겼으면 실패로 닫고 턴을 다시 읽는다. 제한 안이면 그대로 둔다.

    STT·LLM은 stage_stale_seconds, TTS는 앱 대기 시간(TTS_STALE_SECONDS)을 기준으로 한다.
    TTS는 자동 재시도로 더 오래 걸릴 수 있기 때문이다. 이 호출은 어느 단계의 요청에서든 사용자의 모든 턴을
    대상으로 하므로 TTS 기준을 항상 함께 넘겨, 진행 중인 TTS가 다른 요청에 의해 닫히지 않게 한다.
    """
    key = expected or TurnKey(turn["id"], turn["session_id"])
    key.require(turn, "llm")
    if is_running(turn):
        key = TurnKey(key.id, turn["session_id"], key.turn_no)
        seconds = stage_stale_seconds(get_settings())
        now = datetime.now(timezone.utc)
        await user_db.expire_chat_stages(
            started_before=now - timedelta(seconds=seconds),
            tts_started_before=now - timedelta(seconds=TTS_STALE_SECONDS),
        )
        turn = await user_db.get_turn(key.id)
        key.require(turn, "llm")
    return turn


def conflict() -> AppError:
    return AppError(409, "CONFLICT", CONFLICT_MESSAGE, retryable=False)


# --- STT 단계 ---


async def run_stt_stage(
    user_db: UserDatabase, stt: STTClient, turn: db.Row, audio: bytes, filename: str, content_type: str | None,
    *, expected: TurnKey,
) -> tuple[str, int]:
    """STT를 한 번 호출해 전사문을 저장한다. (전사문, 걸린 ms)를 돌려준다."""
    turn_id = turn["id"]
    expected.require(turn, "stt")
    turn_no = expected.require_turn_no("stt")
    claimed = await user_db.start_chat_stage(turn_id, "stt", expected_turn_no=turn_no, min_attempt=turn["stt_attempt"])
    claim = StageClaim.from_pending(claimed, turn, "stt")
    attempt = claim.number
    started = time.perf_counter()
    try:
        text = await stt.transcribe(audio, filename, content_type)
    except TimeoutError:
        await record_failure(user_db, turn_id, "stt", attempt, "stt_timeout", elapsed_ms(started), expected_turn_no=turn_no)
        raise AppError(502, "STT_FAILED", STT_FAILED_MESSAGE, retryable=True, stage="stt") from None
    except Exception:
        await record_failure(user_db, turn_id, "stt", attempt, "stt_failed", elapsed_ms(started), expected_turn_no=turn_no)
        raise AppError(502, "STT_FAILED", STT_FAILED_MESSAGE, retryable=True, stage="stt") from None
    ms = elapsed_ms(started)
    if not text or not text.strip():
        # 무음 녹음 등: AI를 부르기 전에 막는다.
        await record_failure(user_db, turn_id, "stt", attempt, "stt_empty", ms, expected_turn_no=turn_no)
        raise AppError(422, "EMPTY_TRANSCRIPT", EMPTY_TRANSCRIPT_MESSAGE, retryable=True, stage="stt")
    saved = await user_db.finish_chat_stage(
        turn_id, "stt", attempt=attempt, ok=True, text=text, elapsed_ms=ms, expected_turn_no=turn_no,
    )
    claim.require(saved, "done")
    return saved_transcript(saved), ms


# --- LLM 단계 ---


async def run_llm_stage(
    user_db: UserDatabase, llm: LLMClient, turn: db.Row, question: str, *, expected: TurnKey, with_audio: bool = False,
) -> LlmStageResult:
    """AI를 한 번 호출해 답변을 저장한다. 이력은 이 대화방의 최근 완결 20쌍이다.

    실행권을 잡기 전에 끝낼 수 있는 일(질문 길이 검사, 이력 조회)은 모두 먼저 한다. 여기서 실패하면 잡아 둔
    실행권이 없어, 앱이 같은 turn_id로 바로 다시 보낼 수 있고 AI는 한 번도 불리지 않는다.
    """
    expected.require(turn, "llm")
    turn_no = expected.require_turn_no("llm")
    if len(question) > MAX_TEXT_CHARS:
        # 음성 전사문처럼 앱이 길이를 막지 못한 질문. 자르지 않고 거절한다. 같은 음성으로는 다시 보내도 같은 결과다.
        raise AppError(422, "MESSAGE_TOO_LONG", MESSAGE_TOO_LONG_MESSAGE, retryable=False, stage="llm")
    if "persona_bound_attempt" not in turn:
        raise AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm")
    context = await resolve_persona_context(user_db, turn["session_id"], question)
    if isinstance(context, BaselineCandidate) and turn["persona_bound_attempt"] is not None:
        raise source_changed()
    persona_client = llm if isinstance(llm, PersonaLLM) else None
    if isinstance(context, PersonaContext) and persona_client is None:
        raise AppError(503, "AI_UNAVAILABLE", "개인화 AI를 사용할 수 없어요.", retryable=False, stage="llm")
    pairs = await user_db.get_recent_history(
        turn["session_id"], limit=MAX_HISTORY_PAIRS, before_turn_id=turn["id"], expected_turn_no=turn_no,
    )
    history = [
        entry for pair in pairs
        for entry in (ChatTurn(role="user", content=pair["user"]), ChatTurn(role="assistant", content=pair["assistant"]))
    ]

    request_id = uuid4()  # 이 시도의 AI 요청 ID. DB에 먼저 기록하고 같은 값으로 AI를 부른다.
    claimed = await user_db.start_chat_stage(
        turn["id"], "llm", model_name=llm.name, with_audio=with_audio, request_id=request_id,
        expected_turn_no=turn_no, min_attempt=turn["llm_attempt"],
    )
    claim = StageClaim.from_pending(claimed, turn, "llm")
    attempt = claim.number
    db_attempt = PersonaAttempt(claim.turn, request_id, attempt)
    if (
        claimed.get("llm_request_id") != str(request_id) or claimed.get("question_status") != "done"
        or "persona_bound_attempt" not in claimed
    ):
        raise InvalidStageRow("llm")

    if isinstance(context, PersonaContext) and persona_client is not None:
        saved = await run_persona_turn(
            user_db, persona_client, db_attempt,
            inputs=PersonaTurnInput(context, question, tuple(to_history_pairs(history))),
        )
        return LlmStageResult.from_saved(saved, db_attempt, llm.name)

    started = time.perf_counter()
    try:
        if claimed["persona_bound_attempt"] is not None:
            raise source_changed()
        masked_question, masked_history = mask_baseline_request(question, history)
        # 같은 스냅샷에 새 프로필을 게시해도 원본 스탬프는 바뀌지 않는다.
        if await user_db.get_current_style_profile(context.persona_id) is not None:
            raise source_changed()
        result = await llm.generate(masked_question, masked_history, None, request_id=str(request_id))
    except Exception as exc:
        diagnostic = (exc.db_error_code or "llm_failed") if isinstance(exc, AppError) else "llm_failed"
        await record_failure(user_db, turn["id"], "llm", attempt, diagnostic, elapsed_ms(started),
                             request_id=request_id)
        if isinstance(exc, (AppError, db.DatabaseError)):
            raise
        raise AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm") from None
    ms = elapsed_ms(started)

    try:
        saved = await user_db.finish_chat_stage(
            turn["id"], "llm", attempt=attempt, ok=True, text=result.text, elapsed_ms=ms,
            finish_reason=result.finish_reason, request_id=request_id,
        )
    except Exception as exc:
        recovered = await reconcile_llm_save(user_db, db_attempt, exc)
        if recovered is None:
            diagnostic = (exc.db_error_code or "llm_failed") if isinstance(exc, AppError) else "llm_failed"
            await record_failure(user_db, turn["id"], "llm", attempt, diagnostic, ms, request_id=request_id)
            if isinstance(exc, (AppError, db.DatabaseError)) and not (
                isinstance(exc, db.DatabaseError) and exc.outcome_unknown
            ):
                raise
            raise AppError(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage="llm") from None
        saved = recovered
    return LlmStageResult.from_saved(saved, db_attempt, llm.name)


# --- TTS 단계 ---


async def synthesize(
    tts: TTSClient, text: str, *, request_started: float | None = None, target: TtsTarget | None = None,
) -> TtsStageResult:
    """TTS를 호출해 base64 음성으로 바꾼다. 실패하면 ok=False로 돌려준다. DB 상태는 건드리지 않는다.

    첫 시도는 항상 한다. 실패하면 최대 TTS_MAX_RETRIES번 다시 부르며, 앱이 기다리는 시간(요청 시작 기준 APP_WAIT_SECONDS)
    안에서만 다시 시도하고 남은 시간이 직전 시도에 걸린 시간보다 짧으면 다시 부르지 않는다. 재시도는 남은 시간을 넘기지
    않고, 이미 시간이 지났어도 첫 시도는 FIRST_TRY_MIN_SECONDS까지 기다린다.
    """
    started = time.perf_counter()
    deadline = (started if request_started is None else request_started) + APP_WAIT_SECONDS - RESPONSE_MARGIN_SECONDS
    last_took = 0.0
    for retry in range(TTS_MAX_RETRIES + 1):
        remaining = deadline - time.perf_counter()
        if retry and (remaining <= 0 or remaining < last_took):
            break
        if retry and target is not None:
            await target.confirm()
            remaining = deadline - time.perf_counter()
            if remaining <= 0 or remaining < last_took:
                break
        tried = time.perf_counter()
        try:
            async with asyncio.timeout(max(remaining, FIRST_TRY_MIN_SECONDS) if not retry else remaining):
                audio, fmt = await tts.synthesize(text)
        except Exception:  # 시간 초과 포함. 예외 원문은 남기지 않는다.
            last_took = time.perf_counter() - tried
            logger.warning("TTS 시도 실패 retry=%d", retry)
            continue
        return TtsStageResult(True, base64.b64encode(audio).decode("ascii"), fmt, elapsed_ms(started))
    return TtsStageResult(False, None, None, elapsed_ms(started))


async def run_tts_stage(
    user_db: UserDatabase, tts: TTSClient, turn: db.Row, *, request_started: float | None = None
) -> TtsStageResult:
    """실행권을 얻은 뒤 TTS를 부른다(실패 시 시간 안에서 자동 재시도). 실패해도 예외 대신 ok=False로 돌려준다(답변 텍스트는 그대로 남는다)."""
    turn_id = turn["id"]
    turn_no = TurnKey.from_row(turn, "tts").tts_turn_no
    claimed = await user_db.start_chat_stage(
        turn_id, "tts", expected_turn_no=turn_no, min_attempt=turn["tts_attempt"],
    )
    claim = StageClaim.from_pending(claimed, turn, "tts")
    if claimed.get("answer_status") != "done":
        raise InvalidStageRow("tts")
    answer = validate_saved_reply(claimed, "unknown", 0).answer
    result = await synthesize(tts, answer, request_started=request_started, target=TtsTarget(user_db, claim.turn))
    claim.require(await user_db.get_turn(turn_id), "pending")
    if result.ok:
        saved = await user_db.finish_chat_stage(
            turn_id, "tts", attempt=claim.number, ok=True, elapsed_ms=result.tts_ms, expected_turn_no=turn_no,
        )
        claim.require(saved, "ready")
    else:
        saved = await record_failure(
            user_db, turn_id, "tts", claim.number, "tts_failed", result.tts_ms, expected_turn_no=turn_no,
        )
        if saved is None:
            return result
        claim.require(saved, "failed")
    return TtsStageResult(result.ok, result.audio_base64, result.audio_format, result.tts_ms, claim)


def tts_failed_error() -> AppError:
    return AppError(502, "TTS_FAILED", TTS_FAILED_MESSAGE, retryable=True, stage="tts")
