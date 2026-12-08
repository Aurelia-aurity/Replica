"""STT(음성 → 텍스트) 클라이언트. `STT_PROVIDER`로 mock과 ElevenLabs를 교체한다."""

from typing import Protocol

from app.clients.elevenlabs import ElevenLabsSTT
from app.core.config import get_settings


class STTClient(Protocol):
    async def transcribe(self, audio: bytes, filename: str, content_type: str | None) -> str: ...


class MockSTTClient:
    async def transcribe(self, audio: bytes, filename: str, content_type: str | None) -> str:
        return f"(Mock 전사) 테스트 음성입니다. 파일: {filename}, {len(audio)} bytes"


def get_stt_client() -> STTClient:
    provider = get_settings().stt_provider
    if provider == "mock":
        return MockSTTClient()
    if provider == "elevenlabs":
        settings = get_settings()
        if settings.elevenlabs_api_key is None:
            raise RuntimeError("STT_PROVIDER=elevenlabs 에는 ELEVENLABS_API_KEY가 필요합니다.")
        return ElevenLabsSTT(
            settings.elevenlabs_api_key.get_secret_value(),
            base_url=settings.elevenlabs_base_url,
            model=settings.elevenlabs_stt_model,
            language_code=settings.elevenlabs_language_code,
            timeout_seconds=settings.elevenlabs_timeout_seconds,
        )
    raise NotImplementedError(f"STT_PROVIDER={provider} 는 아직 구현되지 않았습니다.")
