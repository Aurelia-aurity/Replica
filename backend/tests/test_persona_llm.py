"""루프백 AI의 실패·응답 검증과 수동 재전송."""

import json
import socket
from http.client import BadStatusLine

import anyio
import httpx
import pytest

from app import db
from app.clients.llm import RemoteLLMClient, get_llm_client
from app.main import app
from tests.fakes import new_id
from tests.test_persona_flow import MARKER, PERSONA_PATH, ai_stub as ai_stub, flow as flow, send


@pytest.mark.parametrize(("status", "code", "app_status", "app_code", "diagnostic", "retry"), [
    (400, "INVALID_REQUEST", 502, "AI_FAILED", "llm_invalid_request", False),
    (401, "SERVICE_UNAUTHENTICATED", 503, "AI_UNAVAILABLE", "llm_service_auth", False),
    (403, "SERVICE_FORBIDDEN", 503, "AI_UNAVAILABLE", "llm_service_auth", False),
    (409, "REQUEST_IN_PROGRESS", 409, "CONFLICT", "llm_in_progress", False),
    (413, "PAYLOAD_TOO_LARGE", 502, "AI_FAILED", "llm_payload_too_large", False),
    (422, "CONTEXT_LIMIT_EXCEEDED", 422, "MESSAGE_TOO_LONG", "llm_context_limit", False),
    (429, "AI_BUSY", 429, "AI_BUSY", "llm_busy", True),
    (500, "INFERENCE_FAILED", 502, "AI_FAILED", "llm_failed", True),
    (503, "MODEL_NOT_READY", 503, "AI_NOT_READY", "llm_not_ready", True),
    (504, "INFERENCE_DEADLINE_EXCEEDED", 504, "AI_TIMEOUT", "llm_deadline", True),
    (502, "UPSTREAM_UNKNOWN", 502, "AI_FAILED", "llm_protocol_error", True),
])
def test_persona_error_mapping_without_second_post(
    flow, ai_stub, caplog, status, code, app_status, app_code, diagnostic, retry,
):
    _, store = flow
    ai_stub.status, ai_stub.code = status, code
    turn_id = new_id()

    response = send(flow, turn_id)

    assert response.status_code == app_status
    error = response.json()["error"]
    assert (error["code"], error["retryable"], error["stage"]) == (app_code, retry, "llm")
    assert store.turns[turn_id]["error_message"] == diagnostic
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH]
    assert MARKER not in caplog.text and MARKER not in response.text
    assert "test-service-token" not in caplog.text and "test-service-token" not in response.text


@pytest.mark.parametrize("corruption", ["id", "profile", "evidence", "duplicate", "context", "blank", "generated", "finish"])
def test_rejects_unrelated_or_invalid_success(flow, ai_stub, corruption):
    _, store = flow
    ai_stub.invalid = corruption
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "AI_FAILED"
    assert store.turns[turn_id]["answer"] is None
    assert store.turns[turn_id]["error_message"] == "llm_protocol_error"
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH]


def test_timeout_before_send_attempts_persona_only_once(flow, ai_stub, monkeypatch):
    _, store = flow
    attempts: list[httpx.Request] = []

    async def wait_before_send(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        # 클라이언트 마감이 제거되면 504 대신 응답이 돌아와 검사가 실패한다.
        with anyio.move_on_after(2):
            await anyio.Event().wait()
        return httpx.Response(502)

    client = RemoteLLMClient(ai_stub.url, 0.1, transport=httpx.MockTransport(wait_before_send))
    monkeypatch.setitem(app.dependency_overrides, get_llm_client, lambda: client)
    turn_id = new_id()
    response = send(flow, turn_id)

    assert response.status_code == 504 and response.json()["error"]["code"] == "AI_TIMEOUT"
    assert store.turns[turn_id]["error_message"] == "llm_timeout"
    assert [attempt.url.path for attempt in attempts] == [PERSONA_PATH]


def test_response_lost_after_full_receipt_and_manual_resend(flow, ai_stub):
    _, store = flow
    ai_stub.invalid = "lost"
    turn_id = new_id()
    response = send(flow, turn_id)

    assert response.status_code == 504 and response.json()["error"]["code"] == "AI_TIMEOUT"
    assert store.turns[turn_id]["error_message"] == "llm_timeout"
    assert ai_stub.body_received.wait(timeout=3)
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH]
    first_request = json.loads(ai_stub.calls[0][1])["request_id"]
    assert store.turns[turn_id]["llm_request_id"] == first_request

    ai_stub.invalid = ""
    ai_stub.body_received.clear()
    repeated = send(flow, turn_id)
    assert repeated.status_code == 200 and repeated.json()["turn_id"] == turn_id
    assert ai_stub.body_received.wait(timeout=3)
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH, PERSONA_PATH]
    assert json.loads(ai_stub.calls[1][1])["request_id"] != first_request
    assert store.turns[turn_id]["llm_attempt"] == 2


def test_lost_persona_response_never_retries_through_baseline(flow, ai_stub):
    _, store = flow
    ai_stub.invalid = "lost"
    turn_id = new_id()
    assert send(flow, turn_id).status_code == 504
    assert ai_stub.body_received.wait(timeout=3)

    store.fault = "not-ready"
    ai_stub.invalid = ""
    repeated = send(flow, turn_id)

    assert repeated.status_code == 409 and repeated.json()["error"]["code"] == "CONFLICT"
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH]
    assert store.turns[turn_id]["llm_attempt"] == 1


