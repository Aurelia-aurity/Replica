"""요청의 `Authorization: Bearer <Supabase JWT>`로 사용자를 확인한다.

사용자 id는 토큰을 Supabase Auth 서버로 확인해서만 얻는다. 앱이 보낸 user_id는 받지 않는다.
토큰은 로그·예외 문자열·반환값에 넣지 않는다.
"""

import base64
import json
import os
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from fastapi import Header

from app import db
from app.core.config import get_settings
from app.core.errors import AppError

ENV_FILE = Path(".env")  # core/config.py(pydantic-settings)가 읽는 파일과 같은 위치(실행 폴더)


def load_db_settings() -> db.Settings:
    """SUPABASE_* 설정을 읽는다. `.env`가 있으면 파일 값을 쓰고, 실제 환경변수가 있으면 그 값이 우선한다.

    pydantic-settings는 `.env` 값을 os.environ에 넣지 않으므로 DB 모듈이 직접 읽어야 한다.
    """
    if ENV_FILE.is_file():
        return db.Settings.from_env_file(ENV_FILE, override=os.environ)
    return db.Settings.from_env()


@lru_cache
def get_database() -> db.Database:
    try:
        return db.Database(replace(load_db_settings(), record_upload_max_bytes=get_settings().max_upload_mb * 1024 * 1024))
    except db.ValidationError:
        # SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY, SUPABASE_SECRET_KEY가 없거나 잘못된 서버 설정 문제다.
        raise RuntimeError("Supabase 환경변수 설정을 확인하세요.") from None


async def get_user_db(authorization: str | None = Header(default=None)) -> db.UserDatabase:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise db.AuthenticationError()
    database = get_database()
    try:
        return await database.for_user(token.strip())
    except db.AuthenticationError as error:
        if error.code != "user_not_found":
            raise
        signal = await _deleted_account_signal(database, token.strip())
        if signal is None:
            raise
        raise signal from None


def _subject(token: str) -> str | None:
    """JWT의 `sub`. 서명을 검증하지 않으므로 Auth 서버가 `user_not_found`로 답한 토큰의 작업 조회 키로만 쓴다."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        subject = claims["sub"]
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    return subject if isinstance(subject, str) else None


async def _deleted_account_signal(database: db.Database, token: str) -> AppError | None:
    """로그인 계정이 사라진 토큰에 돌려줄 계정 삭제 신호. 삭제 작업이 없으면 None(일반 401).

    작업 조회에 실패하면 DB 오류가 그대로 올라가 503이 되며, 완료로 추정하지 않는다.
    """
    subject = _subject(token)
    if subject is None:
        return None
    try:
        status = await database.account_deletion_status(subject)
    except db.ValidationError:  # sub가 UUID가 아니다.
        return None
    if status is None:
        return None
    if status == "completed":
        return AppError(401, "ACCOUNT_DELETED", "계정 삭제가 끝났어요.", retryable=False)
    return AppError(401, "ACCOUNT_DELETION_INCOMPLETE", "계정 삭제를 마무리하고 있어요.", retryable=True)
