"""User-scoped database functions. Construct via Database.for_user(), per request."""

from __future__ import annotations

import json
import math
import re
import struct
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Literal, Mapping, Sequence
from uuid import UUID, uuid4

from pydantic import ValidationError as ModelValidationError

from app.schemas.chat import StoredReplyEvidence
from app.schemas.persona import PersonaPatch

from .errors import (
    AuthenticationError, ConflictError, DatabaseError, DatabaseUnavailableError,
    EmptyWriteResult, NotFoundError, PermissionDeniedError, ValidationError,
)
from .record_text_types import REVIEW_TEXT_COLUMNS, TEXT_VERSION_STATE_COLUMNS, FailedProcessing, ProcessedText
from .transport import Settings, Transport, UrllibTransport

Row = dict[str, Any]
DELETION_JOB_FIELDS = (
    "id", "user_id", "target_type", "target_id", "status", "remaining_steps", "attempt_count",
    "last_error_code", "created_at", "updated_at", "finished_at", "next_attempt_at", "auto_retry_count", "parent_job_id",
)
Identifier = UUID | str
Stage = Literal["stt", "llm", "tts"]


def _id(value: Identifier) -> str:
    try:
        if not isinstance(value, (str, UUID)):
            raise ValueError()
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError() from None


def _text(value: str, *, max_length: int | None = None) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValidationError()
    if max_length is not None and len(value) > max_length:
        raise ValidationError()
    return value


