"""ElevenLabs STT(Scribe)·TTS(Flash v2.5) 클라이언트.

공식 API 문서 기준(2026-12-01 확인):
- STT: `POST /v1/speech-to-text` (multipart `model_id`, `file`, `language_code`), 응답 JSON의 `text`.
- TTS: `POST /v1/text-to-speech/{voice_id}?output_format=...` (JSON `text`, `model_id`, `language_code`), 응답은 음성 본문.
- 인증: `xi-api-key` 헤더. 키 대신 키 ID를 보내면 400(`detail.type = authentication_error`)이 온다(2026-12-03 실제 호출).
- 한국어: Flash v2(`eleven_flash_v2`)는 영어 전용이고, Flash v2.5(`eleven_flash_v2_5`)가 한국어를 지원한다.
  그래서 TTS 기본 모델은 `eleven_flash_v2_5`다.

실패해도 이 클라이언트는 다시 시도하지 않는다(TTS 재시도는 `turn_stages.synthesize`가 앱 대기 시간 안에서 한다).
오류·로그에는 API 키, 요청 본문(질문·답변), 공급자 응답 본문을 넣지 않는다.
"""

import logging

import httpx

logger = logging.getLogger(__name__)

STT_PATH = "/v1/speech-to-text"
TTS_PATH = "/v1/text-to-speech/{voice_id}"

# output_format 앞부분(코덱) → 앱에 알리는 형식. 지원하지 않는 형식은 설정 시점에 거절한다.
_FORMAT_BY_CODEC = {"mp3": "mp3", "wav": "wav"}


class SpeechProviderError(Exception):
    """공급자 호출 실패. 원인 분류(`kind`)와 HTTP 상태만 담고 응답 본문은 담지 않는다."""

    def __init__(self, kind: str, status: int | None = None):
        self.kind = kind
        self.status = status
        super().__init__(f"{kind}" + (f" (http {status})" if status is not None else ""))


def audio_format_of(output_format: str) -> str:
    """`mp3_44100_128` → `mp3`. 앱이 재생할 수 있는 mp3·wav만 허용한다."""
    codec = output_format.split("_", 1)[0]
    if codec not in _FORMAT_BY_CODEC:
        raise ValueError(f"ELEVENLABS_TTS_OUTPUT_FORMAT={output_format} 은 지원하지 않습니다(mp3_* 또는 wav_*).")
    return _FORMAT_BY_CODEC[codec]


def _is_authentication_error(res: httpx.Response) -> bool:
    """ElevenLabs는 일부 인증 실패(예: 키 대신 키 ID를 보냄)를 400으로 돌려준다. 오류 종류(`detail.type`)만 읽는다."""
    try:
        return res.json()["detail"]["type"] == "authentication_error"
    except (ValueError, KeyError, TypeError):
        return False


def _failure(res: httpx.Response) -> SpeechProviderError:
    status = res.status_code
    if status in (401, 403) or (status == 400 and _is_authentication_error(res)):
        kind = "auth"
    elif status == 429:
        kind = "rate_limited"
    elif status == 422 or status == 400:
        kind = "invalid_request"
    elif status >= 500:
        kind = "server_error"
    else:
        kind = "unexpected_status"
    logger.warning("ElevenLabs 호출 실패 kind=%s http=%d", kind, status)
    return SpeechProviderError(kind, status)


async def _post(transport: httpx.AsyncBaseTransport | None, timeout: float, url: str, **kwargs) -> httpx.Response:
    try:
        async with httpx.AsyncClient(transport=transport, timeout=timeout) as http:
            return await http.post(url, **kwargs)
    except httpx.TimeoutException:
        logger.warning("ElevenLabs 호출 시간 초과")
        raise TimeoutError from None
    except httpx.HTTPError:
        logger.warning("ElevenLabs 연결 실패")
        raise SpeechProviderError("unreachable") from None


class ElevenLabsSTT:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.elevenlabs.io",
        model: str = "scribe_v2",
        language_code: str | None = "ko",
        timeout_seconds: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._key = api_key
        self._url = base_url.rstrip("/") + STT_PATH
        self._model = model
        self._language = language_code
        self._timeout = timeout_seconds
        self._transport = transport

    async def transcribe(self, audio: bytes, filename: str, content_type: str | None) -> str:
        data = {"model_id": self._model, "tag_audio_events": "false", "diarize": "false"}
        if self._language:
            data["language_code"] = self._language
        res = await _post(
            self._transport, self._timeout, self._url, headers={"xi-api-key": self._key}, data=data,
            files={"file": (filename or "audio", audio, content_type or "application/octet-stream")},
        )
        if res.status_code != 200:
            raise _failure(res)
        try:
            text = res.json()["text"]
        except (ValueError, KeyError, TypeError):
            raise SpeechProviderError("bad_response", res.status_code) from None
        if not isinstance(text, str):
            raise SpeechProviderError("bad_response", res.status_code)
        return text


class ElevenLabsTTS:
    def __init__(
        self,
        api_key: str,
        voice_id: str,
        *,
        base_url: str = "https://api.elevenlabs.io",
        model: str = "eleven_flash_v2_5",
        language_code: str | None = "ko",
        output_format: str = "mp3_44100_128",
        timeout_seconds: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._key = api_key
        self._url = base_url.rstrip("/") + TTS_PATH.format(voice_id=voice_id)
        self._model = model
        self._language = language_code
        self._output_format = output_format
        self._format = audio_format_of(output_format)
        self._timeout = timeout_seconds
        self._transport = transport

    async def synthesize(self, text: str) -> tuple[bytes, str]:
        body: dict[str, str] = {"text": text, "model_id": self._model}
        if self._language:
            body["language_code"] = self._language
        res = await _post(
            self._transport, self._timeout, self._url, params={"output_format": self._output_format},
            headers={"xi-api-key": self._key}, json=body,
        )
        if res.status_code != 200:
            raise _failure(res)
        if not res.content:
            raise SpeechProviderError("bad_response", res.status_code)
        return res.content, self._format
