"""인증된 기록의 전사 버전 조회·편집·확정."""

from typing import Annotated, Final
from uuid import UUID

from anyio import to_thread
from fastapi import APIRouter, Depends, Header
from pydantic import AwareDatetime

from app import db
from app.core.auth import get_user_db
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.record_text_types import ProcessedText, SourceFormat
from app.schemas.text_version import TextDraftEdit, TextVersionList, TextVersionOut, TextVersionState, validate_text_row
from app.services.analysis_trigger import request_analysis_after_confirm
from app.services.deletion import account_write
from app.services.kakao import BlankText, NoChatMessages, SpeakerNameTooLong, TooManySpeakers, analyze_stored_text
from app.services.transcript_source import UtteranceBudgetExceeded, transcript_source

router = APIRouter(tags=["text versions"])
UserDB = Annotated[db.UserDatabase, Depends(get_user_db)]

_SPEAKER_ERRORS: Final = {
    "P1201": ("SPEAKER_REQUIRED", "화자를 선택해 주세요."),
    "P1202": ("SPEAKER_NOT_FOUND", "선택한 화자가 초안에 없어요."),
    "P1203": ("SPEAKER_NOT_ALLOWED", "이 초안에는 해당 화자를 선택할 수 없어요."),
}


def _review_source(content: str, source_format: SourceFormat) -> ProcessedText:
    candidates = None
    if source_format == "kakao":
        try:
            candidates = analyze_stored_text(content).speakers
        except (BlankText, NoChatMessages, SpeakerNameTooLong, TooManySpeakers):
            candidates = []
        if not candidates:
            raise AppError(422, "SPEAKER_NOT_FOUND", "선택한 화자가 초안에 없어요.", retryable=True, speakers=[])
    return transcript_source(content, source_format, candidates, skip_leading_bom=True)


@router.get("/records/{record_id}/text-versions", summary="전사 버전 목록")
async def list_text_versions(record_id: UUID, user_db: UserDB) -> TextVersionList:
    return TextVersionList(items=tuple(
        validate_text_row(TextVersionOut, row) for row in await user_db.list_text_versions(record_id)
    ))


@router.patch("/text-versions/{text_version_id}", summary="전사 초안 수정")
async def edit_text_draft(text_version_id: UUID, body: TextDraftEdit, user_db: UserDB) -> TextVersionOut:
    try:
        async with account_write(user_db):
            row = await user_db.edit_text_draft(
                text_version_id, content=body.content, expected_updated_at=body.expected_updated_at)
    except db.ConflictError as exc:
        error = db.to_http_error(exc, operation="edit_text_draft").body["error"]
        raise AppError(409, error["code"], error["message"], retryable=False) from None
    return validate_text_row(TextVersionOut, row)


@router.post("/text-versions/{text_version_id}/confirm", summary="전사 초안 확정")
async def confirm_text_version(
    text_version_id: UUID,
    user_db: UserDB,
    expected_updated_at: Annotated[AwareDatetime | None, Header(alias="X-Expected-Updated-At")] = None,
    settings: Settings = Depends(get_settings),
) -> TextVersionOut:
    async with account_write(user_db):  # 삭제 중에는 숨겨진 행의 404보다 409가 먼저다.
        state = validate_text_row(TextVersionState, await user_db.get_text_version(text_version_id, include_content=False))
    record = await user_db.get_record(state.record_id)
    if record["status"] == "deleting":
        raise db.NotFoundError()
    if expected_updated_at is None:
        raise AppError(409, "CONFLICT", "검토 시각이 필요해요. 초안을 다시 열어 주세요.", retryable=False)
    if state.status != "draft" or expected_updated_at != state.updated_at:
        raise db.ConflictError()
    version = validate_text_row(TextVersionOut, await user_db.get_text_version(text_version_id))
    if version.status != "draft" or version.updated_at != state.updated_at:
        raise db.ConflictError()
    source_format: SourceFormat = "plain"
    if record["kind"] == "audio":
        source_format = "audio"
    elif record.get("source_format") == "kakao" or record.get("target_speaker") is not None:
        source_format = "kakao"
    try:
        source = await to_thread.run_sync(_review_source, version.content, source_format)
    except UtteranceBudgetExceeded:
        raise AppError(422, "INVALID_INPUT", "초안의 발화가 너무 많아요.", retryable=False) from None
    try:
        async with account_write(user_db):
            row = await user_db.confirm_current_record_text(
                version.id, expected_updated_at=expected_updated_at, source=source)
    except db.ValidationError as exc:
        speaker_error = _SPEAKER_ERRORS.get(exc.code or "")
        if speaker_error is None:
            raise
        code, message = speaker_error
        speakers = source.get("speaker_candidates", [])
        raise AppError(422, code, message, retryable=True, speakers=speakers) from None
    confirmed = validate_text_row(TextVersionOut, row)
    await request_analysis_after_confirm(user_db, record["persona_id"], settings)
    return confirmed
