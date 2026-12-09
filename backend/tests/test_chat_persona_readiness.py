"""준비 상태 확인, DB 결속, 마스킹 및 본문 크기 경계."""

import json

import pytest

from app import db
from app.clients.stt import get_stt_client
from app.main import app
from app.services import input_masking, persona_readiness
from app.services.query_encoder import QueryEncoderUnavailable
from tests.fakes import FakeSTT, new_id
from tests.test_chat_voice import send_voice
from tests.test_persona_flow import (
    BASELINE_PATH, MARKER, PERSONA_PATH, ai_stub as ai_stub, flow as flow, send,
)


@pytest.mark.parametrize("mode", ["text", "voice"])
def test_missing_published_profile_uses_existing_baseline(flow, ai_stub, monkeypatch, mode):
    client, store = flow
    store.fault = "not-ready"
    phone = "010-0000-0101"
    store.add_old_turn(store.session_id, MARKER, phone)
    question = f"{MARKER} {phone}"
    if mode == "voice":
        monkeypatch.setitem(app.dependency_overrides, get_stt_client, lambda: FakeSTT(question))
        response = send_voice(client, store.session_id)
    else:
        response = send(flow, new_id(), question)
    assert response.status_code == 200
    [(path, raw, *_)] = ai_stub.calls
    assert path == BASELINE_PATH
    assert MARKER not in raw.decode() and phone not in raw.decode()
    outgoing = json.loads(raw)
    assert outgoing["message"] == "[이메일] [전화번호]"
    assert outgoing["history"] == [{"user": "[이메일]", "assistant": "[전화번호]"}]
    assert store.events == []


@pytest.mark.parametrize(("change", "status", "code"), [
    ("published", 409, "CONFLICT"),
    ("lookup-failed", 503, "DB_UNAVAILABLE"),
])
def test_baseline_rechecks_profile_after_claim(flow, ai_stub, monkeypatch, change, status, code):
    _, store = flow
    store.fault = "not-ready"
    get_profile = store.get_current_style_profile

    async def profile_lookup(persona_id):
        if ("start", "llm") in store.calls:
            if change == "lookup-failed":
                raise db.DatabaseUnavailableError()
            # 최초 조회와 발송 사이, 원본 스탬프를 바꾸지 않고 게시한다.
            return store.profile
        return await get_profile(persona_id)

    monkeypatch.setattr(store, "get_current_style_profile", profile_lookup)
    turn_id = new_id()
    response = send(flow, turn_id)
    assert (response.status_code, response.json().get("error", {}).get("code")) == (status, code)
    assert ai_stub.calls == []
    assert store.turns[turn_id]["answer_status"] == "failed"


def test_name_and_address_are_contractual_masking_exceptions(flow, ai_stub):
    _, store = flow
    store.persona.update(display_name="display@example.test", provider_address="address@example.test")
    assert send(flow, new_id()).status_code == 200
    [(_, raw, *_)] = ai_stub.calls
    assert json.loads(raw)["persona"] == {
        "display_name": "display@example.test", "provider_address": "address@example.test",
    }


@pytest.mark.parametrize(("fault", "status", "code", "sent"), [
    ("permission", 500, "INTERNAL_ERROR", 0),
    ("read-conflict", 409, "CONFLICT", 0),
    ("encoder-mismatch", 503, "AI_UNAVAILABLE", 0),
    ("check-stale", 409, "CONFLICT", 0),
    ("finish-stale", 409, "CONFLICT", 1),
])
def test_errors_never_fall_back(flow, ai_stub, caplog, fault, status, code, sent):
    _, store = flow
    store.fault = fault
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == status and response.json()["error"]["code"] == code
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH] * sent
    assert store.turns[turn_id]["answer"] is None
    if fault == "encoder-mismatch":
        assert "llm_encoder_mismatch" in caplog.text and "llm_encoder_mismatch" not in response.text


@pytest.mark.parametrize(("change", "field"), [
    ({"display_name": "가" * 201}, "display_name"),
    ({"provider_address": "가" * 201}, "provider_address"),
    ({"display_name": "가" * 201, "provider_address": "가" * 201}, "display_name"),
], ids=["name", "address", "both"])
def test_invalid_identity_reports_which_field(flow, ai_stub, change, field):
    _, store = flow
    store.persona.update(change)
    response = send(flow, new_id())
    error = response.json()["error"]
    assert (response.status_code, error["code"], error["field"]) == (422, "INVALID_INPUT", field)
    assert "가" * 201 not in response.text and ai_stub.calls == []


