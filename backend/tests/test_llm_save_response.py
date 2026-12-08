"""빈 완료 RPC 응답을 실제 저장소 어댑터에서 판독하고 대화 응답을 확인한다."""

import json

import pytest

from app import db
from app.clients.tts import get_tts_client
from app.db.transport import Response
from app.main import app
from tests.fakes import FakeTTS, new_id
from tests.test_chat_error_boundary import _send_turn
from tests.test_db import FakeTransport, SETTINGS
from tests.test_persona_flow import BASELINE_PATH, MARKER, PERSONA_PATH, ai_stub as ai_stub, flow as flow, send


@pytest.mark.parametrize(("persona", "mode"), [(True, "voice"), (False, "text")], ids=["persona-voice", "baseline-text"])
@pytest.mark.parametrize("recovered", [False, True], ids=["direct", "recovered"])
@pytest.mark.parametrize("mismatch", ["turn", "request", "attempt", "status", "other-failed", "none"])
def test_save_receipt_only_accepts_requested_done_attempt(flow, ai_stub, monkeypatch, persona, mode, recovered, mismatch):
    _, store = flow
    if not persona:
        store.fault = "not-ready"
    store.add_old_turn(store.session_id, "별도 질문", "별도 턴의 합성 답변")
    (other_id,) = store.turns
    other = store.turns[other_id].copy()
    turn_id = new_id()
    tts = FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    method = "finish_persona_chat_turn" if persona else "finish_chat_stage"
    finish = getattr(store, method)
    returned: list[db.Row] = []
    llm_writes: list[bool] = []

    async def save(tid, *args, **kwargs):
        if not persona and args[0] != "llm":
            return await finish(tid, *args, **kwargs)
        llm_writes.append(kwargs["ok"])
        result = await finish(tid, *args, **kwargs)
        if not kwargs["ok"]:
            return result
        changes = {
            "turn": {"id": other_id, "answer": other["answer"]},
            "request": {"llm_request_id": new_id()},
            "attempt": {"llm_attempt": result["llm_attempt"] + 1},
            "status": {"answer_status": "pending"},
            "other-failed": {"id": other_id, "answer_status": "failed", "answer": None},
            "none": {},
        }
        returned.append({**result, **changes[mismatch]})
        if recovered:
            raise db.DatabaseUnavailableError(outcome_unknown=True)
        return returned[0]

    read_turn = store.get_turn

    async def recover(tid):
        if recovered and str(tid) == turn_id and returned:
            return returned.pop()
        return await read_turn(tid)

    monkeypatch.setattr(store, method, save)
    monkeypatch.setattr(store, "get_turn", recover)
    response = _send_turn(mode, flow, turn_id)

    row = store.turns[turn_id]
    assert row["user_id"] == other["user_id"] and row["answer_status"] == "done"
    assert store.turns[other_id] == other
    assert llm_writes == [True]
    [(path, raw, *_)] = ai_stub.calls
    assert path == (PERSONA_PATH if persona else BASELINE_PATH)
    assert json.loads(raw)["request_id"] == row["llm_request_id"]
    assert other["answer"] not in response.text
    if mismatch == "none":
        assert response.status_code == 200
        assert (response.json()["turn_id"], response.json()["answer"]) == (turn_id, row["answer"])
        assert tts.calls == ([row["answer"]] if mode == "voice" else [])
    else:
        assert response.status_code == 500, (response.json(), tts.calls)
        error = response.json()["error"]
        assert (error["code"], error["stage"], error["retryable"]) == ("INTERNAL_ERROR", "llm", False)
        assert not tts.calls


@pytest.mark.parametrize("route", ["text", "voice", "playback"])
def test_reuse_rejects_another_turn_owned_by_same_user(flow, ai_stub, monkeypatch, route):
    client, store = flow
    store.add_old_turn(store.session_id, "별도 질문", "별도 턴의 합성 답변")
    (other_id,) = store.turns
    turn_id = new_id()
    assert _send_turn("voice" if route == "voice" else "text", flow, turn_id).status_code == 200
    assert store.turns[other_id]["user_id"] == store.turns[turn_id]["user_id"]
    tts = FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    read_turn = store.get_turn

    async def wrong_turn(*args, **kwargs):
        return await read_turn(other_id)

    if route == "playback":
        monkeypatch.setattr(store, "get_turn", wrong_turn)
        response = client.post(f"/chat/turns/{turn_id}/tts")
    else:
        monkeypatch.setattr(store, "create_chat_turn", wrong_turn)
        response = _send_turn(route, flow, turn_id)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "별도 턴의 합성 답변" not in response.text
    assert [path for path, *_ in ai_stub.calls] == [PERSONA_PATH]
    assert not tts.calls


