"""STT·LLM 단계의 멈춤 판정 시간은 외부 호출 대기시간보다 길어야 한다."""

import pytest

from app.core.config import Settings
from app.services.turn_stages import stage_stale_seconds


@pytest.mark.parametrize("llm_timeout, stt_provider, stt_timeout, expected", [
    (None, "mock", 60, 30),         # mock 모드는 기존 30초
    (15, "mock", 60, 45),
    (15, "elevenlabs", 60, 90),     # STT 60초 대기 중에 닫히지 않는다
    (60, "elevenlabs", 60, 90),
    (120, "elevenlabs", 60, 150),
])
def test_stale_limit_stays_above_every_call_timeout(llm_timeout, stt_provider, stt_timeout, expected):
    settings = Settings(llm_timeout_seconds=llm_timeout, stt_provider=stt_provider,
                        elevenlabs_timeout_seconds=stt_timeout)
    assert stage_stale_seconds(settings) == expected
