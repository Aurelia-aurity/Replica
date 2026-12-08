"""현재 턴의 실행권·완료 행만 실제 대화 라우트가 사용해야 한다."""

import json

import pytest

from app.clients.stt import get_stt_client
from app.clients.tts import get_tts_client
from app.main import app
from tests.fakes import FakeSTT, FakeTTS, new_id
from tests.test_chat_error_boundary import _send_turn
from tests.test_persona_flow import BASELINE_PATH, PERSONA_PATH, ai_stub as ai_stub, flow as flow, send


@pytest.mark.parametrize(("site", "field"), [
    ("retrieve", "session_id"),
    ("stt-claim", "id"), ("stt-claim", "stt_attempt"), ("stt-claim", "question_status"),
    ("stt-done", "id"), ("stt-done", "session_id"), ("stt-done", "stt_attempt"), ("stt-done", "question_status"),
    ("llm-claim", "id"), ("llm-claim", "session_id"), ("llm-claim", "llm_request_id"),
    ("llm-claim", "llm_attempt"), ("llm-claim", "answer_status"), ("llm-claim", "persona_bound_attempt"),
    ("llm-claim", "invalid-number"),
    ("tts-claim", "id"), ("tts-claim", "tts_attempt"), ("tts-claim", "tts_status"),
    ("tts-done", "id"), ("tts-done", "tts_attempt"), ("tts-done", "tts_status"),
    ("normal", None),
])
@pytest.mark.parametrize("persona", [True, False], ids=["persona", "baseline"])
def test_voice_checks_stage_rows_before_the_next_side_effect(flow, ai_stub, monkeypatch, persona, site, field):
    _, store = flow
    if not persona:
        store.fault = "not-ready"
    other_session = store.add_session()
    other_question = "다른 방의 합성 질문"
    store.add_old_turn(other_session, other_question, "다른 방의 합성 답변")
    (other_id,) = store.turns
    other = store.turns[other_id]
    turn_id = new_id()
    own_question = "이번 음성의 합성 질문"
    stt, tts = FakeSTT(own_question), FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_stt_client, lambda: stt)
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    create, start, finish = store.create_chat_turn, store.start_chat_stage, store.finish_chat_stage
    cut: list[int] = []

    def corrupt(row):
        cut.append(len(store.calls))
        match field:
            case "id":
                return other.copy() if site == "stt-done" else {**row, "id": other_id}
            case "session_id":
                return {**row, field: other_session}
            case "stt_attempt" | "llm_attempt" | "tts_attempt":
                return {**row, field: row[field] - 1 if site.endswith("-claim") else row[field] + 1}
            case "invalid-number":
                return {**row, "llm_attempt": True}
            case "question_status" | "answer_status" | "tts_status":
                return {**row, field: "failed"}
            case "llm_request_id":
                return {**row, field: new_id()}
            case "persona_bound_attempt":
                return {key: value for key, value in row.items() if key != field}
            case _:
                raise AssertionError(field)

    async def retrieve(*args, **kwargs):
        row = await create(*args, **kwargs)
        return corrupt(row) if site == "retrieve" else row

    async def claim(tid, stage, **kwargs):
        row = await start(tid, stage, **kwargs)
        return corrupt(row) if site == f"{stage}-claim" else row

    async def save(tid, stage, *, ok, **kwargs):
        row = await finish(tid, stage, ok=ok, **kwargs)
        return corrupt(row) if ok and site == f"{stage}-done" else row

    monkeypatch.setattr(store, "create_chat_turn", retrieve)
    monkeypatch.setattr(store, "start_chat_stage", claim)
    monkeypatch.setattr(store, "finish_chat_stage", save)
    response = _send_turn("voice", flow, turn_id)

    if site == "normal":
        assert response.status_code == 200 and response.json()["transcript"] == own_question
        [(path, raw, *_)] = ai_stub.calls
        assert path == (PERSONA_PATH if persona else BASELINE_PATH)
        assert json.loads(raw)["message"] == own_question
        assert tts.calls == [response.json()["answer"]]
        assert [call for call in store.calls if call[0] == "total"] == [("total", "tts")]
        return

    assert response.status_code == 500, (response.status_code, len(ai_stub.calls), len(tts.calls))
    error = response.json()["error"]
    assert (error["code"], error["retryable"], error["turn_id"]) == ("INTERNAL_ERROR", False, turn_id)
    assert other_question not in response.text
    (end,) = cut
    assert store.calls[end:] == []
    assert len(stt.calls) == (0 if site in {"retrieve", "stt-claim"} else 1)
    assert len(ai_stub.calls) == (1 if site in {"tts-claim", "tts-done"} else 0)
    assert len(tts.calls) == (1 if site == "tts-done" else 0)
    if site == "stt-done":
        assert store.turns[turn_id]["question"] == own_question
    if site == "llm-claim":
        assert store.binding is None


def test_baseline_does_not_send_when_current_turn_was_not_claimed(flow, ai_stub, monkeypatch):
    _, store = flow
    store.fault = "not-ready"
    other_session = store.add_session()
    turn_id, other_id = new_id(), new_id()
    start = store.start_chat_stage

    async def return_other_claim(tid, stage, **kwargs):
        assert str(tid) == turn_id and stage == "llm"
        await store.create_chat_turn(other_session, other_id, input_mode="text", question="다른 방의 합성 질문")
        return await start(other_id, stage, model_name=kwargs["model_name"], request_id=new_id())

    monkeypatch.setattr(store, "start_chat_stage", return_other_claim)
    response = send(flow, turn_id)

    assert response.status_code == 500
    assert store.turns[turn_id]["llm_attempt"] == 0 and store.turns[turn_id]["llm_request_id"] is None
    assert store.turns[other_id]["answer_status"] == "pending"
    assert store.calls == [("start", "llm")]
    assert not ai_stub.calls


