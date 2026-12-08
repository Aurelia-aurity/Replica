"""대화 단계의 실패·전체 시간 기록은 원래 처리 결과를 가리지 않는다."""

import logging
from uuid import UUID

from app import db
from app.services.turn_binding import Stage

logger = logging.getLogger(__name__)


async def record_failure(
    user_db: db.UserDatabase, turn_id: UUID | str, stage: Stage, attempt: int, error_code: str, ms: int,
    *, request_id: UUID | str | None = None, expected_turn_no: int | None = None,
) -> db.Row | None:
    options = {} if expected_turn_no is None else {"expected_turn_no": expected_turn_no}
    try:
        return await user_db.finish_chat_stage(
            turn_id, stage, attempt=attempt, ok=False, elapsed_ms=ms,
            error_code=error_code, request_id=request_id, **options,
        )
    except Exception as exc:  # 실패 기록 자체의 예외가 원래 앱 오류를 가리지 않게 한다.
        logger.warning("실패 기록 저장 실패 type=%s", type(exc).__name__)
        return None


async def record_total_ms(
    user_db: db.UserDatabase, turn_id: UUID | str, stage: Stage, attempt: int, total_ms: int,
    *, expected_turn_no: int | None = None,
) -> None:
    if attempt < 1:
        return
    options = {} if expected_turn_no is None else {"expected_turn_no": expected_turn_no}
    try:
        await user_db.record_turn_total_ms(turn_id, stage, attempt=attempt, total_ms=total_ms, **options)
    except db.DatabaseError as exc:
        logger.warning("전체 시간 기록 실패 stage=%s type=%s turn_id=%s", stage, type(exc).__name__, turn_id)
