"""대화 상대 요청·응답 형식 (contracts/app-backend/api-spec.md '대화 상대 객체').

user_id 등 앱에 보내지 않는 내부 필드는 응답 모델에 두지 않는다.
"""

from datetime import datetime
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints,
    TypeAdapter, field_validator, model_validator,
)
from pydantic.json_schema import WithJsonSchema
from pydantic_core import PydanticCustomError

# RPC trim_input: U+0009–000D, U+001C–0020, U+0085, U+00A0,
# U+1680, U+2000–200A, U+2028–2029, U+202F, U+205F, U+3000.
_ADDRESS_WHITESPACE: Final = (
    "\u0009\u000a\u000b\u000c\u000d\u001c\u001d\u001e\u001f\u0020\u0085\u00a0"
    "\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)
AddressText = Annotated[str, AfterValidator(lambda value: value.strip(_ADDRESS_WHITESPACE))]
BoundedAddress = Annotated[
    str, StringConstraints(max_length=50, pattern=r"^[^\x00]*$"),
    BeforeValidator(TypeAdapter(AddressText).validate_python),
]
DisplayName = Annotated[BoundedAddress, Field(min_length=1)]


class PersonaCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, examples=["엄마"])
    persona_id: UUID | None = Field(default=None, description="앱이 미리 만든 id (쓰기 결과가 불확실할 때 재조회용)")

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("blank")
        return value


class PersonaPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, json_schema_extra={"minProperties": 1})

    # 생략을 표현하는 None과 JSON에서 허용하는 입력 형식을 분리한다.
    display_name: Annotated[DisplayName | None, WithJsonSchema(TypeAdapter(DisplayName).json_schema())] = Field(
        default_factory=lambda: None,
    )
    provider_address: BoundedAddress | None = None

    @field_validator("display_name")
    @classmethod
    def require_display_name(cls, value: str | None) -> str:
        """필드 생략은 허용하되 명시적인 null은 거부한다."""
        if value is None:
            raise PydanticCustomError("display_name_null", "표시 이름은 해제할 수 없습니다.")
        return value

    @field_validator("provider_address")
    @classmethod
    def normalize_provider_address(cls, value: str | None) -> str | None:
        """공백을 제거했을 때 비어 있으면 해제 값으로 바꾼다."""
        return value or None

    @model_validator(mode="after")
    def require_fields(self) -> Self:
        """빈 객체와 명시적으로 호칭을 해제하는 객체를 구분한다."""
        if not self.model_fields_set:
            raise PydanticCustomError("persona_patch_empty", "수정할 필드를 하나 이상 보내야 합니다.")
        return self


class PersonaOut(BaseModel):
    id: UUID
    name: str
    display_name: str | None = None
    provider_address: str | None = None
    status: Literal["active", "deleting"]
    data_revision: int
    created_at: datetime
    updated_at: datetime


class PersonaList(BaseModel):
    items: list[PersonaOut]
    limit: int
    offset: int