@pytest.mark.parametrize("field", ["turn_id", "request_id", "attempt"])
def test_invalid_persona_binding_receipt_stops_before_post_or_finish(flow, ai_stub, monkeypatch, field):
    _, store = flow
    bind = store.bind_persona_chat_turn

    async def malformed_binding(*args, **kwargs):
        row = await bind(*args, **kwargs)
        return {**row, field: 2 if field == "attempt" else new_id()}

    monkeypatch.setattr(store, "bind_persona_chat_turn", malformed_binding)
    response = send(flow, new_id())

    assert response.status_code == 500
    assert store.events == ["bind"]
    assert store.calls == [("start", "llm")]
    assert not ai_stub.calls


def test_invalid_tts_failure_receipt_prevents_total_write(flow, ai_stub, monkeypatch):
    _, store = flow
    tts = FakeTTS(RuntimeError("합성 실패"))
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    finish = store.finish_chat_stage

    async def wrong_receipt(turn_id, stage, *, ok, **kwargs):
        row = await finish(turn_id, stage, ok=ok, **kwargs)
        return {**row, "tts_attempt": 0} if stage == "tts" and not ok else row

    monkeypatch.setattr(store, "finish_chat_stage", wrong_receipt)
    response = _send_turn("voice", flow, new_id())

    assert response.status_code == 500
    assert store.calls[-1] == ("finish", "tts", False)
    assert len(tts.calls) == 3 and len(ai_stub.calls) == 1


@pytest.mark.parametrize(("stage", "persona"), [
    ("stt", False), ("llm", False), ("llm", True), ("tts", False),
])
def test_claim_keeps_attempt_issued_after_intervening_failure(flow, ai_stub, monkeypatch, stage, persona):
    _, store = flow
    if not persona:
        store.fault = "not-ready"
    turn_id = new_id()
    previous_request = new_id()
    start = store.start_chat_stage
    attempts: list[int] = []

    async def start_after_other_attempt(tid, current_stage, **kwargs):
        if current_stage != stage:
            return await start(tid, current_stage, **kwargs)
        assert str(tid) == turn_id
        earlier = {"request_id": previous_request, "model_name": kwargs["model_name"]} if stage == "llm" else {}
        prior = await start(tid, stage, **earlier)
        await store.finish_chat_stage(tid, stage, attempt=prior[f"{stage}_attempt"], ok=False,
                                      request_id=earlier.get("request_id"))
        claimed = await start(tid, stage, **kwargs)
        attempts.extend((prior[f"{stage}_attempt"], claimed[f"{stage}_attempt"]))
        return claimed

    monkeypatch.setattr(store, "start_chat_stage", start_after_other_attempt)
    response = _send_turn("text" if stage == "llm" else "voice", flow, turn_id)

    assert attempts == [1, 2]
    saved = store.turns[turn_id]
    assert response.status_code == 200, (response.status_code, saved["answer_status"], saved["tts_status"])
    assert saved[f"{stage}_attempt"] == 2
    assert saved["answer_status"] == "done"
    if stage == "tts":
        assert saved["tts_status"] == "ready"
    [(path, raw, *_)] = ai_stub.calls
    request_id = json.loads(raw)["request_id"]
    assert path == (PERSONA_PATH if persona else BASELINE_PATH)
    assert request_id == saved["llm_request_id"] and request_id != previous_request


def test_playback_rejects_incomplete_snapshot_even_if_answer_finishes_before_claim(flow, ai_stub, monkeypatch):
    client, store = flow
    turn_id = new_id()
    text = "저장된 합성 답변"
    tts = FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    get_turn = store.get_turn
    initial: list[str | None] = []

    async def read_before_answer_finishes(tid):
        await store.create_chat_turn(store.session_id, turn_id, input_mode="text", question="합성 질문")
        snapshot = await get_turn(tid)
        initial.append(snapshot["answer_status"])
        request_id = new_id()
        claimed = await store.start_chat_stage(tid, "llm", model_name="synthetic", request_id=request_id)
        await store.finish_chat_stage(tid, "llm", attempt=claimed["llm_attempt"], ok=True,
                                      text=text, elapsed_ms=1, request_id=request_id, finish_reason="stop")
        return snapshot

    monkeypatch.setattr(store, "get_turn", read_before_answer_finishes)
    first = client.post(f"/chat/turns/{turn_id}/tts")

    assert initial == [None] and store.turns[turn_id]["answer"] == text
    assert first.status_code == 409, (first.status_code, tts.calls)
    assert first.json()["error"]["code"] == "CONFLICT" and not tts.calls
    assert store.calls == [("start", "llm"), ("finish", "llm", True)]

    monkeypatch.setattr(store, "get_turn", get_turn)
    assert client.post(f"/chat/turns/{turn_id}/tts").status_code == 200
    saved_calls = store.calls.copy()
    assert client.post(f"/chat/turns/{turn_id}/tts").status_code == 200
    assert tts.calls == [text, text] and not ai_stub.calls
    assert store.calls == saved_calls
    assert (store.turns[turn_id]["tts_status"], store.turns[turn_id]["tts_attempt"]) == ("ready", 1)
