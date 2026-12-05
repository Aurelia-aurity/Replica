"""질문을 외부에 전송하지 않는 로컬 임베딩 어댑터 경계."""

import math
from dataclasses import dataclass
from typing import Protocol


class QueryEncoderUnavailable(Exception):
    """로컬 모델이나 인코딩 결과를 사용할 수 없다."""


@dataclass(frozen=True, slots=True)
class QueryEmbedding:
    model_id: str
    revision: str
    vector: tuple[float, ...]

    def __post_init__(self) -> None:
        if (
            not self.model_id.strip() or not self.revision.strip()
            or not all(math.isfinite(value) for value in self.vector)
            or not any(self.vector)
        ):
            raise QueryEncoderUnavailable


class QueryEncoder(Protocol):
    async def encode(self, question: str) -> QueryEmbedding:
        """로컬에서만 계산한다. 어댑터 장애는 QueryEncoderUnavailable로 변환한다."""
        ...


def get_query_encoder() -> QueryEncoder | None:
    """배포 조립 지점. 실제 로컬 모델이 연동되기 전에는 준비된 요청도 전송하지 않는다."""
    return None
