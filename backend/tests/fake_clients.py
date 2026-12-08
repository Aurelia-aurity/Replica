"""외부 AI·음성·파일 저장소 테스트 대역."""

from datetime import datetime, timedelta, timezone

from app.clients.llm import LLMResult
from app.clients.storage import ObjectExists, SignedUpload, StorageUnavailable
from app.core.errors import AppError


class FakeLLM:
    """차례대로 준비한 결과(LLMResult 또는 예외)를 돌려준다."""

    name = "test-model"

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes) or [LLMResult("안녕, 반갑다.", "stop")]
        self.calls: list[dict] = []

    async def generate(self, message, history, persona_id, *, request_id=None):
        self.calls.append({"message": message, "history": list(history), "persona_id": persona_id,
                           "request_id": request_id})
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeSTT:
    """차례대로 준비한 전사문(str) 또는 예외를 돌려준다."""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes) or ["오늘 날씨 어때?"]
        self.calls: list[dict] = []

    async def transcribe(self, audio, filename, content_type):
        self.calls.append({"size": len(audio), "filename": filename, "content_type": content_type})
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeTTS:
    """차례대로 준비한 (바이트, 형식) 또는 예외를 돌려준다."""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes) or [(b"RIFFfake", "wav")]
        self.calls: list[str] = []

    async def synthesize(self, text):
        self.calls.append(text)
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def busy_error() -> AppError:
    return AppError(429, "AI_BUSY", "지금 다른 요청을 처리하고 있어요. 잠시 후 다시 시도해 주세요.",
                    retryable=True, stage="llm", db_error_code="llm_busy")


class FakeStorage:
    """메모리 Storage. `files`에 올린 것처럼 바이트를 넣어 두고 존재·크기·읽기를 흉내 낸다."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.upload_calls: list[tuple[str, str]] = []  # (object_path, mime_type)
        self.down = False  # True이면 모든 호출이 연결 실패
        self.short_reads: dict[str, int] = {}  # 경로 -> 읽기가 이 길이에서 끊긴 것처럼 짧게 돌려준다(Storage 응답 절단)

    def _check(self) -> None:
        if self.down:
            raise StorageUnavailable()

    async def create_upload(self, object_path, *, mime_type):
        self._check()
        if object_path in self.files:  # Storage는 이미 있는 객체의 서명 주소 발급을 400 KeyAlreadyExists로 거절한다(#120 실측)
            raise ObjectExists()
        self.upload_calls.append((object_path, mime_type))
        return SignedUpload(url=f"https://storage.test/sign/{object_path}?token=t{len(self.upload_calls)}",
                            headers={"Content-Type": mime_type},
                            expires_at=datetime.now(timezone.utc) + timedelta(hours=2))

    async def object_size(self, object_path):
        self._check()
        data = self.files.get(object_path)
        return None if data is None else len(data)

    async def read_object(self, object_path, *, max_bytes):
        self._check()
        data = self.files[object_path]
        if len(data) > max_bytes:
            raise StorageUnavailable()
        return data[: self.short_reads[object_path]] if object_path in self.short_reads else data

    async def read_head(self, object_path, *, size):
        self._check()
        head = self.files[object_path][:size]
        return head[: self.short_reads[object_path]] if object_path in self.short_reads else head