def _integer(value: int, *, minimum: int = 0, maximum: int = 2**31 - 1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValidationError()
    return value


def _history_turn_no(row: Row) -> int:
    number = row.get("turn_no")
    if type(number) is not int or not 0 < number < 2**63:
        raise DatabaseError(code="invalid_response")
    return number


def _time(value: datetime, *, not_future: bool = False) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValidationError()
    if not_future and value > datetime.now(timezone.utc):
        raise ValidationError()
    return value.astimezone(timezone.utc).isoformat()


def _vector(value: Sequence[float]) -> str:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not 1 <= len(value) <= 16000:
        raise ValidationError()
    numbers = []
    for x in value:
        if isinstance(x, bool) or not isinstance(x, (float, int)):
            raise ValidationError()
        try:
            # pgvector stores float32, so check nonzero/finite after that conversion.
            number = struct.unpack("f", struct.pack("f", float(x)))[0]
        except (ValueError, OverflowError, struct.error):
            raise ValidationError() from None
        if not math.isfinite(number):
            raise ValidationError()
        numbers.append(number)
    if not any(x != 0 for x in numbers):
        raise ValidationError()
    return json.dumps(numbers, allow_nan=False, separators=(",", ":"))


def _page(limit: int, offset: int = 0) -> dict[str, str]:
    return {"limit": str(_integer(limit, minimum=1, maximum=100)), "offset": str(_integer(offset))}


def _rows(data: Any) -> list[Row]:
    if not isinstance(data, list) or any(not isinstance(x, dict) for x in data):
        raise DatabaseError(code="invalid_response")
    return data


def _json_argument_value(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return _time(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError("Expected a JSON value")


def _json_argument(value: Any, container: type) -> Any:
    expected = Mapping if container is dict else Sequence
    if not isinstance(value, expected) or isinstance(value, (str, bytes, bytearray)):
        raise ValidationError()
    try:
        copied = json.loads(json.dumps(
            dict(value) if container is dict else list(value),
            allow_nan=False,
            default=_json_argument_value,
        ))
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValidationError() from None
    return copied


def _one(data: Any, *, empty_error: type[DatabaseError] = NotFoundError) -> Row:
    if isinstance(data, dict):
        return data
    rows = _rows(data)
    if not rows:
        raise empty_error()
    if len(rows) != 1:
        raise DatabaseError(code="invalid_response")
    return rows[0]


RECORD_MIME_TYPES = {"text": ("text/plain",),
                     "audio": ("audio/wav", "audio/x-wav", "audio/mpeg", "audio/mp4", "audio/x-m4a")}


@dataclass(frozen=True)
class ChunkInput:
    chunk_no: int
    content: str
    embedding: Sequence[float]


class Database:
    """Reusable transport/config factory. Does not store any current user token."""

    def __init__(self, settings: Settings, *, transport: Transport | None = None):
        self._settings = settings
        self._transport = transport if transport is not None else UrllibTransport(settings)

    async def _request(self, method: str, path: str, *, token: str | None = None,
                       server: bool = False, params: Mapping[str, str] | None = None,
                       body: Any = None) -> Any:
        key = self._settings.secret_key if server else self._settings.publishable_key
        headers = {"apikey": key}
        if not server:
            if token is None:
                raise AuthenticationError()
            headers["Authorization"] = "Bearer " + token
        elif not key.startswith("sb_secret_"):
            # Only legacy service_role keys are JWTs. New secret keys belong in apikey only.
            headers["Authorization"] = "Bearer " + key
        if method in ("POST", "PATCH", "DELETE") and path.startswith("/rest/v1/"):
            headers["Prefer"] = "return=representation"
        response = await self._transport.request(method, path, headers=headers,
                                                  params=params or {}, body=body)
        if 200 <= response.status < 300:
            return response.data
        data = response.data if isinstance(response.data, dict) else {}
        upstream_code = data.get("code")
        code = upstream_code if isinstance(upstream_code, str) and re.fullmatch(r"[A-Z0-9]{5}|PGRST[0-9]{3}", upstream_code) else None
        if response.status == 401 or path == "/auth/v1/user" and response.status in (400, 403, 422):
            # 토큰은 유효하지만 그 로그인 계정이 이미 없는 경우만 구별해 둔다(계정 삭제 완료 판정).
            if path == "/auth/v1/user" and "user_not_found" in (data.get("error_code"), upstream_code):
                raise AuthenticationError(code="user_not_found")
            raise AuthenticationError(code=code)
        # PostgREST returns SQLSTATE 55000 as HTTP 500. Classify known database
        # state/constraint errors first; they are not a network/service outage.
        if code == "P0002":
            raise NotFoundError(code=code)
        if (path.startswith("/auth/v1/admin/users/") and response.status == 404
                and (data.get("error_code") == "user_not_found" or upstream_code == "user_not_found")):
            raise NotFoundError(code="user_not_found")
        if code in ("55000", "23505", "23503", "40001", "40P01"):
            raise ConflictError(code=code)
        if code in ("23514", "23502", "P1201", "P1202", "P1203") or code is not None and code.startswith("22"):
            raise ValidationError(code=code)
        if response.status == 403 or code == "42501":
            raise PermissionDeniedError(code=code)
        if response.status in (429, 502, 503, 504) or response.status >= 500:
            raise DatabaseUnavailableError(code=code, outcome_unknown=method != "GET")
        raise DatabaseError(code=code)

    async def account_deletion_status(self, auth_user_id: Identifier) -> str | None:
        """로그인 계정이 사라진 사용자의 가장 최근 계정 삭제 작업 상태. 작업이 없으면 None.

        서버 키 조회라 `auth_user_id`는 Supabase Auth가 `user_not_found`로 답한 토큰의 `sub`만 넘긴다.
        계정 작업의 `target_id`는 `user_id`가 비어도 남는다.
        """
        rows = _rows(await self._request("GET", "/rest/v1/deletion_jobs", server=True, params={
            "select": "status", "target_type": "eq.account", "target_id": "eq." + _id(auth_user_id),
            "order": "created_at.desc,id.desc", "limit": "1"}))
        if not rows:
            return None
        status = rows[0].get("status")
        if status not in ("pending", "running", "failed", "completed"):
            raise DatabaseError(code="invalid_response")
        return status

    async def for_user(self, access_token: str) -> UserDatabase:
        if (not isinstance(access_token, str) or not access_token or not access_token.isascii() or len(access_token) > 16384
                or any(c.isspace() for c in access_token) or access_token.startswith("sb_")):
            raise AuthenticationError()
        try:
            data = await self._request("GET", "/auth/v1/user", token=access_token)
            # Auth responds with a user object, not client-editable user_metadata claims.
            if not isinstance(data, dict) or data.get("role") != "authenticated" or data.get("is_anonymous") is True:
                raise AuthenticationError()
            user_id = _id(data.get("id"))
        except (ValidationError, PermissionDeniedError):
            raise AuthenticationError() from None
        return UserDatabase(self, user_id, access_token)


class UserDatabase:
    """Request-scoped. Never accept user_id from an HTTP request or retain across requests."""

    def __init__(self, database: Database, user_id: str, token: str):
        self._database, self._user_id, self._token = database, user_id, token

    @property
    def user_id(self) -> str:
        return self._user_id

    async def _select(self, table: str, **filters: str) -> list[Row]:
        data = await self._database._request("GET", "/rest/v1/" + table, token=self._token,
            params={"select": "*", **filters, "user_id": "eq." + self._user_id})
        rows = _rows(data)
        if any(row.get("user_id") != self._user_id for row in rows):
            raise DatabaseError(code="owner_mismatch")
        return rows

    async def _get(self, table: str, identifier: Identifier) -> Row:
        return _one(await self._select(table, id="eq." + _id(identifier), limit="1"))

    async def _insert(self, table: str, payload: Row) -> Row:
        return self._owned_one(await self._database._request("POST", "/rest/v1/" + table, server=True,
            body={**payload, "user_id": self._user_id}))

    def _owned_one(self, data: Any, *, empty_error: type[DatabaseError] = NotFoundError) -> Row:
        row = _one(data, empty_error=empty_error)
        if row.get("user_id") != self._user_id:
            raise DatabaseError(code="owner_mismatch")
        return row

    async def _update(self, table: str, identifier: Identifier, payload: Row, **conditions: str) -> Row:
        return self._owned_one(await self._database._request("PATCH", "/rest/v1/" + table, server=True,
            params={**conditions, "id": "eq." + _id(identifier), "user_id": "eq." + self._user_id},
            body=payload), empty_error=ConflictError)

    async def _rpc(self, name: str, *, select: str | None = None, **params: Any) -> Any:
        try:
            return await self._database._request("POST", "/rest/v1/rpc/" + name, server=True,
                params=None if select is None else {"select": select},
                body={**params, "p_user_id": self._user_id})
        except ValidationError as error:
            if name == "create_chat_turn" and error.code == "22023":
                # All input is validated locally; this SQL error denotes ID/payload reuse.
                raise ConflictError(code=error.code) from None
            raise

    async def create_persona(self, name: str, *, persona_id: Identifier | None = None) -> Row:
        return await self._insert("personas", {"id": _id(uuid4() if persona_id is None else persona_id), "name": _text(name)})

    async def get_persona(self, persona_id: Identifier) -> Row:
        return await self._get("personas", persona_id)

    async def list_personas(self, *, limit: int = 50, offset: int = 0) -> list[Row]:
        return await self._select("personas", **_page(limit, offset), order="created_at.desc,id.desc")

    async def update_persona_addresses(
        self, persona_id: Identifier, *, fields: PersonaPatch | Mapping[str, str | None],
    ) -> Row:
        """대화 상대 호칭만 수정하고 생략된 필드는 보존한다."""
        pid = _id(persona_id)
        try:
            patch = PersonaPatch.model_validate(fields)
        except ModelValidationError:
            raise ValidationError() from None
        return self._owned_one(await self._rpc(
            "update_persona_addresses", p_persona_id=pid, p_fields=patch.model_dump(exclude_unset=True),
        ))

    async def create_session(self, persona_id: Identifier, *, ai_notice_ack_at: datetime,
                             title: str | None = None, session_id: Identifier | None = None) -> Row:
        payload = {"id": _id(uuid4() if session_id is None else session_id), "persona_id": _id(persona_id),
                   "ai_notice_ack_at": _time(ai_notice_ack_at, not_future=True),
                   "title": None if title is None else _text(title, max_length=200)}
        await self.get_persona(persona_id)
        return await self._insert("chat_sessions", payload)

    async def get_session(self, session_id: Identifier) -> Row:
        return await self._get("chat_sessions", session_id)

    async def list_sessions(self, *, persona_id: Identifier | None = None,
                            limit: int = 50, offset: int = 0) -> list[Row]:
        filters = {} if persona_id is None else {"persona_id": "eq." + _id(persona_id)}
        return await self._select("chat_sessions", **filters, **_page(limit, offset), order="created_at.desc,id.desc")

    async def delete_session_rows(self, session_id: Identifier) -> None:
        await self.get_session(session_id)
        data = await self._database._request("DELETE", "/rest/v1/chat_sessions", server=True,
            params={"id": "eq." + _id(session_id), "user_id": "eq." + self._user_id})
        self._owned_one(data, empty_error=ConflictError)

    async def get_turn(self, turn_id: Identifier) -> Row:
        return await self._get("chat_turns", turn_id)

    async def list_turns(self, session_id: Identifier, *, after_turn_no: int = 0, limit: int = 50) -> list[Row]:
        filters = {"session_id": "eq." + _id(session_id),
                   "turn_no": "gt." + str(_integer(after_turn_no, maximum=2**63 - 1)),
                   **_page(limit), "order": "turn_no.asc"}
        await self.get_session(session_id)
        return await self._select("chat_turns", **filters)

    async def get_recent_history(self, session_id: Identifier, *, limit: int = 20,
                                 before_turn_id: Identifier | None = None, expected_turn_no: int | None = None) -> list[Row]:
        """Latest complete pairs in chronological order; exclude the current/future turns."""
        sid = _id(session_id)
        _integer(limit, minimum=1, maximum=20)
        await self.get_session(sid)
        filters = {"session_id": "eq." + sid, "question_status": "eq.done", "answer_status": "eq.done",
                   "order": "turn_no.desc", "limit": str(limit)}
        anchor_id = None if before_turn_id is None else _id(before_turn_id)
        if expected_turn_no is not None:
            if anchor_id is None:
                raise ValidationError()
            _integer(expected_turn_no, minimum=1, maximum=2**63 - 1)
        upper = 2**63
        if anchor_id is not None:
            current = await self.get_turn(anchor_id)
            if current.get("id") != anchor_id:
                raise DatabaseError(code="invalid_response")
            if current.get("session_id") != sid:
                raise NotFoundError()
            upper = _history_turn_no(current)
            if expected_turn_no is not None and upper != expected_turn_no:
                raise DatabaseError(code="invalid_response")
            filters["turn_no"] = "lt." + str(upper)
        rows = await self._select("chat_turns", **filters)
        if len(rows) > limit:
            raise DatabaseError(code="invalid_response")
        pairs = []
        for row in rows:
            number = _history_turn_no(row)
            if (row.get("session_id") != sid or row.get("question_status") != "done"
                    or row.get("answer_status") != "done" or number >= upper
                    or (anchor_id is not None and row.get("id") == anchor_id)):
                raise DatabaseError(code="invalid_response")
            upper = number
            pairs.append({"user": _text(row.get("question")), "assistant": _text(row.get("answer"))})
        pairs.reverse()
        return pairs

    async def create_chat_turn(self, session_id: Identifier, turn_id: Identifier, *,
                               input_mode: Literal["text", "voice"], question: str | None = None,
                               audio_sha256: str | None = None) -> Row:
        session, turn = _id(session_id), _id(turn_id)
        if input_mode == "text":
            _text(question)
            if audio_sha256 is not None:
                raise ValidationError()
        elif input_mode == "voice":
            if question is not None or not isinstance(audio_sha256, str) or not re.fullmatch("[0-9a-f]{64}", audio_sha256):
                raise ValidationError()
        else:
            raise ValidationError()
        await self.get_session(session)
        return self._owned_one(await self._rpc("create_chat_turn", p_session_id=session, p_turn_id=turn,
            p_input_mode=input_mode, p_question=question, p_audio_sha256=audio_sha256))

    async def start_chat_stage(self, turn_id: Identifier, stage: Stage, *,
                               model_name: str | None = None, with_audio: bool = False,
                               request_id: Identifier | None = None, expected_turn_no: int | None = None,
                               min_attempt: int | None = None) -> Row:
        identifier = _id(turn_id)
        if stage not in ("stt", "llm", "tts") or type(with_audio) is not bool:
            raise ValidationError()
        if stage == "llm":
            _text(model_name)
        elif model_name is not None:
            raise ValidationError()
        if expected_turn_no is not None or min_attempt is not None:
            if expected_turn_no is None or min_attempt is None:
                raise ValidationError()
            guard = {"p_expected_turn_no": _integer(expected_turn_no, minimum=1, maximum=2**63 - 1),
                     "p_min_attempt": _integer(min_attempt)}
            if stage == "tts":
                if request_id is not None or with_audio:
                    raise ValidationError()
                return self._owned_one(await self._rpc("start_chat_tts_guarded", p_turn_id=identifier, **guard),
                                       empty_error=EmptyWriteResult)
            if stage == "stt" and (request_id is not None or with_audio) or stage == "llm" and request_id is None:
                raise ValidationError()
            return self._owned_one(await self._rpc("start_chat_input_guarded", p_turn_id=identifier, p_stage=stage,
                p_model_name=model_name, p_with_audio=with_audio,
                p_request_id=None if request_id is None else _id(request_id), **guard), empty_error=EmptyWriteResult)
        extra = {}
        if request_id is not None:
            if stage != "llm":
                raise ValidationError()
            extra["p_request_id"] = _id(request_id)
        await self.get_turn(identifier)
        return self._owned_one(await self._rpc("start_chat_stage_v2" if extra else "start_chat_stage",
            p_turn_id=identifier, p_stage=stage, p_model_name=model_name, p_with_audio=with_audio, **extra),
            empty_error=EmptyWriteResult)

    async def finish_chat_stage(self, turn_id: Identifier, stage: Stage, *, attempt: int,
                                ok: bool, text: str | None = None, elapsed_ms: int | None = None,
                                error_code: str | None = None, total_ms: int | None = None,
                                finish_reason: Literal["stop", "length"] | None = None,
                                request_id: Identifier | None = None,
                                expected_turn_no: int | None = None) -> Row:
        identifier = _id(turn_id)
        _integer(attempt, minimum=1)
        if stage not in ("stt", "llm", "tts") or type(ok) is not bool:
            raise ValidationError()
        if elapsed_ms is not None:
            _integer(elapsed_ms)
        if ok and stage in ("stt", "llm"):
            _text(text)
        if error_code is not None and (not isinstance(error_code, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", error_code)):
            raise ValidationError()
        if total_ms is not None:
            _integer(total_ms)
        if finish_reason is not None and (stage != "llm" or not ok or finish_reason not in ("stop", "length")):
            raise ValidationError()
        if request_id is not None and stage != "llm":
            raise ValidationError()
        if expected_turn_no is not None:
            if stage not in ("stt", "tts") or total_ms is not None or (stage == "tts" and text is not None):
                raise ValidationError()
            extra_text = {"p_text": text} if stage == "stt" else {}
            return self._owned_one(await self._rpc(f"finish_chat_{stage}_guarded", p_turn_id=identifier,
                p_expected_turn_no=_integer(expected_turn_no, minimum=1, maximum=2**63 - 1),
                p_attempt=attempt, p_ok=ok, p_ms=elapsed_ms, p_error_code=error_code, **extra_text), empty_error=EmptyWriteResult)
        extra = {}
        if total_ms is not None or finish_reason is not None or request_id is not None:
            extra = {"p_total_ms": total_ms, "p_finish_reason": finish_reason,
                     "p_request_id": None if request_id is None else _id(request_id)}
        turn = await self.get_turn(identifier)
        if stage == "llm" and turn.get("llm_request_id") is not None and request_id is None:
            # Linked attempts must use the caller's ID on success and failure.
            # The SQL guard also checks under the row lock to cover read/write races.
            raise ConflictError(code="55000")
        return self._owned_one(await self._rpc("finish_chat_stage_v2" if extra else "finish_chat_stage",
            p_turn_id=identifier, p_stage=stage, p_attempt=attempt, p_ok=ok, p_text=text,
            p_ms=elapsed_ms, p_error_code=error_code, **extra), empty_error=EmptyWriteResult)

    async def record_turn_total_ms(self, turn_id: Identifier, stage: Stage, *, attempt: int, total_ms: int,
                                   expected_turn_no: int | None = None) -> Row:
        """CAS write for a finished latest stage; stale retries cannot overwrite timing."""
        if stage not in ("stt", "llm", "tts"):
            raise ValidationError()
        if expected_turn_no is not None:
            if stage not in ("llm", "tts"):
                raise ValidationError()
            return self._owned_one(await self._rpc(f"record_chat_{stage}_total_guarded", p_turn_id=_id(turn_id),
                p_expected_turn_no=_integer(expected_turn_no, minimum=1, maximum=2**63 - 1),
                p_attempt=_integer(attempt, minimum=1), p_total_ms=_integer(total_ms)), empty_error=EmptyWriteResult)
        return self._owned_one(await self._rpc("record_turn_total_ms", p_turn_id=_id(turn_id), p_stage=stage,
            p_attempt=_integer(attempt, minimum=1), p_total_ms=_integer(total_ms)), empty_error=EmptyWriteResult)

    async def expire_chat_stages(self, *, started_before: datetime, tts_started_before: datetime | None = None) -> int:
        cutoff = _time(started_before, not_future=True)
        # TTS만 더 오래 걸릴 수 있어 별도 기준을 줄 수 있다. 주지 않으면 TTS에도 started_before를 쓴다.
        # RPC는 두 기준을 항상 명시해 넘기는 expire_chat_stages_v2다(기존 2인자 RPC는 구버전 호환용으로 남아 있다).
        tts_cutoff = cutoff if tts_started_before is None else _time(tts_started_before, not_future=True)
        result = await self._rpc("expire_chat_stages_v2", p_started_before=cutoff, p_tts_started_before=tts_cutoff)
        if type(result) is not int or result < 0:
            raise DatabaseError(code="invalid_response")
        return result

    async def reserve_record(self, persona_id: Identifier, *, kind: Literal["text", "audio"],
                             original_name: str, mime_type: str, size_bytes: int,
                             consent_at: datetime, consent_version: str,
                             record_id: Identifier | None = None,
                             target_speaker: str | None = None, provider_speaker: str | None = None) -> Row:
        pid, rid = _id(persona_id), _id(uuid4() if record_id is None else record_id)
        if not isinstance(kind, str) or kind not in RECORD_MIME_TYPES or mime_type not in RECORD_MIME_TYPES[kind]:
            raise ValidationError()
        payload = {"id": rid, "persona_id": pid, "kind": kind,
            "original_name": _text(original_name, max_length=255), "mime_type": mime_type,
            "size_bytes": _integer(size_bytes, maximum=2**63 - 1),
            "object_path": self._user_id + "/" + rid + "/original",
            "consent_at": _time(consent_at, not_future=True), "consent_version": _text(consent_version, max_length=100),
            "consent_scopes": ["personalization"], "status": "uploading"}
        # 카카오톡 화자 선택값. `provider_speaker` 컬럼은 #124(병합됨)로 생겼다. 기존 호출과 같게 값이 있을 때만 보낸다.
        if target_speaker is not None:
            payload["target_speaker"] = _text(target_speaker, max_length=100)
        if provider_speaker is not None:
            payload["provider_speaker"] = _text(provider_speaker, max_length=100)
        await self.get_persona(pid)
        return await self._insert("records", payload)

    async def get_record(self, record_id: Identifier) -> Row:
        return await self._get("records", record_id)

    async def list_records(self, *, persona_id: Identifier | None = None,
                           limit: int = 50, offset: int = 0) -> list[Row]:
        filters = {"status": "neq.deleting"}  # 삭제 중인 기록은 목록에서 제외한다.
        if persona_id is not None:
            filters["persona_id"] = "eq." + _id(persona_id)
        return await self._select("records", **filters, **_page(limit, offset), order="created_at.desc,id.desc")

    async def update_record_status(self, record_id: Identifier, *, expected_status: str,
                                   status: str, error_code: str | None = None) -> Row:
        transitions = {"uploading": ("uploaded", "failed"), "uploaded": ("processing", "ready", "failed"),
                       "processing": ("ready", "failed"), "failed": ("uploading", "processing")}
        if not isinstance(expected_status, str) or not isinstance(status, str) or status not in transitions.get(expected_status, ()):
            raise ValidationError()
        if error_code is not None and (not isinstance(error_code, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", error_code)):
            raise ValidationError()
        record = await self.get_record(record_id)
        if record["status"] != expected_status:
            raise ConflictError()
        return await self._update("records", record_id,
            {"status": status, "error_code": error_code if status == "failed" else None}, status="eq." + expected_status)

    async def update_record_upload(self, record_id: Identifier, *, expected_updated_at: datetime,
                                   status: Literal["uploading", "uploaded"], speakers: Mapping[str, str | None],
                                   error_code: str | None = None) -> Row:
        """업로드 확인 단계의 화자·상태·오류를 한 번에 저장한다(SQL RPC `update_record_upload`).

        `expected_updated_at`은 파일을 검사하기 전에 읽은 기록의 `updated_at`이다. 그사이 기록이 바뀌었으면
        `ConflictError`(오래 걸린 요청이 최신 선택을 덮지 않는다). `speakers`는 `target_speaker`·`provider_speaker`의
        부분 매핑이며 생략한 키는 유지, `None`은 지운다. `error_code`는 `uploading`을 유지할 때만 쓰고 `uploaded`로
        바꿀 때는 `None`이어야 한다.
        """
        if status not in ("uploading", "uploaded") or not isinstance(speakers, Mapping):
            raise ValidationError()
        if error_code not in (None, "speaker_required", "speaker_not_found", "speaker_not_allowed")                 or status == "uploaded" and error_code is not None:
            raise ValidationError()
        patch = {}
        for name, value in speakers.items():
            if name not in ("target_speaker", "provider_speaker"):
                raise ValidationError()
            patch[name] = None if value is None else _text(value, max_length=100)
        return self._owned_one(await self._rpc("update_record_upload", p_record_id=_id(record_id),
            p_expected_updated_at=_time(expected_updated_at), p_status=status, p_speakers=patch,
            p_error_code=error_code))

    async def create_text_draft(self, record_id: Identifier, *, revision: int, content: str,
                                text_version_id: Identifier | None = None) -> Row:
        payload = {"id": _id(uuid4() if text_version_id is None else text_version_id), "record_id": _id(record_id),
                   "revision": _integer(revision, minimum=1), "content": _text(content), "status": "draft"}
        record = await self.get_record(record_id)
        payload["persona_id"] = record["persona_id"]
        return await self._insert("record_text_versions", payload)

    async def get_text_version(self, text_version_id: Identifier, *, include_content: bool = True) -> Row:
        return _one(await self._select("record_text_versions", id="eq." + _id(text_version_id), limit="1",
            select=REVIEW_TEXT_COLUMNS if include_content else TEXT_VERSION_STATE_COLUMNS))

    async def list_text_versions(self, record_id: Identifier) -> list[Row]:
        record = await self.get_record(record_id)
        if record.get("status") == "deleting":
            raise NotFoundError()
        return await self._all("record_text_versions", page_size=1, select=REVIEW_TEXT_COLUMNS,
                               record_id="eq." + _id(record_id), order="revision.asc")

    async def _all(self, table: str, *, page_size: int = 100, **filters: str) -> list[Row]:
        result: list[Row] = []
        while True:
            page = await self._select(table, **filters, **_page(page_size, len(result)))
            result.extend(page)
            if len(page) < page_size:
                return result

    async def edit_text_draft(self, text_version_id: Identifier, *, content: str,
                              expected_updated_at: datetime) -> Row:
        return self._owned_one(await self._rpc("edit_text_draft", p_text_version_id=_id(text_version_id),
            p_content=_text(content), p_expected_updated_at=_time(expected_updated_at)))

    async def confirm_record_text(self, text_version_id: Identifier) -> Row:
        await self.get_text_version(text_version_id, include_content=False)
        return self._owned_one(await self._rpc("confirm_record_text", p_text_version_id=_id(text_version_id)))

    async def confirm_current_record_text(self, text_version_id: Identifier, *,
                                          expected_updated_at: datetime, source: ProcessedText) -> Row:
        return self._owned_one(await self._rpc("confirm_current_record_text", select=REVIEW_TEXT_COLUMNS,
            p_text_version_id=_id(text_version_id),
            p_expected_updated_at=_time(expected_updated_at), p_source_format=source["source_format"],
            p_units=source["units"], p_speaker_candidates=source.get("speaker_candidates")))

    async def finish_record_processing(self, record_id: Identifier, *,
                                       expected_updated_at: datetime, result: ProcessedText | FailedProcessing) -> Row:
        return self._owned_one(await self._rpc("finish_record_processing", p_record_id=_id(record_id),
            p_expected_updated_at=_time(expected_updated_at), p_result=result))

    async def get_personalization_input(self, persona_id: Identifier) -> Row:
        persona = await self.get_persona(persona_id)
        sources = await self._all("record_text_versions", persona_id="eq." + _id(persona_id),
            status="eq.confirmed", select="*,records!inner(status)", **{"records.status": "eq.ready"}, order="id.asc")
        return {"source_revision": persona["data_revision"], "sources": sources}

    async def get_current_style_profile(self, persona_id: Identifier) -> Row | None:
        await self.get_persona(persona_id)
        rows = await self._select("style_profiles", persona_id="eq." + _id(persona_id), status="eq.ready", limit="1")
        return rows[0] if rows else None

    async def publish_style_profile(self, persona_id: Identifier, *, source_revision: int,
                                    content: dict, model_name: str, source_ids: Sequence[Identifier]) -> Row:
        pid, revision, model = _id(persona_id), _integer(source_revision, maximum=2**63 - 1), _text(model_name)
        if not isinstance(content, dict) or not content or not isinstance(source_ids, Sequence) or isinstance(source_ids, (str, bytes)):
            raise ValidationError()
        try:
            json.dumps(content, allow_nan=False)
        except (ValueError, TypeError, RecursionError):
            raise ValidationError() from None
        ids = list(dict.fromkeys(_id(i) for i in source_ids))
        if not ids:
            raise ValidationError()
        await self.get_persona(pid)
        return self._owned_one(await self._rpc("publish_style_profile", p_persona_id=pid,
            p_source_revision=revision, p_content=content, p_model_name=model, p_source_ids=ids))

    async def save_record_chunks(self, text_version_id: Identifier, *, embedding_model: str,
                                 chunks: Sequence[ChunkInput]) -> list[Row]:
        tid, model = _id(text_version_id), _text(embedding_model)
        if not isinstance(chunks, Sequence) or not 1 <= len(chunks) <= 100:
            raise ValidationError()
        payload, numbers, dimensions = [], set(), set()
        for chunk in chunks:
            if not isinstance(chunk, ChunkInput):
                raise ValidationError()
            number, content, vector = _integer(chunk.chunk_no), _text(chunk.content), _vector(chunk.embedding)
            if number in numbers:
                raise ValidationError()
            numbers.add(number)
            dimensions.add(len(chunk.embedding))
            payload.append({"user_id": self._user_id, "text_version_id": tid, "chunk_no": number,
                "content": content, "embedding": vector, "embedding_model": model,
                "embedding_dimensions": len(chunk.embedding)})
        if len(dimensions) != 1:
            raise ValidationError()
        version = await self.get_text_version(tid, include_content=False)
        record = await self.get_record(version["record_id"])
        if version["status"] != "confirmed" or record["status"] != "ready":
            raise ConflictError()
        for row in payload:
            row["persona_id"] = version["persona_id"]
        rows = _rows(await self._database._request("POST", "/rest/v1/record_chunks", server=True, body=payload))
        if len(rows) != len(payload) or any(row.get("user_id") != self._user_id for row in rows):
            raise DatabaseError(code="invalid_response")
        return rows

    async def search_record_chunks(self, persona_id: Identifier, *, embedding_model: str,
                                   query_embedding: Sequence[float], limit: int = 10,
                                   min_similarity: float = 0.5) -> list[Row]:
        pid, model, vector = _id(persona_id), _text(embedding_model), _vector(query_embedding)
        _integer(limit, minimum=1, maximum=50)
        if (isinstance(min_similarity, bool) or not isinstance(min_similarity, (int, float))
                or not math.isfinite(min_similarity) or not -1 <= min_similarity <= 1):
            raise ValidationError()
        await self.get_persona(pid)
        return _rows(await self._rpc("search_record_chunks", p_persona_id=pid, p_embedding_model=model,
            p_query_embedding=vector, p_limit=limit, p_min_similarity=min_similarity))

    def _deletion_response(self, data: Any) -> Row:
        row = self._owned_one(data)
        return {key: row[key] for key in DELETION_JOB_FIELDS if key in row}

    async def register_record_upload(self, record_id: Identifier, *, expires_at: datetime) -> Row:
        """Register a received Storage signature before returning it to the app."""
        return self._owned_one(await self._rpc("register_record_upload", p_record_id=_id(record_id),
            p_expires_at=_time(expires_at)))

    async def request_record_deletion(self, record_id: Identifier) -> Row:
        rid = _id(record_id)
        # Repeat calls must still reach the idempotent RPC after RLS hides the record.
        # The SQL function checks p_user_id itself and only queues deletion.
        return self._deletion_response(await self._rpc("request_record_deletion", p_record_id=rid))

    async def request_persona_deletion(self, persona_id: Identifier) -> Row:
        return self._deletion_response(await self._rpc("request_persona_deletion", p_persona_id=_id(persona_id)))

    async def request_account_deletion(self) -> Row:
        return self._deletion_response(await self._rpc("request_account_deletion"))

    async def retry_deletion_job(self, job_id: Identifier) -> Row:
        return self._deletion_response(await self._rpc("retry_deletion_job", p_job_id=_id(job_id)))

    async def get_deletion_job(self, job_id: Identifier) -> Row:
        return _one(await self._select("deletion_jobs", select=",".join(DELETION_JOB_FIELDS),
            id="eq." + _id(job_id), limit="1"))

    async def has_open_account_deletion(self) -> bool:
        """Check the current user's open account deletion job."""
        return bool(await self._select("deletion_jobs", select="user_id",
            target_type="eq.account", status="neq.completed", limit="1"))

    async def list_deletion_jobs(self, *, limit: int = 50, offset: int = 0) -> list[Row]:
        return await self._select("deletion_jobs", select=",".join(DELETION_JOB_FIELDS),
            **_page(limit, offset), order="created_at.desc,id.desc")

    async def confirm_record_text_v2(self, text_version_id: Identifier, *, source_format: str,
                                     units: Sequence[Mapping[str, Any]], speakers: Mapping[str, str | None]) -> Row:
        if source_format not in ("plain", "kakao", "audio"):
            raise ValidationError()
        return self._owned_one(await self._rpc("confirm_record_text_v2", p_text_version_id=_id(text_version_id),
            p_source_format=source_format, p_units=_json_argument(units, list),
            p_speakers=_json_argument(speakers, dict)))

    async def capture_personalization_snapshot(self, persona_id: Identifier, *, snapshot_id: Identifier,
                                                masking_policy_version: str) -> Row:
        return self._owned_one(await self._rpc("capture_personalization_snapshot", p_persona_id=_id(persona_id),
            p_snapshot_id=_id(snapshot_id), p_masking_policy_version=_text(masking_policy_version)))

    async def advance_personalization_source(self, persona_id: Identifier, *, expected_stamp: Identifier) -> str:
        return _id(await self._rpc("advance_personalization_source", p_persona_id=_id(persona_id),
            p_expected_stamp=_id(expected_stamp)))

    async def start_profile_analysis(self, snapshot_id: Identifier, *, operation_id: Identifier,
                                     deadline: datetime, runtime: Mapping[str, Any]) -> Row:
        return self._owned_one(await self._rpc("start_profile_analysis", p_snapshot_id=_id(snapshot_id),
            p_operation_id=_id(operation_id), p_deadline=_time(deadline), p_runtime=_json_argument(runtime, dict)))

    async def start_profile_analysis_node(self, operation_id: Identifier, *, attempt: int, node_id: Identifier,
                                          request_id: Identifier, kind: str, ranges: Sequence[Mapping[str, Any]],
                                          children: Sequence[Identifier]) -> Row:
        if kind not in ("analyze", "merge") or not isinstance(children, Sequence) or isinstance(children, (str, bytes)):
            raise ValidationError()
        return self._owned_one(await self._rpc("start_profile_analysis_node", p_operation_id=_id(operation_id),
            p_attempt=_integer(attempt, minimum=1), p_node_id=_id(node_id), p_request_id=_id(request_id),
            p_kind=kind, p_ranges=_json_argument(ranges, list), p_children=[_id(child) for child in children]))

    async def finish_profile_analysis_node(self, operation_id: Identifier, *, attempt: int, node_id: Identifier,
                                           request_id: Identifier, runtime: Mapping[str, Any], status: str,
                                           content: Mapping[str, Any] | None = None, model_name: str | None = None,
                                           error_code: str | None = None) -> Row:
        if status not in ("done", "failed", "unknown"):
            raise ValidationError()
        if error_code is not None and (not isinstance(error_code, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", error_code)):
            raise ValidationError()
        return self._owned_one(await self._rpc("finish_profile_analysis_node", p_operation_id=_id(operation_id),
            p_attempt=_integer(attempt, minimum=1), p_node_id=_id(node_id), p_request_id=_id(request_id),
            p_runtime=_json_argument(runtime, dict), p_status=status,
            p_content=None if content is None else _json_argument(content, dict),
            p_model_name=None if model_name is None else _text(model_name), p_error_code=error_code))

    async def publish_analysis_profile(self, operation_id: Identifier, *, attempt: int, root_node_id: Identifier) -> Row:
        return self._owned_one(await self._rpc("publish_analysis_profile", p_operation_id=_id(operation_id),
            p_attempt=_integer(attempt, minimum=1), p_root_node_id=_id(root_node_id)))

    async def get_profile_analysis_result(self, operation_id: Identifier, *, attempt: int) -> Row:
        return _one(await self._rpc("get_profile_analysis_result", p_operation_id=_id(operation_id),
            p_attempt=_integer(attempt, minimum=1)))

    async def start_record_index_build(self, snapshot_id: Identifier, *, build_id: Identifier,
                                       embedding_model: str, embedding_revision: str, dimensions: int) -> Row:
        return self._owned_one(await self._rpc("start_record_index_build", p_snapshot_id=_id(snapshot_id),
            p_build_id=_id(build_id), p_embedding_model=_text(embedding_model),
            p_embedding_revision=_text(embedding_revision), p_dimensions=_integer(dimensions, minimum=1, maximum=16000)))

    async def append_record_index_chunks(self, build_id: Identifier, *, chunks: Sequence[Mapping[str, Any]]) -> int:
        payload = _json_argument(chunks, list)
        if not payload:
            raise ValidationError()
        for chunk in payload:
            if not isinstance(chunk, dict):
                raise ValidationError()
            chunk["id"] = _id(chunk.get("id"))
            chunk["chunk_no"] = _integer(chunk.get("chunk_no"))
            chunk["content"] = _text(chunk.get("content"))
            chunk["embedding"] = json.loads(_vector(chunk.get("embedding")))
        count = await self._rpc("append_record_index_chunks", p_build_id=_id(build_id), p_chunks=payload)
        if type(count) is not int or count != len(payload):
            raise DatabaseError(code="invalid_response")
        return count

    async def activate_record_index_build(self, build_id: Identifier) -> Row:
        return self._owned_one(await self._rpc("activate_record_index_build", p_build_id=_id(build_id)))

    async def fail_record_index_build(self, build_id: Identifier) -> Row:
        return self._owned_one(await self._rpc("fail_record_index_build", p_build_id=_id(build_id)))

    async def read_persona_context(self, persona_id: Identifier, *, embedding_model: str, embedding_revision: str,
                                   query_embedding: Sequence[float], limit: int = 10,
                                   min_similarity: float = 0.5) -> Row:
        if (isinstance(min_similarity, bool) or not isinstance(min_similarity, (int, float))
                or not math.isfinite(min_similarity) or not -1 <= min_similarity <= 1):
            raise ValidationError()
        return _one(await self._rpc("read_persona_context", p_persona_id=_id(persona_id),
            p_embedding_model=_text(embedding_model), p_embedding_revision=_text(embedding_revision),
            p_query_embedding=_vector(query_embedding), p_limit=_integer(limit, minimum=1, maximum=10),
            p_min_similarity=min_similarity))

    async def get_record_reflection(self, record_id: Identifier) -> str:
        result = await self._rpc("get_record_reflection", p_record_id=_id(record_id))
        if result not in ("none", "pending", "reflected", "failed"):
            raise DatabaseError(code="invalid_response")
        return result

    async def bind_persona_chat_turn(self, turn_id: Identifier, *, request_id: Identifier,
                                     snapshot_id: Identifier, build_id: Identifier, profile_id: Identifier) -> Row:
        return self._owned_one(await self._rpc("bind_persona_chat_turn", p_turn_id=_id(turn_id),
            p_request_id=_id(request_id), p_snapshot_id=_id(snapshot_id), p_build_id=_id(build_id),
            p_profile_id=_id(profile_id)), empty_error=EmptyWriteResult)

    async def check_persona_chat_turn(self, turn_id: Identifier, *, request_id: Identifier, attempt: int) -> bool:
        result = await self._rpc("check_persona_chat_turn", p_turn_id=_id(turn_id),
            p_request_id=_id(request_id), p_attempt=_integer(attempt, minimum=1))
        if result is not True:
            raise DatabaseError(code="invalid_response")
        return result

    async def finish_persona_chat_turn(self, turn_id: Identifier, *, request_id: Identifier, attempt: int,
                                       ok: bool, text: str | None = None, elapsed_ms: int | None = None,
                                       error_code: str | None = None, total_ms: int | None = None,
                                       finish_reason: str | None = None, evidence: StoredReplyEvidence | None = None) -> Row:
        if (type(ok) is not bool or finish_reason not in (None, "stop", "length")
                or (not ok and finish_reason is not None)):
            raise ValidationError()
        if error_code is not None and (not isinstance(error_code, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", error_code)):
            raise ValidationError()
        if ok:
            _text(text)
        if evidence is not None and not ok:
            raise ValidationError()
        rpc = "finish_persona_chat_turn" if evidence is None else "finish_persona_chat_turn_with_evidence"
        extra = {} if evidence is None else {"p_evidence": evidence.model_dump(mode="json")}
        return self._owned_one(await self._rpc(rpc, p_turn_id=_id(turn_id),
            p_request_id=_id(request_id), p_attempt=_integer(attempt, minimum=1), p_ok=ok, p_text=text,
            p_ms=None if elapsed_ms is None else _integer(elapsed_ms), p_error_code=error_code,
             p_total_ms=None if total_ms is None else _integer(total_ms), p_finish_reason=finish_reason, **extra),
            empty_error=EmptyWriteResult)
