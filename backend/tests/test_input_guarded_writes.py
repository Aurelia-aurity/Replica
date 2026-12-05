"""같은 UUID가 재사용돼도 기존 입력 단계의 쓰기는 새 행에 적용되지 않는다."""

import re
from pathlib import Path

import pytest

from app import db
from app.db.transport import Response
from tests.fakes import FakeSTT, new_id
from tests.test_chat_text import send
from tests.test_chat_voice import client as client, fake_db as fake_db, send_voice, use
from tests.test_db import SETTINGS, T, U1, FakeTransport


@pytest.mark.parametrize("boundary", ["stt-start", "stt-ok", "stt-fail", "voice-history", "llm-voice", "llm-text", "text-total",
                                     "valid-voice", "valid-text", "valid-stt-fail"])
def test_input_writes_bind_at_the_write_boundary(client, fake_db, monkeypatch, boundary):
    failed_stt = boundary in {"stt-fail", "valid-stt-fail"}
    stt, llm, tts = use(stt=FakeSTT(RuntimeError("합성 STT 오류")) if failed_stt else FakeSTT())
    sid, tid = fake_db.add_session(), new_id()
    start, finish, total = fake_db.start_chat_stage, fake_db.finish_chat_stage, fake_db.record_turn_total_ms
    replacements: list[db.Row] = []

    async def replace() -> None:
        del fake_db.turns[tid]
        await fake_db.create_chat_turn(sid, tid, input_mode="voice", audio_sha256="f" * 64)
        if boundary != "stt-start":
            await start(tid, "stt")
        if boundary in {"voice-history", "llm-voice", "llm-text", "text-total"}:
            await finish(tid, "stt", attempt=1, ok=True, text="교체 전사")
        if boundary == "text-total":
            request_id = new_id()
            await start(tid, "llm", model_name="synthetic", request_id=request_id)
            await finish(tid, "llm", attempt=1, ok=True, text="교체 답변", request_id=request_id, finish_reason="stop")
        replacements.append(fake_db.turns[tid].copy())

    async def start_at_write(turn_id, stage, **kwargs) -> db.Row:
        if (stage == "stt" and boundary == "stt-start") or (stage == "llm" and boundary in {"llm-voice", "llm-text"}):
            await replace()
        return await start(turn_id, stage, **kwargs)

    async def finish_at_write(turn_id, stage, **kwargs) -> db.Row:
        if stage == "stt" and boundary in {"stt-ok", "stt-fail"}:
            await replace()
        return await finish(turn_id, stage, **kwargs)

    async def total_at_write(turn_id, stage, **kwargs) -> db.Row:
        if boundary == "text-total":
            await replace()
        return await total(turn_id, stage, **kwargs)

    history = fake_db.get_recent_history

    async def history_after_replacement(*args, **kwargs) -> list[db.Row]:
        await replace()
        fake_db.calls.clear()
        return await history(*args, **kwargs)

    if boundary == "voice-history":
        monkeypatch.setattr(fake_db, "get_recent_history", history_after_replacement)
    monkeypatch.setattr(fake_db, "start_chat_stage", start_at_write)
    monkeypatch.setattr(fake_db, "finish_chat_stage", finish_at_write)
    monkeypatch.setattr(fake_db, "record_turn_total_ms", total_at_write)
    response = (send(client, sid, tid) if boundary in {"llm-text", "text-total", "valid-text"}
                else send_voice(client, sid, tid))

    row = fake_db.turns[tid]
    if boundary.startswith("valid-"):
        assert response.status_code == (502 if failed_stt else 200), response.json()
        if failed_stt:
            assert row["question_status"] == "failed" and not llm.calls and not tts.calls
        else:
            assert row["answer_status"] == "done" and row["total_ms"] is not None
        return
    (replacement,) = replacements
    assert row == replacement
    assert {"answer", "transcript", "audio_base64"}.isdisjoint(response.json())
    assert response.status_code == {"stt-fail": 502, "text-total": 500, "voice-history": 500}.get(boundary, 409)
    assert len(llm.calls) == (1 if boundary == "text-total" else 0)
    assert not tts.calls
    assert len(stt.calls) == (1 if boundary in {"stt-ok", "stt-fail", "llm-voice", "voice-history"} else 0)
    if boundary == "voice-history":
        assert fake_db.calls == [] and fake_db.list_turns_calls == 0


