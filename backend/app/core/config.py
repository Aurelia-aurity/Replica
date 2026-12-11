"""환경변수(.env) 기반 설정.

값은 코드에 직접 쓰지 않고 .env 또는 서버 환경변수로 주입한다.
API 키 같은 비밀값은 .env에만 두고 저장소에 올리지 않는다(NFR-03).
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Replica API"
    app_version: str = "0.1.0"
    app_env: Literal["local", "dev", "prod"] = "local"
    log_level: str = "INFO"

    # 웹앱은 브라우저가 API를 호출하므로 CORS가 적용된다. 배포 시 "*" 대신 웹앱 도메인만 허용한다.
    cors_origins: list[str] = ["*"]

    # 외부 연동 방식. 값만 바꿔 mock ↔ 실제 구현을 교체한다(NFR-05).
    llm_mode: Literal["mock", "remote"] = "mock"
    # None keeps enqueue disabled until a deployment selects its queue deadline.
    profile_job_timeout_seconds: int | None = Field(default=None, gt=0, le=86400)
    profile_server_url: str | None = None
    profile_server_token: SecretStr | None = None
    profile_tokenizer_dir: Path | None = None
    profile_request_timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    profile_worker_lease_seconds: int = Field(default=180, gt=0)
    profile_max_calls: int = Field(default=256, gt=0)
    # LLM_MODE=remote일 때만 쓴다. 시간 제한 수치는 GPU 측정과 합의 전이라 기본값을 두지 않는다.
    llm_server_url: str | None = None
    llm_server_token: SecretStr | None = None  # AI 서버의 REPLICA_SERVICE_TOKEN과 같은 값. 설정하면 Bearer로 보낸다.
    llm_timeout_seconds: float | None = Field(default=None, gt=0)
    # DB에 기록하는 답변 모델 라벨. 서비스 모델은 Qwen/Qwen3-8B다(2026-11-10 PM 결정, #107).
    # 배포 때 GPU 서버의 REPLICA_MODEL_ID와 같은 값으로 맞춘다. 코드·.env.example·README의 기본값은 같아야 한다(#65).
    llm_model_name: str = "Qwen/Qwen3-8B"
    query_encoder_model_dir: Path | None = None
    query_encoder_manifest: Path | None = None
    stt_provider: str = "mock"
    tts_provider: str = "mock"
    # STT_PROVIDER·TTS_PROVIDER=elevenlabs일 때만 쓴다. 키는 .env에만 둔다.
    elevenlabs_api_key: SecretStr | None = None
    elevenlabs_base_url: str = "https://api.elevenlabs.io"
    elevenlabs_stt_model: str = "scribe_v2"  # 한국어 지원 확인. scribe_v3도 쓸 수 있다.
    # Flash v2(eleven_flash_v2)는 영어 전용이라 한국어에는 쓰지 않는다. Flash v2.5가 한국어를 지원한다.
    elevenlabs_tts_model: str = "eleven_flash_v2_5"
    elevenlabs_voice_id: str | None = None  # 목소리 선택은 서비스 결정 사항이라 기본값이 없다.
    elevenlabs_tts_output_format: str = "mp3_44100_128"  # mp3_* 또는 wav_*
    elevenlabs_language_code: str | None = "ko"
    elevenlabs_timeout_seconds: float = Field(default=60.0, gt=0)  # 호출 한 번의 대기 시간(임시 값)
    # 개발용 /stt, /tts 점검 라우트. 기본은 꺼짐(404). 켜도 APP_ENV=prod에서는 열리지 않고,
    # APP_ENV=dev에서는 로그인(Bearer)이 필요하다. 외부 음성 공급자 비용·키가 걸린 경로라서 기본을 닫아 둔다(#67 N1).
    dev_speech_routes: bool = False

    # 삭제 worker를 이 프로세스의 백그라운드 작업으로 돌린다(contracts '삭제 작업의 상태와 처리 규칙'의 worker 배치 제안).
    # 기본은 꺼짐: 켜면 서비스 키로 Storage·DB·Auth를 지우므로 개발 DB에서 확인한 뒤 환경별로 켠다. 프로세스가 둘 이상이어도
    # DB의 소유 토큰이 한 작업을 한 worker에만 준다.
    deletion_worker_enabled: bool = False
    deletion_worker_poll_seconds: float = Field(default=5.0, gt=0)

    # 음성 업로드 최대 크기(MB). Cloudflare 무료 플랜 요청 한도(약 100MB)보다 작게 둔다.
    max_upload_mb: int = 25


@lru_cache
def get_settings() -> Settings:
    return Settings()