@pytest.mark.parametrize("persona", [True, False], ids=["persona", "baseline"])
@pytest.mark.parametrize("corruption", ["missing", "invalid", "recovered-invalid"])
def test_malformed_saved_answer_is_safe(flow, ai_stub, monkeypatch, caplog, persona, corruption):
    _, store = flow
    if not persona:
        store.fault = "not-ready"
    method = "finish_persona_chat_turn" if persona else "finish_chat_stage"
    finish = getattr(store, method)

    async def malformed_save(*args, **kwargs):
        saved = await finish(*args, **kwargs)
        if corruption == "missing":
            del saved["finish_reason"]
        elif corruption == "recovered-invalid":
            store.turns[saved["id"]]["finish_reason"] = MARKER
            raise db.DatabaseUnavailableError(outcome_unknown=True)
        else:
            saved["finish_reason"] = MARKER
        return saved

    monkeypatch.setattr(store, method, malformed_save)
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH if persona else BASELINE_PATH]
    assert store.turns[turn_id]["answer_status"] == "done"
    assert MARKER not in response.text and MARKER not in caplog.text


@pytest.mark.parametrize("persona", [True, False], ids=["persona", "baseline"])
@pytest.mark.parametrize(("state", "status"), [("done", 200), ("pending", 500), ("missing", 500)])
def test_empty_success_write_recovers_only_same_saved_attempt(
    flow, ai_stub, monkeypatch, caplog, persona, state, status,
):
    _, store = flow
    if not persona:
        store.fault = "not-ready"
    transport = FakeTransport()
    database = db.Database(SETTINGS, transport=transport)
    rpc = "finish_persona_chat_turn_with_evidence" if persona else "finish_chat_stage_v2"
    transport.responses[("POST", f"/rest/v1/rpc/{rpc}")] = [Response(200, [])]
    method = "finish_persona_chat_turn" if persona else "finish_chat_stage"
    finish = getattr(store, method)
    read_turn = store.get_turn
    writes: list[bool] = []

    async def save(turn_id, *args, **kwargs):
        writes.append(kwargs["ok"])
        if not kwargs["ok"]:
            return await finish(turn_id, *args, **kwargs)
        if state == "done":
            await finish(turn_id, *args, **kwargs)
        user = await database.for_user("token-a")
        return await getattr(user, method)(turn_id, *args, **kwargs)

    async def recover(turn_id):
        if state == "missing":
            transport.responses[("GET", "/rest/v1/chat_turns")] = [Response(200, [])]
            user = await database.for_user("token-a")
            return await user.get_turn(turn_id)
        return await read_turn(turn_id)

    monkeypatch.setattr(store, method, save)
    monkeypatch.setattr(store, "get_turn", recover)
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == status
    assert writes == [True]
    [(path, raw, *_)] = ai_stub.calls
    assert path == (PERSONA_PATH if persona else BASELINE_PATH)
    assert json.loads(raw)["request_id"] == store.turns[turn_id]["llm_request_id"]
    assert store.turns[turn_id]["answer_status"] == ("done" if state == "done" else "pending")
    if state == "done":
        assert response.json()["answer"] == store.turns[turn_id]["answer"]
        if persona:
            stored = store.turns[turn_id]["evidence"]
            assert response.json()["evidence"] == {**stored, "items": [
                {key: value for key, value in item.items() if key != "record_id"} for item in stored["items"]
            ]}
    else:
        assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert MARKER not in response.text and MARKER not in caplog.text


@pytest.mark.anyio
async def test_explicit_p0002_remains_definite_rejection():
    transport = FakeTransport()
    transport.responses[("POST", "/rest/v1/rpc/finish_persona_chat_turn")] = [
        Response(404, {"code": "P0002", "message": MARKER}),
    ]
    user = await db.Database(SETTINGS, transport=transport).for_user("token-a")
    with pytest.raises(db.NotFoundError) as rejected:
        await user.finish_persona_chat_turn(new_id(), request_id=new_id(), attempt=1, ok=True, text="합성 답변")
    assert rejected.value.code == "P0002" and not rejected.value.outcome_unknown
    assert MARKER not in str(rejected.value)
