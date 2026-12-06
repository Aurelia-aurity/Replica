"""합성 DB와 루프백 AI로 텍스트·음성 개인화 요청을 검증한다."""

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app import db
from app.clients.llm import RemoteLLMClient, get_llm_client
from app.clients.stt import get_stt_client
from app.clients.tts import get_tts_client
from app.core.auth import get_user_db
from app.main import app
from app.services import persona_readiness
from app.services.query_encoder import QueryEmbedding
from tests.fakes import FakeSTT, FakeTTS, FakeUserDB, new_id
from tests.test_chat_voice import AUDIO

ANSWER = "합성 답변"
MARKER = "private-marker@example.test"
FAKE_USER_TOKEN = "synthetic-user-bearer-for-persona-test"
PERSONA_PATH = "/v1/persona/generate"
BASELINE_PATH = "/v1/baseline/generate"


@dataclass(frozen=True, slots=True)
class FakeEncoder:
    async def encode(self, question: str) -> QueryEmbedding:
        return QueryEmbedding("local-test", "fake-r1", (0.3, 0.4))


class PersonaDB(FakeUserDB):
    def __init__(self) -> None:
        super().__init__()
        self.session_id = self.add_session()
        self.persona_id = self.sessions[self.session_id]["persona_id"]
        self.persona = self.personas[self.persona_id]
        self.snapshot = new_id()
        self.profile = {
            "id": new_id(), "version": 2, "source_revision": 0, "source_snapshot_id": self.snapshot,
            "content": {
                "schema_version": 1, "speech_style": {
                    "tone": [MARKER, "second@example.test"], "address_terms": [],
                    "sentence_endings": [], "frequent_expressions": [],
                },
                "conversation_habits": [], "limitations": [],
            },
        }
        self.context = {
            "source_stamp": self.persona["source_stamp"], "source_revision": 0,
            "source_snapshot_id": self.snapshot, "index_build_id": new_id(), "profile": self.profile,
            "evidence": [{"chunk_id": new_id(), "record_id": new_id(), "text_version_id": new_id(),
                          "speaker_role": "persona", "content": MARKER, "speaker": "보내면 안 되는 메타데이터"}],
        }
        self.fault = ""
        self.record_lookups: list[str] = []
        self.record_status = "ready"
        self.record_name = "합성 기록.txt"
        self.events: list[str] = []
        self.binding: tuple[str, int, str] | None = None

    async def get_current_style_profile(self, persona_id: UUID | str) -> dict | None:
        assert str(persona_id) == self.persona_id
        if self.fault == "permission":
            raise db.PermissionDeniedError(code="42501")
        return None if self.fault == "not-ready" else self.profile

    async def get_record(self, record_id: str | UUID) -> dict:
        self.record_lookups.append(str(record_id))
        if self.record_status == "missing":
            raise db.NotFoundError()
        return {"persona_id": self.persona_id, "status": self.record_status,
                "original_name": self.record_name, "created_at": "2026-10-06T00:00:00+00:00"}

    async def read_persona_context(self, persona_id: str, **query: str | int | float | tuple[float, ...]) -> dict:
        assert persona_id == self.persona_id
        assert query == {"embedding_model": "local-test", "embedding_revision": "fake-r1",
                         "query_embedding": (0.3, 0.4), "limit": 10, "min_similarity": 0.5}
        if self.fault == "read-conflict":
            raise db.ConflictError(code="55000")
        if self.fault == "encoder-mismatch":
            raise db.ValidationError(code="22023")
        return self.context

    async def bind_persona_chat_turn(self, turn_id, *, request_id, snapshot_id, build_id, profile_id):
        assert (snapshot_id, build_id, profile_id) == (self.snapshot, self.context["index_build_id"], self.profile["id"])
        turn = self.turns[str(turn_id)]
        turn["persona_bound_attempt"] = turn["llm_attempt"]
        self.binding = (str(turn_id), turn["llm_attempt"], str(request_id))
        self.events.append("bind")
        return {"turn_id": str(turn_id), "request_id": str(request_id), "attempt": turn["llm_attempt"]}

    async def check_persona_chat_turn(self, turn_id: str, *, request_id: UUID, attempt: int) -> bool:
        if self.binding != (str(turn_id), attempt, str(request_id)) or self.fault == "check-stale":
            raise db.ConflictError(code="55000")
        self.events.append("check")
        return True

    async def finish_persona_chat_turn(self, turn_id, *, request_id, attempt, ok, **kwargs):
        if self.binding != (str(turn_id), attempt, str(request_id)) or ok and self.fault == "finish-stale":
            raise db.ConflictError(code="55000")
        if ok and self.fault == "superseded":
            self.turns[str(turn_id)].update(
                llm_attempt=attempt + 1, llm_request_id=new_id(), answer_status="done", answer="새 시도의 답변",
            )
        evidence = kwargs.pop("evidence", None)
        result = await self.finish_chat_stage(turn_id, "llm", request_id=request_id, attempt=attempt, ok=ok, **kwargs)
        if evidence is not None:
            self.turns[str(turn_id)]["evidence"] = result["evidence"] = evidence.model_dump(mode="json")
        self.events.append("save" if ok else "fail")
        if ok and self.fault == "save-unknown":
            raise db.DatabaseUnavailableError(outcome_unknown=True)
        return result


