"""삭제 요청·삭제 작업 조회·다시 시작 (contracts/app-backend/api-spec.md, 고도화 2 · #11, #123).

요청은 작업을 만들 뿐 삭제가 끝난 것이 아니다. 실제 처리는 삭제 worker가 한다(`app/services/deletion_runner.py`).
삭제 작업 조회·다시 시작·`DELETE`는 계정 삭제 중에도 허용되므로 `get_writable_user_db`를 쓰지 않는다.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app import db
from app.core.auth import get_user_db
from app.schemas.deletion import DeletionJobList, DeletionJobOut
from app.services import deletion as service

router = APIRouter(tags=["deletion"])


def _public(row: dict) -> dict:
    return db.to_public_row("deletion_job", row)


@router.delete("/records/{record_id}", response_model=DeletionJobOut, status_code=202, summary="기록 삭제 요청")
async def delete_record(record_id: UUID, user_db: db.UserDatabase = Depends(get_user_db)):
    return _public(await service.request(user_db, "record", record_id))


@router.delete("/personas/{persona_id}", response_model=DeletionJobOut, status_code=202, summary="대화 상대 삭제 요청")
async def delete_persona(persona_id: UUID, user_db: db.UserDatabase = Depends(get_user_db)):
    return _public(await service.request(user_db, "persona", persona_id))


@router.delete("/account", response_model=DeletionJobOut, status_code=202, summary="계정 전체 삭제 요청")
async def delete_account(user_db: db.UserDatabase = Depends(get_user_db)):
    return _public(await service.request(user_db, "account", None))


@router.get("/deletion-jobs", response_model=DeletionJobList, summary="삭제 작업 목록")
async def list_deletion_jobs(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_db: db.UserDatabase = Depends(get_user_db),
):
    rows = await user_db.list_deletion_jobs(limit=limit, offset=offset)
    return {"items": [_public(row) for row in rows], "limit": limit, "offset": offset}


@router.get("/deletion-jobs/{job_id}", response_model=DeletionJobOut, summary="삭제 작업 상세")
async def get_deletion_job(job_id: UUID, user_db: db.UserDatabase = Depends(get_user_db)):
    return _public(await user_db.get_deletion_job(job_id))


@router.post("/deletion-jobs/{job_id}/retry", response_model=DeletionJobOut, status_code=202,
             summary="실패한 삭제 작업 다시 시작")
async def retry_deletion_job(job_id: UUID, response: Response, user_db: db.UserDatabase = Depends(get_user_db)):
    job, restarted = await service.retry(user_db, job_id)
    if not restarted:
        response.status_code = 200  # 이미 처리 중·완료·흡수된 작업: 아무것도 바꾸지 않고 현재 작업을 돌려준다.
    return _public(job)
