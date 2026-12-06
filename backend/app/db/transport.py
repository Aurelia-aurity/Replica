"""Small async REST adapter with no third-party runtime dependencies."""

from __future__ import annotations

import asyncio
import json
import math
import os
import socket
import re
from pathlib import Path
from dataclasses import dataclass, field
from http.client import HTTPException
from typing import Any, Final, Mapping, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .errors import DatabaseError, DatabaseUnavailableError, ValidationError
from .record_text_types import REVIEW_TEXT_COLUMNS

_RESPONSE_LIMIT: Final = 16 * 1024 * 1024


@dataclass(frozen=True)
class Settings:
    url: str
    publishable_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    timeout_seconds: float = 10.0
    allow_local_http: bool = False
    record_upload_max_bytes: int = 25 * 1024 * 1024

    def __post_init__(self) -> None:
        try:
            parts = urlsplit(self.url)
            parts.port
        except (ValueError, TypeError, AttributeError):
            raise ValidationError() from None
        local = self.allow_local_http and parts.hostname in ("localhost", "127.0.0.1", "::1")
        if (parts.scheme != "https" and not (local and parts.scheme == "http")) or not parts.hostname:
            raise ValidationError()
        if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
            raise ValidationError()
        if not all(isinstance(k, str) and k and k.isascii() and not any(c.isspace() for c in k)
                   for k in (self.publishable_key, self.secret_key)):
            raise ValidationError()
        if self.publishable_key.startswith("sb_secret_") or self.secret_key.startswith("sb_publishable_"):
            raise ValidationError()
        if (isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, (float, int))
                or not math.isfinite(self.timeout_seconds) or not 0 < self.timeout_seconds <= 120):
            raise ValidationError()

    @classmethod
    def from_env_file(cls, path: str | Path, *, override: Mapping[str, str] | None = None) -> Settings:
        """Explicit local loader. No discovery, interpolation, shell execution or logging."""
        try:
            source = Path(path)
            if source.stat().st_size > 65536:
                raise ValidationError()
            lines = source.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError, ValueError, TypeError):
            raise ValidationError() from None
        values: dict[str, str] = {}
        allowed = {"SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "SUPABASE_SECRET_KEY",
                   "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_DB_TIMEOUT_SECONDS"}
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
            if not match:
                raise ValidationError()
            name, value = match.groups()
            if name not in allowed:
                continue
            if name in values:
                raise ValidationError()
            if value.startswith(('"', "'")):
                quoted = re.fullmatch(r"(['\"])(.*?)\1\s*(?:#.*)?", value)
                if quoted is None:
                    raise ValidationError()
                value = quoted[2]
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
            values[name] = value
        if override is not None:
            values.update({k: v for k, v in override.items() if k in allowed})
        return cls.from_env(values)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        values = os.environ if env is None else env
        try:
            return cls(
                url=values["SUPABASE_URL"],
                publishable_key=values.get("SUPABASE_PUBLISHABLE_KEY") or values["SUPABASE_ANON_KEY"],
                secret_key=values.get("SUPABASE_SECRET_KEY") or values["SUPABASE_SERVICE_ROLE_KEY"],
                timeout_seconds=float(values.get("SUPABASE_DB_TIMEOUT_SECONDS", "10")),
            )
        except (KeyError, ValueError, TypeError):
            raise ValidationError() from None


@dataclass(frozen=True)
class Response:
    status: int
    data: Any


class Transport(Protocol):
    async def request(self, method: str, path: str, *, headers: Mapping[str, str],
                      params: Mapping[str, str], body: Any = None) -> Response: ...


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward Authorization or apikey to a redirect target.


class UrllibTransport:
    """Blocking I/O runs in asyncio's bounded default executor; no implicit retry."""

    def __init__(self, settings: Settings):
        self._settings = settings

    async def request(self, method: str, path: str, *, headers: Mapping[str, str],
                      params: Mapping[str, str], body: Any = None) -> Response:
        return await asyncio.to_thread(self._request, method, path, dict(headers), dict(params), body)

    def _request(self, method: str, path: str, headers: dict[str, str],
                 params: dict[str, str], body: Any) -> Response:
        if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
            raise ValidationError()
        url = self._settings.url.rstrip("/") + path
        if params:
            url += "?" + urlencode(params)
        try:
            data = None if body is None else json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            raise ValidationError() from None
        headers = {**headers, "Accept": "application/json", "Content-Type": "application/json"}
        request = Request(url, data=data, headers=headers, method=method)
        try:
            try:
                response = build_opener(_NoRedirect()).open(request, timeout=self._settings.timeout_seconds)
            except HTTPError as error:
                response = error
            with response:
                # Bound memory; raw error responses are intentionally discarded later.
                limit = _RESPONSE_LIMIT
                single_version = (
                    (method == "GET" and path == "/rest/v1/record_text_versions" and params.get("limit") == "1")
                    or (method == "POST" and path == "/rest/v1/rpc/confirm_current_record_text")
                )
                if response.code == 200 and single_version and params.get("select") == REVIEW_TEXT_COLUMNS:
                    # A JSON escape can grow one UTF-8 byte to six ASCII bytes; the other fields are bounded.
                    limit = max(limit, 6 * self._settings.record_upload_max_bytes + 4096)
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise DatabaseError(code="response_too_large", outcome_unknown=method != "GET")
                try:
                    payload = json.loads(raw) if raw else None
                except (ValueError, UnicodeError):
                    if response.code >= 400:
                        payload = None
                    else:
                        raise DatabaseError(code="invalid_response", outcome_unknown=method != "GET") from None
                return Response(response.code, payload)
        except (URLError, OSError, socket.timeout, HTTPException):
            raise DatabaseUnavailableError(outcome_unknown=method != "GET") from None