@dataclass(slots=True)
class Stub:
    url: str = ""
    calls: list[tuple[str, bytes, str | None, str | None]] = field(default_factory=list)
    received_headers: list[tuple[tuple[str, str], ...]] = field(default_factory=list)
    status: int = 200
    code: str = ""
    invalid: str = ""
    wire_marker: str | None = None
    body_received: Event = field(default_factory=Event)
    cite: bool = True


@pytest.fixture
def ai_stub() -> Iterator[Stub]:
    stub = Stub()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            size = int(self.headers["Content-Length"])
            raw = self.rfile.read(size)
            if len(raw) != size:
                return
            stub.received_headers.append(tuple(self.headers.items()))
            stub.calls.append((self.path, raw, self.headers.get("Authorization"), self.headers.get("Content-Type")))
            stub.body_received.set()
            body = json.loads(raw)
            if stub.invalid == "lost":
                self.close_connection = True
                return
            reply = {"request_id": body["request_id"], "message": ANSWER, "finish_reason": "length",
                     "ai_generated": True, "context": {"used_history_turns": len(body["history"]), "dropped_history_turns": 0}}
            if self.path == PERSONA_PATH:
                reply["applied_profile"] = {key: body["style_profile"][key] for key in ("id", "version", "source_revision")}
                reply["evidence_used"] = [x["chunk_id"] for x in body["evidence"][:1]] if stub.cite else []
                reply["model_name"] = "different-model"
            match stub.invalid:
                case "id":
                    reply["request_id"] = new_id()
                case "profile":
                    reply["applied_profile"]["version"] += 1
                case "evidence":
                    reply["evidence_used"] = [new_id()]
                case "duplicate":
                    reply["evidence_used"] *= 2
                case "context":
                    reply["context"]["dropped_history_turns"] = 1
                case "blank":
                    reply["message"] = "  "
                case "generated":
                    reply["ai_generated"] = False
                case "finish":
                    reply["finish_reason"] = "unknown"
            output = reply if stub.status == 200 else {
                "request_id": body["request_id"], "error": {"code": stub.code, "message": MARKER},
            }
            self.send_response(stub.status, stub.wire_marker)
            if stub.wire_marker:
                self.send_header("X-Synthetic-Reply", f"{stub.wire_marker} {self.headers.get('Authorization')}")
            self.end_headers()
            try:
                self.wfile.write(json.dumps(output, ensure_ascii=False).encode())
            except (BrokenPipeError, ConnectionResetError):
                return  # 대기 제한 검증에서는 AI 후속 응답을 받을 클라이언트가 없다.

        def log_message(self, *args: str) -> None:
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        stub.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield stub
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def flow(ai_stub: Stub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Iterator[tuple[TestClient, PersonaDB]]:
    caplog.set_level(logging.DEBUG)
    user_db = PersonaDB()
    monkeypatch.setattr(persona_readiness, "get_query_encoder", FakeEncoder)
    monkeypatch.setitem(app.dependency_overrides, get_user_db, lambda: user_db)
    monkeypatch.setitem(app.dependency_overrides, get_llm_client, lambda: RemoteLLMClient(
        ai_stub.url, 15, token="test-service-token", model_name="configured-model",
    ))
    monkeypatch.setitem(app.dependency_overrides, get_stt_client, lambda: FakeSTT(MARKER))
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: FakeTTS())
    with TestClient(app) as client:
        yield client, user_db


def send(flow: tuple[TestClient, PersonaDB], turn_id: str, message: str = MARKER):
    client, user_db = flow
    return client.post("/chat/text", headers={"Authorization": f"Bearer {FAKE_USER_TOKEN}"},
                       json={"session_id": user_db.session_id, "turn_id": turn_id, "message": message})


def test_masked_persona_post_and_completed_turn_reuse(flow, ai_stub, caplog):
    _, store = flow
    store.add_old_turn(store.session_id, MARKER, MARKER)
    first = send(flow, turn_id := new_id())
    repeated = send(flow, turn_id)

    assert first.status_code == repeated.status_code == 200
    assert first.json()["answer"] == repeated.json()["answer"] == ANSWER
    assert first.json()["model_name"] == "configured-model" and first.json()["finish_reason"] == "length"
    assert store.events == ["bind", "check", "save"]
    [(path, raw, token, content_type)] = ai_stub.calls
    assert (path, token, content_type) == (PERSONA_PATH, "Bearer test-service-token", "application/json")
    assert "test-service-token" not in caplog.text
    assert "test-service-token" not in first.text and "test-service-token" not in repeated.text
    assert FAKE_USER_TOKEN not in raw.decode() and FAKE_USER_TOKEN not in str(ai_stub.received_headers)
    outgoing = json.loads(raw)
    assert outgoing["persona_id"] == store.persona_id and outgoing["request_id"] == store.turns[turn_id]["llm_request_id"]
    assert outgoing["persona"] == {"display_name": "엄마", "provider_address": None}
    assert outgoing["history"] == [{"user": "[이메일]", "assistant": "[이메일]"}]
    assert outgoing["message"] == outgoing["evidence"][0]["content"] == "[이메일]"
    assert outgoing["style_profile"]["content"]["speech_style"]["tone"] == ["[이메일]"]
    assert set(outgoing["evidence"][0]) == {"chunk_id", "record_id", "text_version_id", "speaker_role", "content"}
    assert not {"source_stamp", "index_build_id"} & outgoing.keys()
    assert all(marker not in raw.decode() and marker not in caplog.text for marker in (MARKER, "second@example.test"))
    assert "AI 모델 이름이 설정과 다릅니다" in caplog.text and "different-model" not in caplog.text


