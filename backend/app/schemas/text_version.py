"""앱 전사 검토 화면의 요청·응답."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError, field_validator
from pydantic_core import PydanticCustomError

from app import db


def validate_text_row[T: BaseModel](model: type[T], row: db.Row) -> T:
    try:
        return model.model_validate(row)
    except ValidationError:
        # 처리된 DB 오류로 바꿔 서버의 미처리 traceback에도 원본 검증 예외를 내보내지 않는다.
        raise db.DatabaseError(code="invalid_response") from None


class TextDraftEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    content: str
    expected_updated_at: AwareDatetime

    @field_validator("content")
    @classmethod
    def nonblank_content(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise PydanticCustomError("invalid_text_content", "Content must contain text without NUL")
        return value


class TextVersionState(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    id: UUID
    record_id: UUID
    status: Literal["draft", "confirmed", "superseded"]
    updated_at: AwareDatetime


class TextVersionOut(TextVersionState):
    revision: int
    content: str
    confirmed_at: AwareDatetime | None


class TextVersionList(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    items: tuple[TextVersionOut, ...]
