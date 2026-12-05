"""저장 답변과 이력은 확인된 행에서만 소비한다."""

import json

import pytest

from app import db
from app.clients.tts import get_tts_client
from app.db.transport import Response
from app.main import app
from tests.fakes import FakeTTS, new_id
from tests.test_chat_error_boundary import _send_turn
from tests.test_db import SETTINGS, U1, FakeTransport
from tests.test_persona_flow import BASELINE_PATH, ai_stub as ai_stub, flow as flow, send


@pytest.mark.parametrize(("route", "boundary"), [
    ("claim", "retry"), ("playback", "retry"), ("voice", "retry"),
    ("playback", "return"), ("voice", "return"), ("claim", "after-timing"),
    ("playback", "unchanged"),
])
def test_tts_checks_incarnation_at_retry_and_audio_return(flow, ai_stub, monkeypatch, route, boundary):
    client, store = flow
    turn_id = new_id()
    if route == "voice":
        assert _send_turn("voice", flow, turn_id).status_code == 200
    else:
        assert send(flow, turn_id).status_code == 200
        if route == "playback":
            assert client.post(f"/chat/turns/{turn_id}/tts").status_code == 200
    initial = store.turns[turn_id].copy()
    tts = FakeTTS(RuntimeError("합성 실패"), (b"RIFFok", "wav")) if boundary in {"retry", "unchanged"} else FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    synthesize = tts.synthesize
    record_total = store.record_turn_total_ms
    baseline_calls = len(store.calls)

    async def replace_turn():
        del store.turns[turn_id]
        await store.create_chat_turn(store.session_id, turn_id, input_mode="text", question="새 합성 질문")

    async def synthesize_then_replace(text):
        if len(tts.calls) == 0 and boundary in {"retry", "return"}:
            await replace_turn()
        return await synthesize(text)

    async def record_then_replace(*args, **kwargs):
        result = await record_total(*args, **kwargs)
        await replace_turn()
        return result

    monkeypatch.setattr(tts, "synthesize", synthesize_then_replace)
    if boundary == "after-timing":
        monkeypatch.setattr(store, "record_turn_total_ms", record_then_replace)
    response = (_send_turn("voice", flow, turn_id) if route == "voice"
                else client.post(f"/chat/turns/{turn_id}/tts"))

    assert len(ai_stub.calls) == 1
    if boundary == "unchanged":
        assert response.status_code == 200 and response.json()["audio_base64"]
        assert tts.calls == [initial["answer"], initial["answer"]]
        assert store.turns[turn_id] == initial and store.calls[baseline_calls:] == []
        return
    assert response.status_code == 500, (response.status_code, tts.calls)
    assert "audio_base64" not in response.json()
    assert tts.calls == [initial["answer"]]
    assert store.turns[turn_id]["turn_no"] != initial["turn_no"]
    assert store.turns[turn_id]["total_ms"] is None
    if route != "claim":
        assert store.calls[baseline_calls:] == []
    elif boundary == "retry":
        assert store.calls[baseline_calls:] == [("start", "tts")]