@pytest.mark.parametrize(("method", "fault"), [("generate_persona", ""), ("generate", "not-ready")])
def test_unexpected_llm_exception_is_recorded_and_hidden(flow, ai_stub, monkeypatch, caplog, method, fault):
    _, store = flow
    store.fault = fault

    async def broken_generate(self, *args, **kwargs):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(RemoteLLMClient, method, broken_generate)
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert MARKER not in response.text
    assert store.turns[turn_id]["answer_status"] == "failed"
    assert store.turns[turn_id]["error_message"] == "llm_failed"
    assert not ai_stub.calls and MARKER not in caplog.text


@pytest.mark.parametrize(("method", "fault", "path"), [
    ("generate_persona", "", PERSONA_PATH),
    ("generate", "not-ready", "/v1/baseline/generate"),
])
@pytest.mark.parametrize("busy", [True, False], ids=["ai-busy", "unexpected-model-error"])
def test_failure_write_cannot_replace_model_error(flow, ai_stub, monkeypatch, caplog, method, fault, path, busy):
    _, store = flow
    store.fault = fault

    async def broken_failure_write(*args, **kwargs):
        assert kwargs["ok"] is False
        raise RuntimeError(f"failure-write {MARKER}")

    monkeypatch.setattr(store, "finish_persona_chat_turn" if method == "generate_persona" else "finish_chat_stage",
                        broken_failure_write)
    if busy:
        ai_stub.status, ai_stub.code = 429, "AI_BUSY"
    else:
        async def broken_generate(*args, **kwargs):
            raise ValueError(f"model {MARKER}")

        monkeypatch.setattr(RemoteLLMClient, method, broken_generate)

    response = send(flow, new_id())

    error = response.json()["error"]
    assert response.status_code == (429 if busy else 500)
    assert (error["code"], error["retryable"], error["stage"]) == (
        "AI_BUSY" if busy else "INTERNAL_ERROR", busy, "llm",
    )
    assert [call[0] for call in ai_stub.calls] == ([path] if busy else [])
    assert "RuntimeError" in caplog.text
    assert MARKER not in response.text and MARKER not in caplog.text


def test_baseline_success_write_exception_is_hidden(flow, ai_stub, monkeypatch, caplog):
    _, store = flow
    store.fault = "not-ready"

    async def broken_success_write(*args, **kwargs):
        assert kwargs["ok"] is True
        raise RuntimeError(MARKER)

    monkeypatch.setattr(store, "finish_chat_stage", broken_success_write)
    turn_id = new_id()
    response = send(flow, turn_id)

    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert [call[0] for call in ai_stub.calls] == ["/v1/baseline/generate"]
    assert store.turns[turn_id]["answer_status"] == "pending"
    assert MARKER not in response.text and MARKER not in caplog.text


def test_persona_recovery_read_exception_is_hidden_without_overwriting_answer(flow, ai_stub, monkeypatch, caplog):
    _, store = flow
    store.fault = "save-unknown"

    async def broken_recovery_read(turn_id):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(store, "get_turn", broken_recovery_read)
    turn_id = new_id()
    response = send(flow, turn_id)

    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH]
    assert store.turns[turn_id]["answer_status"] == "done"
    assert store.events == ["bind", "check", "save"]
    assert MARKER not in response.text and MARKER not in caplog.text


def test_connection_refusal_is_not_inference_timeout(flow, ai_stub):
    _, store = flow
    turn_id = new_id()
    with socket.socket() as closed_listener:
        closed_listener.bind(("127.0.0.1", 0))
        ai_stub.url = f"http://127.0.0.1:{closed_listener.getsockname()[1]}"
        response = send(flow, turn_id)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "AI_UNAVAILABLE"
    assert store.turns[turn_id]["error_message"] == "llm_unreachable"


@pytest.mark.parametrize(("state", "status", "operations"), [
    ("done", 200, ["write", "read", "read"]),  # 저장 결과 복구 뒤 반환 직전에 턴을 다시 확인한다.
    ("failed", 500, ["write", "read", "fail"]),
    ("pending", 500, ["write", "read"]),
])
def test_persona_save_transport_error_reconciles_same_attempt(
    flow, ai_stub, monkeypatch, caplog, state, status, operations,
):
    _, store = flow
    finish = store.finish_persona_chat_turn
    read_turn = store.get_turn
    observed: list[str] = []

    async def finish_with_lost_ack(turn_id, *, request_id, attempt, ok, **kwargs):
        observed.append("write" if ok else "fail")
        if not ok:
            return await finish(turn_id, request_id=request_id, attempt=attempt, ok=False, **kwargs)
        if state == "done":
            await finish(turn_id, request_id=request_id, attempt=attempt, ok=True, **kwargs)
        elif state == "failed":
            # 다른 실행 주체가 이미 같은 시도를 닫아 늦은 성공을 거절한다.
            await finish(turn_id, request_id=request_id, attempt=attempt, ok=False, error_code="llm_timeout")
        if state == "failed":
            raise db.DatabaseUnavailableError(outcome_unknown=True) from None
        raise BadStatusLine(MARKER)

    async def observe_read(turn_id):
        observed.append("read")
        return await read_turn(turn_id)

    monkeypatch.setattr(store, "finish_persona_chat_turn", finish_with_lost_ack)
    monkeypatch.setattr(store, "get_turn", observe_read)
    turn_id = new_id()
    response = send(flow, turn_id)

    assert response.status_code == status
    assert observed == operations
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH]
    assert store.turns[turn_id]["answer_status"] == state
    if state == "done":
        assert response.json()["answer"] == store.turns[turn_id]["answer"]
    else:
        error = response.json()["error"]
        assert (error["code"], error["retryable"], error["stage"]) == ("INTERNAL_ERROR", False, "llm")
    assert MARKER not in response.text and MARKER not in caplog.text
