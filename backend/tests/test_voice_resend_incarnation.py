"""같은 음성을 다시 보낸 요청은 최초 생성 건의 응답만 받는다."""

import base64
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from app.clients.llm import LLMResult
from tests.fakes import FakeLLM, FakeSTT, FakeTTS, FakeUserDB, new_id
from tests.test_chat_voice import AUDIO, client as client, fake_db as fake_db, send_voice, use

ORIGINAL = ("원래 음성의 전사", "원래 음성의 답변")
REPLACEMENT = ("교체 음성의 전사", "교체 음성의 답변")
REPLACEMENT_AUDIO = AUDIO + b"synthetic replacement"


async def replace_turn(store: FakeUserDB, session_id: str, turn_id: str) -> None:
    del store.turns[turn_id]
    await store.create_chat_turn(session_id, turn_id, input_mode="voice",
                                 audio_sha256=hashlib.sha256(REPLACEMENT_AUDIO).hexdigest())
    first_setup_write = len(store.calls)
    await store.start_chat_stage(turn_id, "stt")
    await store.finish_chat_stage(turn_id, "stt", attempt=1, ok=True, text=REPLACEMENT[0], elapsed_ms=1)
    request_id = new_id()
    await store.start_chat_stage(turn_id, "llm", model_name="synthetic", with_audio=True, request_id=request_id)
    await store.finish_chat_stage(turn_id, "llm", attempt=1, ok=True, text=REPLACEMENT[1], elapsed_ms=1,
                                  finish_reason="stop", request_id=request_id)
    del store.calls[first_setup_write:]


def assert_no_voice_payload(response) -> None:
    assert response.status_code == 500, response.json()
    body = response.json()
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert {"transcript", "answer", "audio_base64", "audio_format"}.isdisjoint(body)
    assert all(text not in response.text for text in (*ORIGINAL, *REPLACEMENT))


@pytest.mark.parametrize("action", ["replace", "pending", "expire"])
def test_voice_resend_refresh_only_continues_the_original_turn(client, fake_db, monkeypatch, action):
    use(FakeSTT(ORIGINAL[0]), FakeLLM(LLMResult(ORIGINAL[1], "stop")))
    session_id, turn_id = fake_db.add_session(), new_id()
    assert send_voice(client, session_id, turn_id).status_code == 200
    now = datetime.now(timezone.utc)
    started = now - timedelta(minutes=10) if action == "expire" else now
    fake_db.turns[turn_id].update(tts_status="pending", tts_started_at=started)
    initial_number = fake_db.turns[turn_id]["turn_no"]
    fake_db.calls.clear()
    stt, llm, tts = use()
    expire = fake_db.expire_chat_stages

    async def expire_then_replace(**cutoffs) -> int:
        count = await expire(**cutoffs)
        await replace_turn(fake_db, session_id, turn_id)
        return count

    if action == "replace":
        monkeypatch.setattr(fake_db, "expire_chat_stages", expire_then_replace)

    response = send_voice(client, session_id, turn_id)

    assert len(fake_db.expire_calls) == 1
    assert stt.calls == llm.calls == []
    stored = fake_db.turns[turn_id]
    if action == "replace":
        assert_no_voice_payload(response)
        assert tts.calls == fake_db.calls == []
        assert stored["turn_no"] != initial_number and stored["tts_status"] is None
    elif action == "pending":
        assert response.status_code == 409 and response.json()["error"]["code"] == "CONFLICT"
        assert tts.calls == fake_db.calls == []
    else:
        assert response.status_code == 200
        body = response.json()
        assert (body["transcript"], body["answer"]) == ORIGINAL
        assert base64.b64decode(body["audio_base64"]) == b"RIFFfake"
        assert tts.calls == [ORIGINAL[1]]
        assert (stored["turn_no"], stored["tts_attempt"], stored["tts_status"]) == (initial_number, 2, "ready")


@pytest.mark.parametrize("replace_on_last_failure", [True, False])
def test_ready_voice_resend_returns_partial_text_only_from_the_original_turn(
    client, fake_db, monkeypatch, replace_on_last_failure,
):
    use(FakeSTT(ORIGINAL[0]), FakeLLM(LLMResult(ORIGINAL[1], "stop")))
    session_id, turn_id = fake_db.add_session(), new_id()
    assert send_voice(client, session_id, turn_id).status_code == 200
    original = fake_db.turns[turn_id].copy()
    fake_db.calls.clear()
    stt, llm, tts = use(tts=FakeTTS(RuntimeError("합성 제공자 실패")))
    synthesize = tts.synthesize

    async def synthesize_then_fail(text: str) -> tuple[bytes, str]:
        if replace_on_last_failure and len(tts.calls) == 2:
            await replace_turn(fake_db, session_id, turn_id)
        return await synthesize(text)

    monkeypatch.setattr(tts, "synthesize", synthesize_then_fail)
    response = send_voice(client, session_id, turn_id)

    assert stt.calls == llm.calls == fake_db.calls == []
    assert tts.calls == [ORIGINAL[1]] * 3
    if replace_on_last_failure:
        assert_no_voice_payload(response)
        assert fake_db.turns[turn_id]["tts_status"] is None
    else:
        assert response.status_code == 200
        body = response.json()
        assert (body["transcript"], body["answer"]) == ORIGINAL
        assert body["tts_status"] == "failed" and body["tts_error"]["code"] == "TTS_FAILED"
        assert body["audio_base64"] is None and body["audio_format"] is None
        assert fake_db.turns[turn_id] == original
