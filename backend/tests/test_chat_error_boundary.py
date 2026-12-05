"""대화 서비스의 예상 밖 예외가 앱으로 전파되지 않는지 검증한다."""

import json

import pytest

from app import db
from app.clients.llm import RemoteLLMClient
from app.clients.tts import get_tts_client
from app.main import app
from app.services import input_masking, turn_stages
from tests.fakes import FakeTTS, new_id
from tests.test_chat_voice import AUDIO
from tests.test_persona_flow import BASELINE_PATH, MARKER, PERSONA_PATH, ai_stub as ai_stub, flow as flow, send


def _send_turn(mode, flow, turn_id):
    if mode == "text":
        return send(flow, turn_id)
    client, store = flow
    return client.post(
        "/chat/voice", data={"session_id": store.session_id, "turn_id": turn_id},
        files={"file": ("synthetic.m4a", AUDIO, "audio/mp4")},
    )


@pytest.mark.parametrize("mode", ["text", "voice"])
@pytest.mark.parametrize("site", [
    "get_current_style_profile", "read_persona_context", "bind_persona_chat_turn",
    "check_persona_chat_turn", "generate_persona", "finish_persona_chat_turn", "recovery",
    "completed", "tts", "get_persona", "get_session", "get_recent_history",
    "start_chat_stage", "create_chat_turn",
])
def test_chat_exception_boundary(flow, ai_stub, monkeypatch, caplog, mode, site):
    client, store = flow
    turn_id = new_id()
    tts = FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)

    async def unexpected(*args, **kwargs):
        raise RuntimeError(MARKER)

    # 완료 턴 재전송과 텍스트 답변의 음성 재생은 먼저 정상 답변을 준비한다.
    if site == "completed" or (site == "tts" and mode == "text"):
        assert _send_turn(mode, flow, turn_id).status_code == 200
    previous_tts_calls = len(tts.calls)
    match site:
        case "completed":
            store.turns[turn_id]["finish_reason"] = MARKER
        case "tts":
            monkeypatch.setattr(turn_stages, "synthesize", unexpected)
        case "recovery":
            store.fault = "save-unknown"
            monkeypatch.setattr(store, "get_turn", unexpected)
        case "generate_persona":
            monkeypatch.setattr(RemoteLLMClient, site, unexpected)
        case _:
            monkeypatch.setattr(store, site, unexpected)

    # 기본 TestClient는 앱 경계 밖으로 예외가 전파되면 테스트를 실패시킨다.
    if site == "tts" and mode == "text":
        response = client.post(f"/chat/turns/{turn_id}/tts")
    else:
        response = _send_turn(mode, flow, turn_id)

    assert response.status_code == 500
    error = response.json()["error"]
    assert (error["code"], error["retryable"], error["turn_id"]) == ("INTERNAL_ERROR", False, turn_id)
    assert MARKER not in response.text and MARKER not in caplog.text
    assert [call[0] for call in ai_stub.calls] == (
        [PERSONA_PATH] if site in {"finish_persona_chat_turn", "recovery", "completed", "tts"} else []
    )
    assert len(tts.calls) == previous_tts_calls


def test_voice_stt_stage_exception_is_hidden(flow, ai_stub, monkeypatch, caplog):
    async def broken_stt_stage(*args, **kwargs):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(turn_stages, "run_stt_stage", broken_stt_stage)
    response = _send_turn("voice", flow, new_id())
    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert not ai_stub.calls and MARKER not in response.text and MARKER not in caplog.text


@pytest.mark.parametrize("route", ["text", "voice", "playback"])
@pytest.mark.parametrize(("field", "invalid"), [("finish_reason", ""), ("llm_ms", -1), ("answer", ""), ("answer", "   ")])
def test_invalid_completed_reply_does_not_reach_ai_or_tts(flow, ai_stub, monkeypatch, route, field, invalid):
    client, store = flow
    turn_id = new_id()
    tts = FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    assert _send_turn("voice" if route == "voice" else "text", flow, turn_id).status_code == 200
    ai_stub.calls.clear()
    tts.calls.clear()
    store.turns[turn_id][field] = invalid

    response = client.post(f"/chat/turns/{turn_id}/tts") if route == "playback" else _send_turn(route, flow, turn_id)

    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert not ai_stub.calls and not tts.calls


