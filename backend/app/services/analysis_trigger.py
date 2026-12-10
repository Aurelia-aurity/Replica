"""기록이 확정되면 말투 분석 작업을 접수한다(#177).

접수만 하고 AI는 부르지 않는다. 처리는 분석 작업자(app.workers.run_personalization)가 한다.
operation_id 없이 접수하므로 같은 자료(source_stamp)에 작업이 이미 있으면 DB가 새로 만들지 않는다.
실패·결과 불명 작업의 재시도는 비용이 다시 들어 앱의 수동 요청(POST .../style-profile/analysis)에 맡긴다.
"""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app import db
from app.core.config import Settings
from app.db.profile_queue import ProfileQueue

logger = logging.getLogger(__name__)

_NO_CONFIRMED_INPUT = "22023"


async def request_analysis_after_confirm(user_db: db.UserDatabase, persona_id: str, settings: Settings) -> None:
    """접수에 실패해도 이미 끝난 기록 처리·확정 응답은 바꾸지 않는다. 오류 원문은 로그에 남기지 않는다."""
    timeout = settings.profile_job_timeout_seconds
    if timeout is None:
        return
    try:
        deadline = datetime.now(UTC) + timedelta(seconds=timeout)
        await ProfileQueue(user_db, UUID(str(persona_id))).request(None, deadline)
    except db.ValidationError as exc:
        # 확정된 대화 상대 발화가 아직 없는 경우(전사 초안만 있는 음성 기록 등).
        if exc.code != _NO_CONFIRMED_INPUT:
            logger.warning("분석 작업 접수 실패 type=%s", type(exc).__name__)
    except Exception as exc:
        logger.warning("분석 작업 접수 실패 type=%s", type(exc).__name__)
