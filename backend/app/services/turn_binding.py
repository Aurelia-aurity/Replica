"""대화 단계의 반환 행을 요청한 턴과 시도에 결속한다."""

from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from app.core.errors import INTERNAL_MESSAGE, AppError
from app.db import Row, UserDatabase

type Stage = Literal["stt", "llm", "tts"]
_STATUS_FIELD: Final = {"stt": "question_status", "llm": "answer_status", "tts": "tts_status"}


class InvalidStageRow(AppError):
    def __init__(self, stage: Stage) -> None:
        super().__init__(500, "INTERNAL_ERROR", INTERNAL_MESSAGE, retryable=False, stage=stage)


@dataclass(frozen=True, slots=True)
class TurnKey:
    id: UUID | str
    session_id: UUID | str | None = None
    turn_no: int | None = None

    @classmethod
    def from_row(cls, row: Row, stage: Stage) -> "TurnKey":
        number = row.get("turn_no")
        if type(number) is not int or not 0 < number < 2**63:
            raise InvalidStageRow(stage)
        return cls(row["id"], row["session_id"], number)

    def matches(self, row: Row) -> bool:
        return row.get("id") == str(self.id) and (
            self.session_id is None or row.get("session_id") == str(self.session_id)
        ) and (
            self.turn_no is None or (type(row.get("turn_no")) is int and row["turn_no"] == self.turn_no)
        )

    def require(self, row: Row, stage: Stage) -> None:
        if not self.matches(row):
            raise InvalidStageRow(stage)

    @property
    def tts_turn_no(self) -> int:
        return self.require_turn_no("tts")

    def require_turn_no(self, stage: Stage) -> int:
        if self.turn_no is None:
            raise InvalidStageRow(stage)
        return self.turn_no


@dataclass(frozen=True, slots=True)
class TtsTarget:
    user_db: UserDatabase
    turn: TurnKey

    async def confirm(self) -> None:
        self.turn.require(await self.user_db.get_turn(self.turn.id), "tts")


@dataclass(frozen=True, slots=True)
class StageClaim:
    turn: TurnKey
    stage: Stage
    number: int

    @classmethod
    def from_pending(cls, row: Row, previous: Row, stage: Stage) -> "StageClaim":
        """시작 RPC는 잠근 행의 번호를 늘린다. 사전 조회 이후 다른 시도가 끝날 수 있다."""
        prior = previous.get(f"{stage}_attempt")
        number = row.get(f"{stage}_attempt")
        if type(prior) is not int or prior < 0 or type(number) is not int or number <= prior:
            raise InvalidStageRow(stage)
        key = TurnKey.from_row(previous, stage)
        claim = cls(key, stage, number)
        claim.require(row, "pending")
        return claim

    def require(self, row: Row, status: Literal["pending", "done", "ready", "failed"]) -> None:
        number = row.get(f"{self.stage}_attempt")
        if not self.turn.matches(row) or type(number) is not int or number != self.number or (
            row.get(_STATUS_FIELD[self.stage]) != status
        ):
            raise InvalidStageRow(self.stage)


def saved_transcript(row: Row) -> str:
    """확정된 음성 질문만 AI 입력이나 앱 응답으로 사용한다."""
    question = row.get("question")
    if row.get("question_status") != "done" or not isinstance(question, str) or not question.strip():
        raise InvalidStageRow("stt")
    return question
