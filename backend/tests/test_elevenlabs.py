"""ElevenLabs STT·TTS 클라이언트 테스트. 가짜 서버(httpx.MockTransport)로 요청 규격과 오류 변환을 확인한다.

실제 ElevenLabs 서버는 호출하지 않는다. 요청 규격은 공식 API 문서(2026-12-01 확인)를 따른다.
"""

import asyncio
import json
import logging

import httpx
import pytest

from app.clients.elevenlabs import ElevenLabsSTT, ElevenLabsTTS, SpeechProviderError, audio_format_of
from app.clients.stt import MockSTTClient, get_stt_client
from app.clients.tts import MockTTSClient, get_tts_client
from app.core.config import Settings, get_settings

KEY = "xi-secret-key-123"
VOICE = "voice-abc"


def run(coro):
    return asyncio.run(coro)


def stt_client(handler, **over) -> ElevenLabsSTT:
    return ElevenLabsSTT(KEY, transport=httpx.MockTransport(handler), **over)


def tts_client(handler, **over) -> ElevenLabsTTS:
    return ElevenLabsTTS(KEY, VOICE, transport=httpx.MockTransport(handler), **over)


# --- STT ---


def test_stt_sends_the_documented_multipart_request_and_returns_the_text():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"], seen["url"] = request.method, str(request.url)
        seen["key"] = request.headers.get("xi-api-key")
        seen["type"] = request.headers["content-type"]
        seen["body"] = request.content
        return httpx.Response(200, json={"language_code": "kor", "text": "안녕하세요", "words": []})

    text = run(stt_client(handler).transcribe(b"AUDIO-BYTES", "voice.m4a", "audio/mp4"))

    assert text == "안녕하세요"
    assert (seen["method"], seen["url"]) == ("POST", "https://api.elevenlabs.io/v1/speech-to-text")
    assert seen["key"] == KEY and seen["type"].startswith("multipart/form-data")
    body = seen["body"]
    assert b'name="model_id"' in body and b"scribe_v2" in body
    assert b'name="language_code"' in body and b"ko" in body
    assert b'name="file"; filename="voice.m4a"' in body and b"AUDIO-BYTES" in body and b"audio/mp4" in body


def test_stt_omits_the_language_when_it_is_not_set_and_uses_the_configured_model():
    seen = {}

    def handler(request):
        seen["body"] = request.content
        return httpx.Response(200, json={"text": "x"})

    run(stt_client(handler, language_code=None, model="scribe_v3").transcribe(b"a", "a.wav", None))
    assert b'name="language_code"' not in seen["body"] and b"scribe_v3" in seen["body"]
    assert b"application/octet-stream" in seen["body"]  # content_type이 없으면 일반 형식


@pytest.mark.parametrize("status,kind", [
    (401, "auth"), (403, "auth"), (429, "rate_limited"), (422, "invalid_request"), (400, "invalid_request"),
    (500, "server_error"), (503, "server_error"), (404, "unexpected_status"),
])
def test_stt_failures_become_a_provider_error_without_the_response_body(status, kind, caplog):
    secret_body = {"detail": {"message": "비밀 사정 " + KEY}}
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(SpeechProviderError) as err:
            run(stt_client(lambda r: httpx.Response(status, json=secret_body)).transcribe(b"a", "a.wav", None))
    assert (err.value.kind, err.value.status) == (kind, status)
    assert "비밀" not in str(err.value) and KEY not in str(err.value)
    assert "비밀" not in caplog.text and KEY not in caplog.text


def test_an_authentication_error_sent_as_400_is_classified_as_auth_for_stt_and_tts(caplog):
    body = {"detail": {"type": "authentication_error", "code": "invalid_api_key", "message": "비밀 사정 " + KEY}}

    def handler(request):
        return httpx.Response(400, json=body)

    with caplog.at_level(logging.DEBUG):
        for call in (stt_client(handler).transcribe(b"a", "a.wav", None), tts_client(handler).synthesize("hi")):
            with pytest.raises(SpeechProviderError) as err:
                run(call)
            assert (err.value.kind, err.value.status) == ("auth", 400)
            assert KEY not in str(err.value) and "비밀" not in str(err.value)
    assert KEY not in caplog.text and "비밀" not in caplog.text


@pytest.mark.parametrize("payload", [
    b"not json", b"[]", b"{}", b'{"detail": "text"}', b'{"detail": [{"type": "authentication_error"}]}',
    b'{"detail": {"type": "validation_error"}}',
])
def test_any_other_400_stays_an_invalid_request(payload):
    with pytest.raises(SpeechProviderError) as err:
        run(tts_client(lambda r: httpx.Response(400, content=payload)).synthesize("hi"))
    assert err.value.kind == "invalid_request"


@pytest.mark.parametrize("payload", [b"not json", b"{}", b'{"text": 5}', b'{"text": null}', b"[]"])
def test_stt_response_without_a_text_string_is_a_bad_response(payload):
    with pytest.raises(SpeechProviderError) as err:
        run(stt_client(lambda r: httpx.Response(200, content=payload)).transcribe(b"a", "a.wav", None))
    assert err.value.kind == "bad_response"


def test_stt_returns_an_empty_text_as_is_so_the_pipeline_can_reject_silence():
    assert run(stt_client(lambda r: httpx.Response(200, json={"text": ""})).transcribe(b"a", "a.wav", None)) == ""