def test_encoder_error_is_safe(flow, ai_stub, monkeypatch, caplog):
    class FailedEncoder:
        async def encode(self, question: str):
            raise QueryEncoderUnavailable(question)

    monkeypatch.setattr(persona_readiness, "get_query_encoder", FailedEncoder)
    response = send(flow, new_id())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "AI_UNAVAILABLE"
    assert "llm_encoder_unavailable" in caplog.text and "llm_encoder_unavailable" not in response.text
    assert ai_stub.calls == [] and MARKER not in caplog.text and MARKER not in response.text


def test_finish_with_lost_db_ack_reuses_same_attempt(flow, ai_stub):
    _, store = flow
    store.fault = "save-unknown"
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == 200
    assert store.turns[turn_id]["answer_status"] == "done"
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH]


def test_late_attempt_does_not_overwrite_newer_answer(flow, ai_stub):
    _, store = flow
    store.fault = "superseded"
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == 409
    turn = store.turns[turn_id]
    assert (turn["answer_status"], turn["answer"], turn["llm_attempt"]) == ("done", "새 시도의 답변", 2)
    assert [call[0] for call in ai_stub.calls] == [PERSONA_PATH]


@pytest.mark.parametrize("fault", ["", "not-ready"], ids=["persona", "baseline"])
@pytest.mark.parametrize("mode", ["text", "voice"])
def test_mask_failure_stops_before_send_and_hides_exception(flow, ai_stub, monkeypatch, caplog, fault, mode):
    client, store = flow
    store.fault = fault

    def broken_mask(*args, **kwargs):
        raise RuntimeError(f"원문 오류 {MARKER}")

    monkeypatch.setattr(input_masking, "mask_request_fields", broken_mask)
    turn_id = new_id()
    response = send_voice(client, store.session_id, turn_id) if mode == "voice" else send(flow, turn_id)
    assert response.status_code == 502 and response.json()["error"]["code"] == "AI_FAILED"
    assert store.turns[turn_id]["error_message"] == "llm_masking_failed"
    assert ai_stub.calls == [] and MARKER not in response.text and MARKER not in caplog.text


def test_nonstring_baseline_masker_output_cannot_be_sent(flow, ai_stub, monkeypatch, caplog):
    _, store = flow
    store.fault = "not-ready"
    monkeypatch.setattr(input_masking, "mask_request_fields", lambda *args: {
        "message": {"unmasked": MARKER}, "history": [],
    })
    turn_id = new_id()
    response = send(flow, turn_id)
    assert response.status_code == 502 and not ai_stub.calls
    assert store.turns[turn_id]["error_message"] == "llm_masking_failed"
    assert MARKER not in response.text and MARKER not in caplog.text


@pytest.mark.parametrize(("fault", "field"), [
    ("", "message"), ("", "history"), ("", "evidence"), ("", "profile"),
    ("not-ready", "message"), ("not-ready", "history"),
])
def test_masker_overlong_output_cannot_be_sent(flow, ai_stub, monkeypatch, caplog, fault, field):
    _, store = flow
    store.fault = fault
    store.add_old_turn(store.session_id, "합성 질문", "합성 답변")
    mask = input_masking.mask_request_fields

    def overlong_mask(*args, **kwargs):
        masked = mask(*args, **kwargs)
        if field == "history":
            masked["history"][0]["assistant"] = MARKER.ljust(16001, "가")
        elif field == "evidence":
            masked["evidence"][0]["content"] = MARKER.ljust(16001, "가")
        elif field == "profile":
            masked["style_profile"]["content"]["speech_style"]["tone"] = [MARKER.ljust(513, "가")]
        else:
            masked["message"] = MARKER.ljust(16001, "가")
        return masked

    monkeypatch.setattr(input_masking, "mask_request_fields", overlong_mask)
    response = send(flow, new_id())
    assert response.status_code == 502 and response.json()["error"]["code"] == "AI_FAILED"
    assert ai_stub.calls == [] and MARKER not in response.text and MARKER not in caplog.text