@pytest.mark.parametrize("boundary", ["claim", "synthesis", "timing"])
def test_playback_stops_when_turn_incarnation_changes(flow, ai_stub, monkeypatch, boundary):
    client, store = flow
    tts = FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    store.add_old_turn(store.session_id, "합성 질문", "기존 합성 답변")
    (turn_id,) = store.turns
    original_number = store.turns[turn_id]["turn_no"]
    start, finish, synthesize = store.start_chat_stage, store.finish_chat_stage, tts.synthesize
    boundary_calls: list[int] = []

    async def replace_turn():
        del store.turns[turn_id]
        await store.create_chat_turn(store.session_id, turn_id, input_mode="text", question="새 합성 질문")
        request_id = new_id()
        await start(turn_id, "llm", model_name="synthetic", request_id=request_id)
        await finish(turn_id, "llm", attempt=1, ok=True, text="새 합성 답변", elapsed_ms=1,
                     request_id=request_id, finish_reason="stop")
        if boundary != "claim":
            await start(turn_id, "tts")
            if boundary == "timing":
                await finish(turn_id, "tts", attempt=1, ok=True, elapsed_ms=1)
            boundary_calls.append(len(store.calls))

    async def start_tts(*args, **kwargs):
        if boundary == "claim":
            await replace_turn()
            # 비정상 시작 응답을 주입해 어댑터 이후의 방어도 검증한다.
            row = await start(*args)
            boundary_calls.append(len(store.calls))
            return row
        return await start(*args, **kwargs)

    async def synthesize_tts(text):
        result = await synthesize(text)
        if boundary == "synthesis":
            await replace_turn()
        return result

    async def finish_tts(*args, **kwargs):
        row = await finish(*args, **kwargs)
        if boundary == "timing":
            await replace_turn()
        return row

    monkeypatch.setattr(store, "start_chat_stage", start_tts)
    monkeypatch.setattr(tts, "synthesize", synthesize_tts)
    monkeypatch.setattr(store, "finish_chat_stage", finish_tts)
    response = client.post(f"/chat/turns/{turn_id}/tts")

    assert response.status_code == 500, (response.status_code, tts.calls, store.calls)
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    (cut,) = boundary_calls
    assert store.calls[cut:] == []
    assert tts.calls == ([] if boundary == "claim" else ["기존 합성 답변"])
    saved = store.turns[turn_id]
    assert saved["turn_no"] != original_number and saved["answer"] == "새 합성 답변"
    assert saved["total_ms"] is None and not ai_stub.calls


@pytest.mark.parametrize("variation", [
    "anchor-id", "anchor-session", "anchor-incarnation", "session", "question-status", "answer-status",
    "boundary", "order", "valid",
])
def test_history_adapter_checks_provenance_before_route_claim(flow, ai_stub, monkeypatch, variation):
    _, store = flow
    store.fault = "not-ready"
    turn_id, other_id, other_session = new_id(), new_id(), new_id()
    store.add_old_turn(store.session_id, "기준 질문", "기준 답변", skipped_numbers=7)
    anchor = {"id": turn_id, "user_id": U1, "session_id": store.session_id, "turn_no": 9}
    newest = {"id": new_id(), "user_id": U1, "session_id": store.session_id, "turn_no": 7,
              "question_status": "done", "answer_status": "done", "question": "최근 질문", "answer": "최근 답변"}
    older = {**newest, "id": new_id(), "turn_no": 2, "question": "이전 질문", "answer": "이전 답변"}
    match variation:
        case "anchor-id":
            anchor["id"] = other_id
        case "anchor-session":
            anchor["session_id"] = other_session
        case "anchor-incarnation":
            anchor["turn_no"] = 11
            newest["turn_no"] = 10
        case "session":
            newest["session_id"] = other_session
        case "question-status":
            newest["question_status"] = "pending"
        case "answer-status":
            newest["answer_status"] = "pending"
        case "boundary":
            newest["turn_no"] = 9
        case "order":
            older["turn_no"] = 8
    transport = FakeTransport()
    transport.responses["GET", "/rest/v1/chat_turns"] = [Response(200, [anchor]), Response(200, [newest, older])]
    database = db.Database(SETTINGS, transport=transport)

    async def real_history_adapter(*args, **kwargs):
        user = await database.for_user("token-a")
        return await user.get_recent_history(*args, **kwargs)

    monkeypatch.setattr(store, "get_recent_history", real_history_adapter)
    response = send(flow, turn_id)

    if variation == "valid":
        assert response.status_code == 200
        [(path, raw, *_)] = ai_stub.calls
        assert path == BASELINE_PATH
        assert json.loads(raw)["history"] == [
            {"user": "이전 질문", "assistant": "이전 답변"}, {"user": "최근 질문", "assistant": "최근 답변"},
        ]
        assert transport.calls[-1]["headers"]["Authorization"] == "Bearer token-a"
        assert transport.calls[-1]["params"]["turn_no"] == "lt.9"
    else:
        assert response.status_code == (404 if variation == "anchor-session" else 500)
        assert not ai_stub.calls and not store.calls
        assert store.turns[turn_id]["llm_attempt"] == 0
        if variation == "anchor-incarnation":
            assert len([call for call in transport.calls if call["path"] == "/rest/v1/chat_turns"]) == 1