@pytest.mark.parametrize("mode", ["text", "voice"])
@pytest.mark.parametrize("persona", [True, False], ids=["persona", "baseline"])
@pytest.mark.parametrize("change", ["missing-model", "null-model", "null-finish"])
def test_lost_save_response_reuses_same_row_for_replay_and_playback(
    flow, ai_stub, monkeypatch, mode, persona, change,
):
    client, store = flow
    if not persona:
        store.fault = "not-ready"
    turn_id = new_id()
    tts = FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    method = "finish_persona_chat_turn" if persona else "finish_chat_stage"
    finish = getattr(store, method)

    async def lose_save_response(*args, **kwargs):
        saved = await finish(*args, **kwargs)
        if kwargs["ok"] and (persona or args[1] == "llm"):
            row = store.turns[turn_id]
            match change:
                case "missing-model":
                    del row["model_name"]
                case "null-model":
                    row["model_name"] = None
                case "null-finish":
                    row["finish_reason"] = None
            raise db.DatabaseUnavailableError(outcome_unknown=True)
        return saved

    monkeypatch.setattr(store, method, lose_save_response)
    first = _send_turn(mode, flow, turn_id)
    saved = store.turns[turn_id].copy()
    first_tts_calls = len(tts.calls)
    replay = _send_turn(mode, flow, turn_id)
    replay_tts_calls = len(tts.calls)
    playback = client.post(f"/chat/turns/{turn_id}/tts")

    responses = (first, replay, playback)
    expected_status = 200 if change == "null-model" else 500
    assert tuple(response.status_code for response in responses) == (expected_status,) * 3, (
        first_tts_calls, replay_tts_calls, len(tts.calls),
    )
    [(path, raw, *_)] = ai_stub.calls
    assert path == (PERSONA_PATH if persona else BASELINE_PATH)
    assert saved["answer_status"] == "done" and saved["llm_attempt"] == 1
    assert json.loads(raw)["request_id"] == saved["llm_request_id"]
    if expected_status == 500:
        assert store.turns[turn_id] == saved
        for response in responses:
            error = response.json()["error"]
            assert (error["code"], error["stage"], error["retryable"]) == ("INTERNAL_ERROR", "llm", False)
        assert first_tts_calls == replay_tts_calls == len(tts.calls) == 0
    else:
        assert saved["model_name"] is None
        assert first.json()["model_name"] == "configured-model"
        assert replay.json()["model_name"] == ("configured-model" if mode == "voice" else "unknown")
        assert first.json()["answer"] == replay.json()["answer"] == saved["answer"]
        assert tts.calls == [saved["answer"]] * (3 if mode == "voice" else 1)


def test_legacy_done_row_without_model_remains_replayable(flow, ai_stub, monkeypatch):
    client, store = flow
    tts = FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    store.add_old_turn(store.session_id, MARKER, "이전 답변")
    (turn_id,) = store.turns
    saved = store.turns[turn_id]
    del saved["model_name"]
    saved["finish_reason"] = None

    replay = send(flow, turn_id)
    playback = client.post(f"/chat/turns/{turn_id}/tts")

    assert replay.status_code == playback.status_code == 200
    assert replay.json()["model_name"] == "unknown"
    assert replay.json()["finish_reason"] == "stop"
    assert not ai_stub.calls
    assert tts.calls == ["이전 답변"]


@pytest.mark.parametrize(("error_cls", "expected_status"), [
    (db.DatabaseUnavailableError, 503),
    (db.NotFoundError, 404),
    (db.AuthenticationError, 401),
])
def test_pre_post_identity_recheck_preserves_db_error_mapping(flow, ai_stub, monkeypatch, error_cls, expected_status):
    _, store = flow
    original_get_persona = store.get_persona
    calls = 0

    async def fail_on_recheck(persona_id):
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise error_cls()
        return await original_get_persona(persona_id)

    monkeypatch.setattr(store, "get_persona", fail_on_recheck)
    response = send(flow, new_id())
    assert response.status_code == expected_status
    assert not ai_stub.calls