def test_stt_timeout_is_a_timeout_error_and_a_connection_failure_is_unreachable():
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(TimeoutError):
        run(stt_client(slow).transcribe(b"a", "a.wav", None))

    def down(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(SpeechProviderError) as err:
        run(stt_client(down).transcribe(b"a", "a.wav", None))
    assert err.value.kind == "unreachable"


# --- TTS ---


def test_tts_sends_the_documented_json_request_and_returns_audio_with_its_format():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"], seen["url"] = request.method, request.url
        seen["key"] = request.headers.get("xi-api-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"MP3-DATA", headers={"content-type": "audio/mpeg"})

    audio, fmt = run(tts_client(handler).synthesize("안녕하세요. 잘 지냈어?"))

    assert (audio, fmt) == (b"MP3-DATA", "mp3")
    assert seen["method"] == "POST"
    assert seen["url"].path == f"/v1/text-to-speech/{VOICE}"
    assert seen["url"].params["output_format"] == "mp3_44100_128"
    assert seen["key"] == KEY
    assert seen["body"] == {"text": "안녕하세요. 잘 지냈어?", "model_id": "eleven_flash_v2_5", "language_code": "ko"}


def test_tts_default_model_is_flash_v2_5_because_flash_v2_is_english_only():
    assert Settings(_env_file=None).elevenlabs_tts_model == "eleven_flash_v2_5"


def test_tts_wav_output_format_and_no_language_are_passed_through():
    seen = {}

    def handler(request):
        seen["url"], seen["body"] = request.url, json.loads(request.content)
        return httpx.Response(200, content=b"RIFF")

    audio, fmt = run(tts_client(handler, output_format="wav_24000", language_code=None).synthesize("hi"))
    assert fmt == "wav" and seen["url"].params["output_format"] == "wav_24000"
    assert "language_code" not in seen["body"]


@pytest.mark.parametrize("bad", ["pcm_16000", "opus_48000_64", "ulaw_8000", ""])
def test_tts_rejects_output_formats_the_app_cannot_play(bad):
    with pytest.raises(ValueError):
        audio_format_of(bad)
    with pytest.raises(ValueError):
        ElevenLabsTTS(KEY, VOICE, output_format=bad)


@pytest.mark.parametrize("status,kind", [(401, "auth"), (429, "rate_limited"), (422, "invalid_request"), (500, "server_error")])
def test_tts_failures_become_a_provider_error_without_text_or_key(status, kind, caplog):
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(SpeechProviderError) as err:
            run(tts_client(lambda r: httpx.Response(status, json={"detail": "키 " + KEY})).synthesize("비밀 답변"))
    assert (err.value.kind, err.value.status) == (kind, status)
    for leaked in ("비밀 답변", KEY):
        assert leaked not in str(err.value) and leaked not in caplog.text


def test_tts_empty_audio_is_a_bad_response_and_timeout_is_a_timeout_error():
    with pytest.raises(SpeechProviderError) as err:
        run(tts_client(lambda r: httpx.Response(200, content=b"")).synthesize("hi"))
    assert err.value.kind == "bad_response"

    def slow(request):
        raise httpx.ConnectTimeout("slow", request=request)

    with pytest.raises(TimeoutError):
        run(tts_client(slow).synthesize("hi"))


def test_a_custom_base_url_is_used_without_a_double_slash():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, content=b"x")

    run(tts_client(handler, base_url="https://api.eu.residency.elevenlabs.io/").synthesize("hi"))
    assert seen["url"].startswith("https://api.eu.residency.elevenlabs.io/v1/text-to-speech/")


# --- 공급자 선택 ---


@pytest.fixture
def settings_env(monkeypatch):
    for name in ("STT_PROVIDER", "TTS_PROVIDER", "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("app.core.config.Settings.model_config", {**Settings.model_config, "env_file": None})
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def test_the_default_provider_is_still_mock(settings_env):
    assert isinstance(get_stt_client(), MockSTTClient) and isinstance(get_tts_client(), MockTTSClient)


def test_elevenlabs_providers_are_built_from_the_settings(settings_env):
    settings_env.setenv("STT_PROVIDER", "elevenlabs")
    settings_env.setenv("TTS_PROVIDER", "elevenlabs")
    settings_env.setenv("ELEVENLABS_API_KEY", KEY)
    settings_env.setenv("ELEVENLABS_VOICE_ID", VOICE)
    get_settings.cache_clear()
    assert isinstance(get_stt_client(), ElevenLabsSTT) and isinstance(get_tts_client(), ElevenLabsTTS)


def test_elevenlabs_without_a_key_or_voice_fails_clearly_without_printing_the_key(settings_env):
    settings_env.setenv("STT_PROVIDER", "elevenlabs")
    settings_env.setenv("TTS_PROVIDER", "elevenlabs")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="ELEVENLABS_API_KEY"):
        get_stt_client()
    with pytest.raises(RuntimeError, match="ELEVENLABS_API_KEY"):
        get_tts_client()
    settings_env.setenv("ELEVENLABS_API_KEY", KEY)
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="ELEVENLABS_VOICE_ID") as err:
        get_tts_client()
    assert KEY not in str(err.value)
    assert isinstance(get_stt_client(), ElevenLabsSTT)  # STT는 목소리 id가 필요 없다


def test_the_api_key_is_not_shown_in_the_settings_repr():
    assert KEY not in repr(Settings(_env_file=None, elevenlabs_api_key=KEY))