def test_voice_uses_same_persona_path(flow, ai_stub):
    client, store = flow
    response = client.post("/chat/voice", files={"file": ("a.m4a", AUDIO, "audio/mp4")},
                           data={"session_id": store.session_id, "turn_id": new_id()})
    assert response.status_code == 200, response.text
    assert response.json()["tts_status"] == "ready" and response.json()["answer"] == ANSWER
    assert response.json()["transcript"] == MARKER
    assert response.json()["evidence"] == {
        "status": "available", "items": [
            {"file_name": "합성 기록.txt", "date": "2026-10-06", "excerpt": "[이메일]"}],
    }
    assert [path for path, *_ in ai_stub.calls] == [PERSONA_PATH]
    assert json.loads(ai_stub.calls[0][1])["message"] == "[이메일]"


@pytest.mark.parametrize("cite", [True, False])
def test_persona_evidence_survives_text_retry_and_history(flow, ai_stub, cite):
    client, store = flow
    ai_stub.cite = cite
    cited = store.context["evidence"][0]
    store.context["evidence"].append({**cited, "chunk_id": new_id(), "record_id": new_id(),
                                      "content": "인용되지 않은 근거"})
    initial = send(flow, turn_id := new_id())
    repeated = send(flow, turn_id)
    history = client.get(f"/sessions/{store.session_id}/turns")
    assert initial.status_code == repeated.status_code == history.status_code == 200
    expected = ({"status": "available", "items": [
        {"file_name": "합성 기록.txt", "date": "2026-10-06", "excerpt": "[이메일]"}]}
        if cite else {"status": "none", "items": []})
    assert initial.json()["evidence"] == repeated.json()["evidence"] == expected
    assert next(row for row in history.json()["items"] if row["turn_id"] == turn_id)["evidence"] == expected
    assert store.record_lookups == ([cited["record_id"]] * 2 if cite else [])
    assert len(ai_stub.calls) == 1


@pytest.mark.parametrize("status", ["deleting", "missing"])
def test_history_omits_saved_excerpt_when_cited_record_is_unavailable(flow, ai_stub, status):
    client, store = flow
    turn_id = new_id()
    assert send(flow, turn_id).json()["evidence"]["status"] == "available"
    store.record_status = status

    history = client.get(f"/sessions/{store.session_id}/turns")

    assert history.status_code == 200
    assert next(row for row in history.json()["items"] if row["turn_id"] == turn_id)["evidence"] == {
        "status": "none", "items": [],
    }


def test_personal_identifiers_masked_in_first_reply_saved_evidence_and_history(flow, ai_stub):
    client, store = flow
    identifiers = "receipt＠example.invalid 010-0000-0001"
    store.record_name = f"{identifiers} 기록.txt"
    cited = store.context["evidence"][0]
    cited["content"] = f"{identifiers} 합성 발화"
    turn_id = new_id()

    initial = send(flow, turn_id)
    history = client.get(f"/sessions/{store.session_id}/turns")

    assert initial.status_code == history.status_code == 200
    expected = {"file_name": "[이메일] [전화번호] 기록.txt", "date": "2026-10-06", "excerpt": "[이메일] [전화번호] 합성 발화"}
    assert initial.json()["evidence"]["items"] == [expected]
    assert store.turns[turn_id]["evidence"]["items"] == [{**expected, "record_id": cited["record_id"]}]
    assert next(row for row in history.json()["items"] if row["turn_id"] == turn_id)["evidence"]["items"] == [expected]


@pytest.mark.parametrize(("field", "updated"), [("provider_address", None), ("display_name", "새 이름")])
def test_persona_identity_change_during_final_check_blocks_post(flow, ai_stub, monkeypatch, field, updated):
    _, store = flow
    store.persona.update(provider_address="기존 호칭", display_name="기존 이름")
    check = store.check_persona_chat_turn

    async def check_then_edit(*args, **kwargs):
        result = await check(*args, **kwargs)
        store.persona[field] = updated
        return result

    monkeypatch.setattr(store, "check_persona_chat_turn", check_then_edit)
    response = send(flow, new_id())
    assert response.status_code == 409 and response.json()["error"]["code"] == "CONFLICT"
    assert not ai_stub.calls