@pytest.mark.anyio
@pytest.mark.parametrize("available", [True, False])
async def test_adapter_never_falls_back_from_input_guard_rpc(available):
    transport = FakeTransport()
    user = await db.Database(SETTINGS, transport=transport).for_user("token-a")
    claim, finish, timing = "start_chat_input_guarded", "finish_chat_stt_guarded", "record_chat_llm_total_guarded"
    cases = [
        (claim, lambda: user.start_chat_stage(T, "stt", expected_turn_no=2**31, min_attempt=0),
         {"p_stage": "stt", "p_min_attempt": 0, "p_model_name": None, "p_with_audio": False, "p_request_id": None}),
        (claim, lambda: user.start_chat_stage(T, "llm", expected_turn_no=2**31, min_attempt=2,
                                             model_name="test", with_audio=True, request_id=T),
         {"p_stage": "llm", "p_min_attempt": 2, "p_model_name": "test", "p_with_audio": True, "p_request_id": T}),
        (finish, lambda: user.finish_chat_stage(T, "stt", expected_turn_no=2**31, attempt=1, ok=True, text="합성 전사"),
         {"p_attempt": 1, "p_ok": True, "p_text": "합성 전사", "p_ms": None, "p_error_code": None}),
        (finish, lambda: user.finish_chat_stage(T, "stt", expected_turn_no=2**31, attempt=1, ok=False, error_code="down"),
         {"p_attempt": 1, "p_ok": False, "p_text": None, "p_ms": None, "p_error_code": "down"}),
        (timing, lambda: user.record_turn_total_ms(T, "llm", expected_turn_no=2**31, attempt=3, total_ms=9),
         {"p_attempt": 3, "p_total_ms": 9}),
    ]
    for name, _, _ in cases:
        response = Response(200, [{"id": T, "user_id": U1}]) if available else Response(404, {"code": "PGRST202"})
        transport.responses.setdefault(("POST", f"/rest/v1/rpc/{name}"), []).append(response)
    for _, call, _ in cases:
        if available:
            assert (await call())["id"] == T
        else:
            with pytest.raises(db.DatabaseError):
                await call()
    writes = transport.calls[1:]
    common = {"p_user_id": U1, "p_turn_id": T, "p_expected_turn_no": 2**31}
    assert [(c["path"], c["body"]) for c in writes] == [
        (f"/rest/v1/rpc/{name}", {**common, **body}) for name, _, body in cases
    ]


def test_input_sql_checks_incarnation_under_existing_lock_before_delegating():
    sql_dir = Path(__file__).resolve().parents[2] / "infra/supabase"
    sql = " ".join((sql_dir / "20261205123000_input_turn_incarnation.sql").read_text().lower().split())
    helpers = " ".join((sql_dir / "20261205105400_tts_turn_incarnation.sql").read_text().lower().split())
    assert helpers.index("for update of c") < helpers.index("t.turn_no is distinct from p_expected_turn_no")
    defs = dict(re.findall(r"create function public\.([\w]+)\((.*?)\$\$;", sql))
    signatures = [
        ("start_chat_input_guarded", "uuid,uuid,bigint,text,integer,text,boolean,uuid",
         ("current_attempt < p_min_attempt", "public.start_chat_stage(", "public.start_chat_stage_v2(")),
        ("finish_chat_stt_guarded", "uuid,uuid,bigint,integer,boolean,text,integer,text",
         ("public.finish_chat_stage(p_user_id, p_turn_id, 'stt', p_attempt, p_ok",)),
        ("record_chat_llm_total_guarded", "uuid,uuid,bigint,integer,integer",
         ("public.record_turn_total_ms(p_user_id, p_turn_id, 'llm', p_attempt",)),
    ]
    for name, types, operations in signatures:
        assert "security invoker set search_path = ''" in defs[name]
        locked = defs[name].index("perform replica_private.lock_tts_turn(p_user_id, p_turn_id, p_expected_turn_no)")
        assert all(locked < defs[name].index(op) for op in operations)
        assert f"revoke all on function public.{name}({types}) from public, anon, authenticated;" in sql
        assert f"grant execute on function public.{name}({types}) to service_role;" in sql
    assert "notify pgrst, 'reload schema'; commit;" in sql
