"""검증된 원본의 최초 전사 처리. E4 큐가 생기기 전에는 완료 요청에서 실행한다."""

from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Final, Literal, assert_never
from uuid import UUID

from anyio import to_thread
from pydantic import AwareDatetime, BaseModel, ConfigDict

from app import db
from app.clients.elevenlabs import SpeechProviderError
from app.clients.storage import StorageClient, StorageUnavailable
from app.clients.stt import MockSTTClient, STTClient
from app.core.config import get_settings
from app.db.record_text_types import FailedProcessing, ProcessedText
from app.services.kakao import BlankText, NoChatMessages, SpeakerNameTooLong, TooManySpeakers, analyze_stored_text
from app.schemas.text_version import validate_text_row
from app.services.records import max_upload_bytes
from app.services.transcript_source import UtteranceBudgetExceeded, transcript_source

type STTFactory = Callable[[], STTClient]
_IN_FLIGHT: Final[set[UUID]] = set()
_CLAIM_LOCK: Final = Lock()


@dataclass(frozen=True, slots=True)
class ProcessingDependencies:
    """요청에서 원본을 읽고 전사하는 데 필요한 주입 의존성."""

    storage: StorageClient
    stt: STTFactory


class UploadedOriginal(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    id: UUID
    kind: Literal["text", "audio"]
    object_path: str
    mime_type: str
    size_bytes: int
    target_speaker: str | None
    provider_speaker: str | None
    updated_at: AwareDatetime


def _no_record_stt() -> STTClient:
    raise RuntimeError("운영 환경에는 기록 전사 공급자가 연결돼 있지 않습니다.")


def get_record_stt() -> STTFactory:
    """기록 전사는 채팅 공급자 설정과 무관하게 모의 전사만 있다.

    모의 전사문이 실제 기록처럼 저장되지 않도록 운영(APP_ENV=prod)에서는 막는다(#174).
    운영의 음성 기록은 예약 단계(`records.reserve`)에서 먼저 거절한다. 여기는 이미 예약된 기록이 `failed`(`record_stt_failed`)가 되게 한다.
    """
    return _no_record_stt if get_settings().app_env == "prod" else MockSTTClient


def _text_source(data: bytes, target: str | None, provider: str | None) -> ProcessedText | FailedProcessing:
    try:
        content = data.decode("utf-8-sig")
        analysis = analyze_stored_text(content)
    except (UnicodeDecodeError, BlankText, NoChatMessages, SpeakerNameTooLong, TooManySpeakers):
        return {"error_code": "record_invalid_text"}
    if "\x00" in content:
        return {"error_code": "record_invalid_text"}
    if not analysis.kakao:
        if target is not None or provider is not None:
            return {"error_code": "speaker_required"}
        return transcript_source(content, "plain")
    candidates = analysis.speakers
    if target not in candidates or ((len(candidates) > 1) != (provider is not None)) or (
        provider is not None and (provider not in candidates or provider == target)
    ):
        return {"error_code": "speaker_required"}
    try:
        source = transcript_source(content, "kakao", candidates, skip_leading_bom=True)
    except UtteranceBudgetExceeded:
        return {"error_code": "record_invalid_text"}
    if not any(unit.get("speaker") == target for unit in source["units"]):
        return {"error_code": "record_invalid_text"}
    return source


async def _process_original(
    original: UploadedOriginal, storage: StorageClient, stt: STTFactory,
) -> ProcessedText | FailedProcessing:
    if not 1 <= original.size_bytes <= max_upload_bytes():
        return {"error_code": "record_source_unavailable"}
    try:
        data = await storage.read_object(original.object_path, max_bytes=original.size_bytes)
    except StorageUnavailable:
        return {"error_code": "record_source_unavailable"}
    if len(data) != original.size_bytes:
        return {"error_code": "record_source_unavailable"}

    match original.kind:
        case "text":
            return await to_thread.run_sync(_text_source, data, original.target_speaker, original.provider_speaker)
        case "audio":
            try:
                client = stt()
            except RuntimeError:  # 설정 누락 또는 미지원 공급자
                return {"error_code": "record_stt_failed"}
            try:
                content = await client.transcribe(data, "recording", original.mime_type)
            except (SpeechProviderError, TimeoutError):
                return {"error_code": "record_stt_failed"}
            if not content.strip() or "\x00" in content:
                return {"error_code": "record_stt_failed"}
            return transcript_source(content, "audio")
        case unreachable:
            assert_never(unreachable)


async def process_uploaded(
    user_db: db.UserDatabase, record: db.Row, dependencies: ProcessingDependencies,
) -> db.Row:
    """동일 프로세스에서는 중복 작업을 건너뛰고, 최종 쓰기는 DB가 한 번만 적용한다."""
    if record["status"] != "uploaded":
        return record
    original = validate_text_row(UploadedOriginal, record)
    # TODO(E4): 원본 전환과 DB 큐 등록을 한 트랜잭션으로 묶고 임대·세대 검사가 있는 작업자로 옮긴다.
    with _CLAIM_LOCK:
        if original.id in _IN_FLIGHT:
            return record
        _IN_FLIGHT.add(original.id)
    try:
        current = await user_db.get_record(original.id)
        if current["status"] != "uploaded" or current["updated_at"] != record["updated_at"]:
            return current
        result = await _process_original(original, dependencies.storage, dependencies.stt)
        try:
            return await user_db.finish_record_processing(
                original.id, expected_updated_at=original.updated_at, result=result)
        except db.ValidationError as exc:
            if exc.code != "22023" or exc.outcome_unknown:
                raise
            # A rejected transaction wrote nothing. The same compare-and-set guards the terminal write.
            return await user_db.finish_record_processing(
                original.id, expected_updated_at=original.updated_at, result={"error_code": "record_invalid_text"})
    finally:
        with _CLAIM_LOCK:
            _IN_FLIGHT.remove(original.id)