@pytest.mark.parametrize(("masked_history", "status"), [
    pytest.param("", 502, id="string"),
    pytest.param({}, 502, id="mapping"),
    pytest.param([{"user": "질문", "assistant": "답변"} for _ in range(21)], 502, id="over-limit"),
    pytest.param([], 200, id="empty-list"),
])
def test_baseline_masker_only_dispatches_valid_history(flow, ai_stub, monkeypatch, masked_history, status):
    _, store = flow
    store.fault = "not-ready"
    monkeypatch.setattr(
        input_masking,
        "mask_request_fields",
        lambda message, history, evidence, **kwargs: {"message": message, "history": masked_history},
    )
    turn_id = new_id()
    response = send(flow, turn_id)

    row = store.turns[turn_id]
    assert row["persona_bound_attempt"] is None and store.binding is None
    assert [path for path, *_ in ai_stub.calls] == ([BASELINE_PATH] if status == 200 else [])
    assert response.status_code == status
    if status == 502:
        assert response.json()["error"]["code"] == "AI_FAILED"
        assert (row["answer_status"], row["error_message"]) == ("failed", "llm_masking_failed")
    else:
        assert row["answer_status"] == "done"


def test_voice_upload_415_does_not_echo_extension(flow, ai_stub):
    client, store = flow
    synthetic_phone = "01012345678"
    response = client.post(
        "/chat/voice",
        data={"session_id": store.session_id, "turn_id": new_id()},
        files={"file": (f"녹음.{synthetic_phone}", AUDIO, "audio/mp4")},
    )
    assert response.status_code == 415 and response.json()["error"]["code"] == "UNSUPPORTED_AUDIO_FORMAT"
    assert synthetic_phone not in response.text
    assert not ai_stub.calls


def test_baseline_save_failure_marks_turn_failed_instead_of_leaving_pending(flow, ai_stub, monkeypatch):
    _, store = flow
    store.fault = "not-ready"
    original_finish = store.finish_chat_stage
    states: list[str] = []

    async def fail_ok_save(turn_id, stage, *, ok, **kwargs):
        if stage == "llm" and ok:
            states.append(store.turns[str(turn_id)]["answer_status"])
            raise db.DatabaseUnavailableError()
        return await original_finish(turn_id, stage, ok=ok, **kwargs)

    monkeypatch.setattr(store, "finish_chat_stage", fail_ok_save)
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == 503 and response.json()["error"]["code"] == "DB_UNAVAILABLE"
    [(path, raw, *_)] = ai_stub.calls
    row = store.turns[turn_id]
    assert path == BASELINE_PATH and json.loads(raw)["request_id"] == row["llm_request_id"]
    assert row["persona_bound_attempt"] is None and store.binding is None
    assert [*states, row["answer_status"]] == ["pending", "failed"]
    assert row["error_message"] == "llm_failed"


def test_persona_response_uses_saved_model_name_and_rejects_missing_key(flow, ai_stub, monkeypatch):
    _, store = flow
    original_finish = store.finish_persona_chat_turn

    async def finish_with_saved_model(*args, **kwargs):
        row = await original_finish(*args, **kwargs)
        return {**row, "model_name": "saved-persona-model"}

    monkeypatch.setattr(store, "finish_persona_chat_turn", finish_with_saved_model)
    response = send(flow, new_id())
    assert response.status_code == 200
    assert response.json()["model_name"] == "saved-persona-model"

    async def finish_without_model_key(*args, **kwargs):
        row = await original_finish(*args, **kwargs)
        row.pop("model_name", None)
        return row

    monkeypatch.setattr(store, "finish_persona_chat_turn", finish_without_model_key)
    response_missing = send(flow, new_id())
    assert response_missing.status_code == 500
    assert response_missing.json()["error"]["code"] == "INTERNAL_ERROR"