@pytest.mark.parametrize("omit_from", ["initial", "claim"])
def test_missing_persona_binding_field_prevents_baseline(flow, ai_stub, monkeypatch, omit_from):
    _, store = flow
    store.fault = "not-ready"
    turn_id = new_id()
    create = store.create_chat_turn
    start = store.start_chat_stage

    async def bound_turn(*args, **kwargs):
        row = await create(*args, **kwargs)
        store.turns[turn_id]["persona_bound_attempt"] = 1
        if omit_from == "claim":
            return {**row, "persona_bound_attempt": None}
        return {key: value for key, value in row.items() if key != "persona_bound_attempt"}

    async def missing_claim(*args, **kwargs):
        row = await start(*args, **kwargs)
        return {key: value for key, value in row.items() if key != "persona_bound_attempt"}

    monkeypatch.setattr(store, "create_chat_turn", bound_turn)
    if omit_from == "claim":
        monkeypatch.setattr(store, "start_chat_stage", missing_claim)
    response = send(flow, turn_id)

    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert not ai_stub.calls
    if omit_from == "claim":
        assert store.turns[turn_id]["answer_status"] == "pending"
        assert ("finish", "llm", False) not in store.calls
    else:
        assert ("start", "llm") not in store.calls


def test_overlong_persona_history_pair_is_skipped_before_masking(flow, ai_stub, monkeypatch):
    _, store = flow
    store.add_old_turn(store.session_id, "가" * 16001, "합성 답")
    store.add_old_turn(store.session_id, MARKER, "남길 답")
    received_history = []
    mask = input_masking.mask_request_fields

    def observe(message, history, evidence, **kwargs):
        received_history.extend(history)
        return mask(message, history, evidence, **kwargs)

    monkeypatch.setattr(input_masking, "mask_request_fields", observe)
    assert send(flow, new_id()).status_code == 200
    assert received_history == [{"user": MARKER, "assistant": "남길 답"}]
    [(path, raw, *_)] = ai_stub.calls
    assert path == PERSONA_PATH
    assert json.loads(raw)["history"] == [{"user": "[이메일]", "assistant": "남길 답"}]


def test_baseline_stops_when_claim_reveals_persona_binding(flow, ai_stub, monkeypatch):
    _, store = flow
    store.fault = "not-ready"
    start = store.start_chat_stage

    async def claim_with_binding(turn_id, stage, **kwargs):
        claimed = await start(turn_id, stage, **kwargs)
        return {**claimed, "persona_bound_attempt": 1}

    monkeypatch.setattr(store, "start_chat_stage", claim_with_binding)
    turn_id = new_id()
    response = send(flow, turn_id)

    assert response.status_code == 409 and response.json()["error"]["code"] == "CONFLICT"
    assert store.turns[turn_id]["answer_status"] == "failed"
    assert ai_stub.calls == []


def test_utf8_body_trims_only_oldest_history_pairs_and_allows_empty_evidence(flow, ai_stub):
    _, store = flow
    store.context["evidence"] = []
    markers = [(f"synthetic-{index}@example.test", f"010-0000-01{index:02d}") for index in range(9)]
    content = store.profile["content"]
    for index, key in enumerate(("tone", "address_terms", "sentence_endings", "frequent_expressions")):
        content["speech_style"][key] = list(markers[index])
    content["conversation_habits"], content["limitations"] = map(list, markers[4:6])
    for letter, (email, phone) in zip(("가", "나", "다"), markers[6:], strict=True):
        prefix = letter * 15900
        store.add_old_turn(store.session_id, f"{prefix} {email}", f"{prefix} {phone}")
    response = send(flow, new_id(), "합성 질문")
    assert response.status_code == 200
    [(path, raw, *_)] = ai_stub.calls
    outgoing = json.loads(raw)
    assert path == PERSONA_PATH and len(raw) <= 256 * 1024
    assert outgoing["history"] == [
        {"user": f"{x * 15900} [이메일]", "assistant": f"{x * 15900} [전화번호]"} for x in ("나", "다")
    ]
    style = outgoing["style_profile"]["content"]
    for array in (*style["speech_style"].values(), style["conversation_habits"], style["limitations"]):
        assert array == ["[이메일]", "[전화번호]"]
    assert all(marker not in raw.decode() for pair in markers for marker in pair)
    assert outgoing["evidence"] == [] and outgoing["message"] == "합성 질문"


def test_body_limit_never_truncates_required_evidence(flow, ai_stub):
    _, store = flow
    evidence = store.context["evidence"][0]
    store.context["evidence"] = [dict(evidence, chunk_id=new_id(), content="가" * 16000) for _ in range(6)]
    response = send(flow, turn_id := new_id())
    assert response.status_code == 502
    assert store.turns[turn_id]["error_message"] == "llm_payload_too_large"
    assert ai_stub.calls == []
