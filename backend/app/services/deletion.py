"""삭제 요청과 다시 시작의 응답 규칙 (contracts/app-backend/api-spec.md '삭제 작업의 상태와 처리 규칙').

DB 함수가 같은 대상의 열린 작업을 먼저 돌려주고(멱등), 소유자·상태 검증과 상위 작업 흡수를 맡는다.
이 모듈은 그 결과를 앱 응답으로 옮길 뿐 삭제 단계를 직접 실행하지 않는다.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

from app import db
from app.core.errors import AppError

Target = Literal["record", "persona", "account"]


def _account_deleting(*, writes_blocked: bool = False) -> AppError:
    message = ("계정 삭제가 진행 중이에요. 삭제가 끝날 때까지 새로 만들거나 바꿀 수 없어요." if writes_blocked
               else "계정 삭제가 진행 중이에요. 삭제 진행 상태만 확인할 수 있어요.")
    return AppError(409, "ACCOUNT_DELETING", message, retryable=False)


@asynccontextmanager
async def account_write(user_db: db.UserDatabase) -> AsyncIterator[None]:
    """입력 검증 뒤 열린 계정 삭제를 확인하고, 쓰기와 삭제가 겹치면 DB 결과를 확인한다."""
    if await user_db.has_open_account_deletion():
        raise _account_deleting(writes_blocked=True)
    try:
        yield
    except db.NotFoundError:
        # DB가 행을 숨기거나 삽입을 거부한 사이 계정 삭제가 시작됐을 수 있다.
        if await user_db.has_open_account_deletion():
            raise _account_deleting(writes_blocked=True) from None
        raise


async def request(user_db: db.UserDatabase, target: Target, target_id: UUID | None) -> dict:
    """삭제 작업을 만들거나, 같은 대상의 열린 작업을 그대로 돌려준다."""
    try:
        if target == "record":
            return await user_db.request_record_deletion(target_id)
        if target == "persona":
            return await user_db.request_persona_deletion(target_id)
        return await user_db.request_account_deletion()
    except db.NotFoundError:
        # DB는 '없음·남의 것·이미 끝남'과 '계정 삭제가 먼저 진행 중이라 다른 대상은 거절'을 같은 P0002로 알린다.
        # 계약은 뒤의 경우를 409 ACCOUNT_DELETING으로 정하므로 계정 삭제 작업이 열려 있는지 따로 확인해 구분한다.
        if target != "account" and await user_db.has_open_account_deletion():
            raise _account_deleting() from None
        raise


async def retry(user_db: db.UserDatabase, job_id: UUID) -> tuple[dict, bool]:
    """(작업, 실제로 다시 시작했는지). `failed`인 작업만 `pending`으로 돌아가며 그때만 202, 나머지는 200 무변경이다."""
    before = await user_db.get_deletion_job(job_id)
    after = await user_db.retry_deletion_job(job_id)
    restarted = before.get("status") == "failed" and after.get("status") == "pending"
    return after, restarted
