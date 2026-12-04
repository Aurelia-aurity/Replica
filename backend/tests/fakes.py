"""테스트용 가짜 DB·AI·STT·TTS. DB 모듈(app.db.UserDatabase)의 동작 규칙을 메모리에서 흉내 낸다.

턴 규칙은 infra의 SQL 함수(create_chat_turn, start_chat_stage, finish_chat_stage, expire_chat_stages)를 따른다.
"""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from app import db
from app.clients.llm import LLMResult
from app.clients.storage import ObjectExists, SignedUpload, StorageUnavailable
from app.core.errors import AppError
from app.schemas.persona import PersonaPatch

STAGE_FIELDS = {
    "stt": ("question_status", "stt_attempt", "stt_started_at", "stt_ms"),
    "llm": ("answer_status", "llm_attempt", "llm_started_at", "llm_ms"),
    "tts": ("tts_status", "tts_attempt", "tts_started_at", "tts_ms"),
}


ACCOUNT_ID = "00000000-0000-4000-8000-0000000000a1"  # 계정 삭제 작업의 target_id(사용자 id와 같은 UUID)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


def new_id() -> str:
    return str(UUID(int=uuid4().int))


class FakeUserDB:
    def __init__(self) -> None:
        self.personas: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.turns: dict[str, dict] = {}
        self._turn_seq = 0
        self.list_turns_calls = 0
        self.rows_read = 0  # list_turns가 돌려준 행 수 합계 (얼마나 읽었는지 확인용)
        self.calls: list[tuple] = []  # (함수, 단계) 호출 기록
        self.expire_calls: list[tuple] = []  # (started_before, tts_started_before) 기록
        self.records: dict[str, dict] = {}
        self.upload_updates: list[dict] = []  # update_record_upload 호출 기록
        self.deletion_jobs: dict[str, dict] = {}
        self.registered_uploads: list[tuple[str, datetime]] = []  # register_record_upload 호출 기록
        self.register_error: Exception | None = None  # 설정하면 register_record_upload가 이 오류를 낸다

    # --- 대화 상대·대화방 ---
    async def create_persona(self, name, *, persona_id=None):
        pid = str(persona_id or uuid4())
        if pid in self.personas:
            raise db.ConflictError(code="23505")
        now = _iso(_now())
        row = {"id": pid, "user_id": "u-secret", "name": name, "status": "active", "data_revision": 0,
               "display_name": None, "provider_address": None, "created_at": now, "updated_at": now}
        self.personas[pid] = row
        return dict(row)

    async def get_persona(self, persona_id):
        row = self.personas.get(str(persona_id))
        if row is None:
            raise db.NotFoundError(code="P0002")
        return dict(row)

    async def list_personas(self, *, limit=50, offset=0):
        rows = sorted(self.personas.values(), key=lambda r: r["created_at"], reverse=True)
        return [dict(r) for r in rows[offset:offset + limit]]

    async def update_persona_addresses(self, persona_id: UUID, fields: PersonaPatch):
        row = self.personas.get(str(persona_id))
        if row is None or row["user_id"] != "u-secret" or row["status"] != "active":
            raise db.NotFoundError(code="P0002")
        row.update(fields.model_dump(exclude_unset=True), updated_at=_iso(_now()))
        return dict(row)

    async def create_session(self, persona_id, *, ai_notice_ack_at, title=None, session_id=None):
        await self.get_persona(persona_id)
        if ai_notice_ack_at > _now():
            raise db.ValidationError()
        sid = str(session_id or uuid4())
        now = _iso(_now())
        row = {"id": sid, "user_id": "u-secret", "persona_id": str(persona_id), "title": title,
               "ai_notice_ack_at": _iso(ai_notice_ack_at), "created_at": now, "updated_at": now}
        self.sessions[sid] = row
        return dict(row)

    async def get_session(self, session_id):
        row = self.sessions.get(str(session_id))
        if row is None:
            raise db.NotFoundError(code="P0002")
        return dict(row)

    async def list_sessions(self, *, persona_id=None, limit=50, offset=0):
        rows = [r for r in self.sessions.values() if persona_id is None or r["persona_id"] == str(persona_id)]
        rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)  # 생성 시각, 같으면 id 내림차순
        return [dict(r) for r in rows[offset:offset + limit]]

    async def delete_session_rows(self, session_id):
        await self.get_session(session_id)
        del self.sessions[str(session_id)]
        self.turns = {k: v for k, v in self.turns.items() if v["session_id"] != str(session_id)}  # DB의 연쇄 삭제

    # --- 대화 턴 ---
    async def create_chat_turn(self, session_id, turn_id, *, input_mode, question=None, audio_sha256=None):
        sid, tid = str(session_id), str(turn_id)
        if sid not in self.sessions:
            raise db.NotFoundError(code="P0002")
        fingerprint = (input_mode, question if input_mode == "text" else audio_sha256)
        existing = self.turns.get(tid)
        if existing is not None:
            if existing["session_id"] != sid or existing["_fingerprint"] != fingerprint:
                raise db.ConflictError(code="22023")
            return self._public(existing)
        self._turn_seq += 1
        row = {"id": tid, "session_id": sid, "user_id": "u-secret", "turn_no": self._turn_seq,
               "input_mode": input_mode, "question": question if input_mode == "text" else None,
               "question_status": "done" if input_mode == "text" else "pending",
               "answer": None, "answer_status": None, "tts_status": None, "model_name": None,
               "audio_requested": False, "error_message": None, "_fingerprint": fingerprint,
               "stt_attempt": 0, "llm_attempt": 0, "tts_attempt": 0,
               "stt_started_at": None, "llm_started_at": None, "tts_started_at": None,
               "stt_ms": None, "llm_ms": None, "tts_ms": None, "total_ms": None,
               "finish_reason": None, "llm_request_id": None, "created_at": _iso(_now())}
        self.turns[tid] = row
        return self._public(row)

    async def start_chat_stage(self, turn_id, stage, *, model_name=None, with_audio=False, request_id=None):
        self.calls.append(("start", stage))
        row = self._turn(turn_id)
        if request_id is not None:
            if stage != "llm":
                raise db.ValidationError()
            if any(r["llm_request_id"] == str(request_id) for r in self.turns.values()):
                raise db.ConflictError(code="23505")  # 같은 요청 ID를 다른 시도가 이미 쓰고 있다(고유 인덱스)
        if stage == "stt":
            ok = (row["input_mode"] == "voice" and row["answer_status"] is None
                  and (row["question_status"] == "failed"
                       or (row["question_status"] == "pending" and row["stt_attempt"] == 0)))
            if not ok:
                raise db.ConflictError(code="55000")
            row.update(question_status="pending", question=None, stt_attempt=row["stt_attempt"] + 1,
                       stt_started_at=_now(), stt_ms=None, error_message=None, total_ms=None)
        elif stage == "llm":
            if not model_name:
                raise db.ValidationError()
            if row["question_status"] != "done" or row["answer_status"] not in (None, "failed"):
                raise db.ConflictError(code="55000")
            row.update(answer_status="pending", answer=None, llm_attempt=row["llm_attempt"] + 1,
                       llm_started_at=_now(), model_name=model_name, llm_ms=None, tts_status=None, tts_ms=None,
                       tts_started_at=None, audio_requested=with_audio, error_message=None, total_ms=None,
                       finish_reason=None, llm_request_id=None if request_id is None else str(request_id))
        elif stage == "tts":
            if row["answer_status"] != "done" or row["tts_status"] not in (None, "failed"):
                raise db.ConflictError(code="55000")
            row.update(tts_status="pending", audio_requested=True, tts_attempt=row["tts_attempt"] + 1,
                       tts_started_at=_now(), tts_ms=None, error_message=None, total_ms=None)
        else:
            raise db.ValidationError()
        return self._public(row)

    async def finish_chat_stage(self, turn_id, stage, *, attempt, ok, text=None, elapsed_ms=None, error_code=None,
                                total_ms=None, finish_reason=None, request_id=None):
        self.calls.append(("finish", stage, ok))
        row = self._turn(turn_id)
        if finish_reason is not None and (stage != "llm" or not ok or finish_reason not in ("stop", "length")):
            raise db.ValidationError()
        if request_id is not None and stage != "llm":
            raise db.ValidationError()
        v2 = total_ms is not None or finish_reason is not None or request_id is not None
        if stage == "llm" and request_id is None and row["llm_request_id"] is not None:
            raise db.ConflictError(code="55000")  # 연결된 시도는 기존 완료 경로도 거부한다
        if v2 and stage == "llm" and request_id is not None and str(request_id) != row["llm_request_id"]:
            raise db.ConflictError(code="55000")
        status_key, attempt_key, _, ms_key = STAGE_FIELDS[stage]
        if row[status_key] != "pending" or row[attempt_key] != attempt:
            raise db.ConflictError(code="55000")
        if ok and stage in ("stt", "llm") and not (text and text.strip()):
            raise db.ValidationError()
        done = {"stt": "done", "llm": "done", "tts": "ready"}[stage]
        row[status_key] = done if ok else "failed"
        row[ms_key] = elapsed_ms
        row["error_message"] = None if ok else (error_code or f"{stage}_failed")
        if ok and stage == "stt":
            row["question"] = text
        if ok and stage == "llm":
            row["answer"] = text
        if v2:
            row["total_ms"] = total_ms
            if stage == "llm":
                row["finish_reason"] = finish_reason
        return self._public(row)

    async def record_turn_total_ms(self, turn_id, stage, *, attempt, total_ms):
        self.calls.append(("total", stage))
        row = self._turn(turn_id)
        status_key, attempt_key, _, _ = STAGE_FIELDS[stage]
        pending = "pending" in (row["question_status"], row["answer_status"], row["tts_status"])
        stale = (
            row[attempt_key] != attempt or row[status_key] not in ("done", "ready", "failed") or pending
            or (stage == "stt" and row["llm_attempt"] > 0) or (stage == "llm" and row["tts_attempt"] > 0)
            or (row["total_ms"] is not None and row["total_ms"] != total_ms)
        )
        if stale:
            raise db.ConflictError(code="55000")
        row["total_ms"] = total_ms
        return self._public(row)

    async def expire_chat_stages(self, *, started_before, tts_started_before=None):
        self.expire_calls.append((started_before, tts_started_before))
        count = 0
        for row in self.turns.values():
            for stage, (status_key, _, started_key, _) in STAGE_FIELDS.items():
                cutoff = (tts_started_before or started_before) if stage == "tts" else started_before  # SQL과 같은 규칙
                if row[status_key] == "pending" and row[started_key] is not None and row[started_key] < cutoff:
                    row[status_key] = "failed"
                    row["error_message"] = f"{stage}_timeout"
                    count += 1
        return count

    async def get_turn(self, turn_id):
        return self._public(self._turn(turn_id))

    async def list_turns(self, session_id, *, after_turn_no=0, limit=50):
        if str(session_id) not in self.sessions:
            raise db.NotFoundError(code="P0002")
        rows = [r for r in self.turns.values() if r["session_id"] == str(session_id) and r["turn_no"] > after_turn_no]
        result = [self._public(r) for r in sorted(rows, key=lambda r: r["turn_no"])[:limit]]
        self.list_turns_calls += 1
        self.rows_read += len(result)
        return result

    async def get_recent_history(self, session_id, *, limit=20, before_turn_id=None):
        """DB 모듈과 같은 규칙: 끝난 쌍만, 현재 턴보다 앞선 것만, 최근 limit개를 오래된 순으로."""
        if str(session_id) not in self.sessions:
            raise db.NotFoundError(code="P0002")
        rows = [r for r in self.turns.values() if r["session_id"] == str(session_id)
                and r["question_status"] == "done" and r["answer_status"] == "done"]
        if before_turn_id is not None:
            current = self._turn(before_turn_id)
            rows = [r for r in rows if r["turn_no"] < current["turn_no"]]
        rows = sorted(rows, key=lambda r: r["turn_no"], reverse=True)[:limit]
        self.list_turns_calls += 1
        self.rows_read += len(rows)
        return [{"user": r["question"], "assistant": r["answer"]} for r in reversed(rows)]

    # --- 기록 (infra redesign.sql의 records 규칙을 흉내) ---
    async def reserve_record(self, persona_id, *, kind, original_name, mime_type, size_bytes, consent_at,
                             consent_version, record_id=None, target_speaker=None, provider_speaker=None):
        await self.get_persona(persona_id)
        rid = str(record_id or uuid4())
        if rid in self.records:
            raise db.ConflictError(code="23505")
        now = _iso(_now())
        row = {"id": rid, "user_id": "u-secret", "persona_id": str(persona_id), "kind": kind,
               "original_name": original_name, "mime_type": mime_type, "size_bytes": size_bytes,
               "object_path": f"u-secret/{rid}/original", "consent_at": consent_at.isoformat(),
               "consent_version": consent_version, "consent_scopes": ["personalization"], "status": "uploading",
               "error_code": None, "target_speaker": target_speaker, "provider_speaker": provider_speaker,
               "created_at": now, "updated_at": now}
        self.records[rid] = row
        return dict(row)

    async def get_record(self, record_id):
        row = self.records.get(str(record_id))
        if row is None or row["status"] == "deleting":  # 삭제 중인 기록은 RLS가 숨긴다
            raise db.NotFoundError(code="P0002")
        return dict(row)

    async def list_records(self, *, persona_id=None, limit=50, offset=0):
        rows = [r for r in self.records.values()
                if r["status"] != "deleting" and (persona_id is None or r["persona_id"] == str(persona_id))]
        rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return [dict(r) for r in rows[offset:offset + limit]]

    # --- 삭제(계약: backend-db '삭제 추가안', app-backend '삭제 작업의 상태와 처리 규칙') ---

    def _open_job(self, target_type, target_id=None):
        for job in self.deletion_jobs.values():
            if job["target_type"] == target_type and job["status"] != "completed" and (
                    target_id is None or job["target_id"] == target_id):
                return job
        return None

    def _new_job(self, target_type, target_id, steps) -> dict:
        now = _iso(_now())
        job = {"id": new_id(), "user_id": "u-secret", "target_type": target_type, "target_id": target_id,
               "status": "pending", "remaining_steps": list(steps), "attempt_count": 0, "last_error_code": None,
               "next_attempt_at": None, "parent_job_id": None, "lease_token": None, "manifest": {"secret": 1},
               "created_at": now, "updated_at": now, "finished_at": None, "_seq": len(self.deletion_jobs)}
        self.deletion_jobs[job["id"]] = job
        return job

    async def register_record_upload(self, record_id, *, expires_at):
        if self.register_error is not None:
            raise self.register_error
        row = self.records.get(str(record_id))
        if row is None or row["status"] != "uploading":
            raise db.NotFoundError(code="P0002")  # 삭제 중·없음·이미 올라감은 모두 P0002
        self.registered_uploads.append((str(record_id), expires_at))
        return dict(row)

    async def request_record_deletion(self, record_id):
        rid = str(record_id)
        job = self._open_job("record", rid)
        if job is not None:
            return dict(job)
        if self._open_job("account") is not None or rid not in self.records or self.records[rid]["status"] == "deleting":
            raise db.NotFoundError(code="P0002")
        self.records[rid]["status"] = "deleting"
        return dict(self._new_job("record", rid, ["storage", "database"]))

    async def request_persona_deletion(self, persona_id):
        pid = str(persona_id)
        job = self._open_job("persona", pid)
        if job is not None:
            return dict(job)
        if self._open_job("account") is not None or pid not in self.personas:
            raise db.NotFoundError(code="P0002")
        for row in self.records.values():
            if row["persona_id"] == pid:
                row["status"] = "deleting"
        return dict(self._new_job("persona", pid, ["storage", "database"]))

    async def request_account_deletion(self):
        job = self._open_job("account")
        if job is not None:
            return dict(job)
        for row in self.records.values():
            row["status"] = "deleting"
        return dict(self._new_job("account", ACCOUNT_ID, ["storage", "database", "auth"]))

    async def get_deletion_job(self, job_id):
        job = self.deletion_jobs.get(str(job_id))
        if job is None:
            raise db.NotFoundError(code="P0002")
        return dict(job)

    async def has_open_account_deletion(self):
        return self._open_job("account") is not None

    async def list_deletion_jobs(self, *, limit=50, offset=0):
        rows = sorted(self.deletion_jobs.values(), key=lambda j: j["_seq"], reverse=True)  # 만든 순서 = 시각 내림차순
        return [dict(j) for j in rows[offset:offset + limit]]

    async def retry_deletion_job(self, job_id):
        job = self.deletion_jobs.get(str(job_id))
        if job is None:
            raise db.NotFoundError(code="P0002")
        if job["status"] == "failed" and job["parent_job_id"] is None:
            job.update(status="pending", next_attempt_at=None, lease_token=None)
        return dict(job)

    def _touch(self, row: dict) -> None:
        """수정 시각 트리거를 흉내 낸다. 값은 항상 이전보다 커진다."""
        now = _now()
        previous = datetime.fromisoformat(row["updated_at"])
        row["updated_at"] = _iso(max(now, previous + timedelta(microseconds=1)))

    async def update_record_status(self, record_id, *, expected_status, status, error_code=None):
        row = self.records.get(str(record_id))
        if row is None:
            raise db.NotFoundError(code="P0002")
        if row["status"] != expected_status:
            raise db.ConflictError()
        row.update(status=status, error_code=error_code if status == "failed" else None)
        self._touch(row)
        return dict(row)

    async def update_record_upload(self, record_id, *, expected_updated_at, status, speakers, error_code=None):
        """infra record_metadata.sql의 `update_record_upload`(#124) 규칙을 흉내 낸다."""
        self.upload_updates.append({"status": status, "speakers": dict(speakers), "error_code": error_code})
        row = self.records.get(str(record_id))
        if row is None or row["status"] == "deleting":
            raise db.NotFoundError(code="P0002")
        if row["status"] != "uploading" or datetime.fromisoformat(row["updated_at"]) != expected_updated_at:
            raise db.ConflictError(code="55000")
        target, provider = row["target_speaker"], row["provider_speaker"]
        if "target_speaker" in speakers:
            target = speakers["target_speaker"]
        if "provider_speaker" in speakers:
            provider = speakers["provider_speaker"]
        if (provider is not None and (target is None or target == provider))                 or (row["kind"] == "audio" and (target is not None or provider is not None)):
            raise db.ValidationError(code="22023")
        row.update(target_speaker=target, provider_speaker=provider, status=status, error_code=error_code)
        self._touch(row)
        return dict(row)

    def _turn(self, turn_id) -> dict:
        row = self.turns.get(str(turn_id))
        if row is None:
            raise db.NotFoundError(code="P0002")
        return row

    @staticmethod
    def _public(row: dict) -> dict:
        return {k: v for k, v in row.items() if not k.startswith("_")}

    # --- 시험 도우미 ---
    def add_old_turn(self, session_id: str, question: str, answer: str | None, *, skipped_numbers: int = 0) -> None:
        """이미 끝난(answer가 있으면 done, 없으면 failed) 턴을 넣는다. turn_no는 모든 대화방이 공유해서 건너뛴다."""
        self._turn_seq += 1 + skipped_numbers
        tid = new_id()
        self.turns[tid] = {
            "id": tid, "session_id": session_id, "user_id": "u-secret", "turn_no": self._turn_seq,
            "input_mode": "text", "question": question, "question_status": "done",
            "answer": answer, "answer_status": "done" if answer else "failed", "tts_status": None,
            "model_name": "test-model", "audio_requested": False, "_fingerprint": ("text", question),
            "stt_attempt": 0, "llm_attempt": 1, "tts_attempt": 0,
            "stt_started_at": None, "llm_started_at": None, "tts_started_at": None,
            "stt_ms": None, "llm_ms": 10, "tts_ms": None, "total_ms": None,
            "finish_reason": "stop" if answer else None, "llm_request_id": None,
            "error_message": None if answer else "llm_failed", "created_at": _iso(_now()),
        }

    def add_session(self) -> str:
        persona_id = str(uuid4())
        self.personas[persona_id] = {"id": persona_id, "name": "엄마", "status": "active"}
        session_id = str(uuid4())
        self.sessions[session_id] = {"id": session_id, "persona_id": persona_id}
        return session_id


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
                            expires_at=_now() + timedelta(hours=2))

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
