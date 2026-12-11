"""기록 업로드 예약·완료 알림·목록·상세 (contracts/app-backend/api-spec.md '기록' 장, 고도화 1 · #9)."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app import db
from app.clients.storage import StorageClient
from app.core.auth import get_user_db
from app.core.config import Settings, get_settings
from app.core.storage import get_storage
from app.schemas.record import RecordCreate, RecordList, RecordOut, RecordReserved, UploadedBody
from app.services import records as service
from app.services.analysis_trigger import request_analysis_after_confirm
from app.services.deletion import account_write
from app.services.record_processing import ProcessingDependencies, STTFactory, get_record_stt, process_uploaded

router = APIRouter(prefix="/records", tags=["records"])


async def _public(row: dict, user_db: db.UserDatabase) -> RecordOut:
    public = db.to_public_row("record", row)
    if row["status"] == "ready":
        public["reflection_status"] = await user_db.get_record_reflection(row["id"])
    # FastAPI's response error for a raw dict includes the row despite the model's hide-input setting.
    return RecordOut.model_validate(public)


def _visible(row: dict) -> dict:
    if row.get("status") == "deleting":  # 삭제 중인 기록은 목록·상세에서 숨긴다.
        raise db.NotFoundError()
    return row


@router.post("", response_model=RecordReserved, status_code=201, summary="기록 업로드 예약")
async def reserve_record(
    req: RecordCreate,
    response: Response,
    user_db: db.UserDatabase = Depends(get_user_db),
    storage: StorageClient = Depends(get_storage),
):
    async with account_write(user_db):
        row, upload, created = await service.reserve(user_db, storage, req)
    if not created:
        response.status_code = 200  # 같은 record_id·같은 본문의 재예약: 기록은 그대로 두고 새 업로드 정보만 준다.
    return {
        **(await _public(row, user_db)).model_dump(),
        # 원본이 이미 올라가 있는 재예약은 upload가 null이다(새 서명 주소를 발급할 수 없음). 앱은 /uploaded를 부른다.
        "upload": None if upload is None else {
            "url": upload.url, "method": "PUT", "headers": dict(upload.headers), "expires_at": upload.expires_at},
    }


@router.post("/{record_id}/uploaded", response_model=RecordOut, summary="업로드 완료 알림")
async def record_uploaded(
    record_id: UUID,
    body: UploadedBody | None = None,
    user_db: db.UserDatabase = Depends(get_user_db),
    storage: StorageClient = Depends(get_storage),
    stt: STTFactory = Depends(get_record_stt),
    settings: Settings = Depends(get_settings),
):
    async with account_write(user_db):
        row = await service.mark_uploaded(user_db, storage, record_id, body)
        row = await process_uploaded(user_db, row, ProcessingDependencies(storage, stt))
    # 실패로 끝나도 접수한다: 기록 상태가 바뀌면 DB가 기존 프로필을 stale로 만들기 때문이다.
    if row["status"] in ("ready", "failed"):
        await request_analysis_after_confirm(user_db, row["persona_id"], settings)
    return await _public(row, user_db)


@router.get("", response_model=RecordList, summary="기록 목록")
async def list_records(
    persona_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_db: db.UserDatabase = Depends(get_user_db),
):
    rows = await user_db.list_records(persona_id=persona_id, limit=limit, offset=offset)
    items: list[RecordOut] = []
    for row in rows:
        try:
            items.append(await _public(row, user_db))
        except db.NotFoundError:
            # Reflection lookup can race with deletion after the list query.
            continue
    return {"items": items, "limit": limit, "offset": offset}


@router.get("/{record_id}", response_model=RecordOut, summary="기록 상세")
async def get_record(record_id: UUID, user_db: db.UserDatabase = Depends(get_user_db)):
    return await _public(_visible(await user_db.get_record(record_id)), user_db)
