"""원본 처리와 확정 RPC의 JSON 인자."""

from typing import Final, Literal, NotRequired, TypedDict

REVIEW_TEXT_COLUMNS: Final = "id,user_id,record_id,revision,content,status,created_at,updated_at,confirmed_at"
TEXT_VERSION_STATE_COLUMNS: Final = "id,user_id,persona_id,record_id,status,updated_at"

type SourceFormat = Literal["plain", "kakao", "audio"]
type ProcessingFailure = Literal["record_source_unavailable", "record_invalid_text", "record_stt_failed", "speaker_required"]


class SourceUnit(TypedDict):
    start: int
    end: int
    speaker: NotRequired[str]
    date: NotRequired[str]


class ProcessedText(TypedDict):
    source_format: SourceFormat
    content: str
    units: list[SourceUnit]
    speaker_candidates: NotRequired[list[str]]  # 카카오 확정용: 빈 발화 화자 포함


class FailedProcessing(TypedDict):
    error_code: ProcessingFailure
