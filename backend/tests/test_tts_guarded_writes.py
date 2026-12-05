"""TTS 쓰기는 같은 UUID가 아니라 같은 생성 건에만 적용한다."""

import re
from pathlib import Path

import pytest

from app import db
from app.clients.tts import get_tts_client
from app.db.transport import Response
from app.main import app
from tests.fakes import FakeTTS, new_id
from tests.test_db import SETTINGS, T, U1, FakeTransport
from tests.test_persona_flow import ai_stub as ai_stub, flow as flow, send


@pytest.mark.parametrize("boundary", ["start", "finish-ok", "finish-fail", "timing", "unchanged", "unchanged-fail"])
def test_playback_writes_do_not_touch_replacement_at_rpc_boundary(flow, ai_stub, monkeypatch, boundary):
    client, store = flow
    turn_id = new_id()
    assert send(flow, turn_id).status_code == 200
    original = store.turns[turn_id].copy()
    failed_synthesis = boundary in {"finish-fail", "unchanged-fail"}
    tts = FakeTTS(RuntimeError("합성 실패")) if failed_synthesis else FakeTTS()
    monkeypatch.setitem(app.dependency_overrides, get_tts_client, lambda: tts)
    start, finish, record = store.start_chat_stage, store.finish_chat_stage, store.record_turn_total_ms
    replacement: list[db.Row] = []
    writes: list[tuple[str, int | None]] = []

    async def replace_turn():
        del store.turns[turn_id]
        await store.create_chat_turn(store.session_id, turn_id, input_mode="text", question="새 합성 질문")
        req = new_id()
        await start(turn_id, "llm", model_name="synthetic", request_id=req)
        await finish(turn_id, "llm", attempt=1, ok=True, text="새 합성 답변", elapsed_ms=1,
                     request_id=req, finish_reason="stop")
        if boundary != "start":
            await start(turn_id, "tts")
        if boundary == "timing":
            await finish(turn_id, "tts", attempt=1, ok=True, elapsed_ms=1)
        replacement.append(store.turns[turn_id].copy())

    async def start_write(tid, stage, **kwargs):
        writes.append(("start", kwargs.get("expected_turn_no")))
        if boundary == "start":
            await replace_turn()
        return await start(tid, stage, **kwargs)

    async def finish_write(tid, stage, *, ok, **kwargs):
        writes.append(("finish", kwargs.get("expected_turn_no")))
        if boundary in {"finish-ok", "finish-fail"}:
            await replace_turn()
        return await finish(tid, stage, ok=ok, **kwargs)

    async def timing_write(tid, stage, **kwargs):
        writes.append(("timing", kwargs.get("expected_turn_no")))
        if boundary == "timing":
            await replace_turn()
        return await record(tid, stage, **kwargs)

    monkeypatch.setattr(store, "start_chat_stage", start_write)
    monkeypatch.setattr(store, "finish_chat_stage", finish_write)
    monkeypatch.setattr(store, "record_turn_total_ms", timing_write)
    response = client.post(f"/chat/turns/{turn_id}/tts")

    if boundary in {"unchanged", "unchanged-fail"}:
        assert response.status_code == (502 if failed_synthesis else 200)
        assert bool(response.json().get("audio_base64")) is not failed_synthesis
        saved = store.turns[turn_id]
        assert saved["tts_status"] == ("failed" if failed_synthesis else "ready")
        assert saved["total_ms"] is not None
    else:
        (saved,) = replacement
        assert store.turns[turn_id] == saved
        assert "audio_base64" not in response.json()
        assert response.status_code == {"start": 409, "finish-ok": 409, "finish-fail": 502, "timing": 500}[boundary]
    stages = ["start"] if boundary == "start" else ["start", "finish"]
    if boundary in {"unchanged", "unchanged-fail", "timing"}:
        stages.append("timing")
    assert writes == [(stage, original["turn_no"]) for stage in stages]
    assert len(tts.calls) == (0 if boundary == "start" else 3 if failed_synthesis else 1)


@pytest.mark.anyio
@pytest.mark.parametrize("available", [True, False])
async def test_tts_adapter_only_sends_guarded_rpc_signatures(available):
    transport = FakeTransport()
    user = await db.Database(SETTINGS, transport=transport).for_user("token-a")
    names = ("start_chat_tts_guarded", "finish_chat_tts_guarded", "record_chat_tts_total_guarded")
    for name in names:
        transport.responses["POST", f"/rest/v1/rpc/{name}"] = [
            Response(200, [{"id": T, "user_id": U1}]) if available else Response(404, {"code": "PGRST202"}),
        ]
    calls = (
        lambda: user.start_chat_stage(T, "tts", expected_turn_no=2**31, min_attempt=0),
        lambda: user.finish_chat_stage(T, "tts", expected_turn_no=2**31, attempt=3, ok=False,
                                       elapsed_ms=7, error_code="tts_failed"),
        lambda: user.record_turn_total_ms(T, "tts", expected_turn_no=2**31, attempt=3, total_ms=10),
    )
    for call in calls:
        if available:
            assert (await call())["id"] == T
        else:
            with pytest.raises(db.DatabaseError):
                await call()
    writes = transport.calls[1:]
    assert [call["path"] for call in writes] == [f"/rest/v1/rpc/{name}" for name in names]
    common = {"p_user_id": U1, "p_turn_id": T, "p_expected_turn_no": 2**31}
    assert [call["body"] for call in writes] == [
        {**common, "p_min_attempt": 0},
        {**common, "p_attempt": 3, "p_ok": False, "p_ms": 7, "p_error_code": "tts_failed"},
        {**common, "p_attempt": 3, "p_total_ms": 10},
    ]


def test_guarded_tts_migration_locks_before_delegating_with_least_privilege():
    sql = (Path(__file__).resolve().parents[2] / "infra/supabase/20261205105400_tts_turn_incarnation.sql").read_text()
    flat = " ".join(sql.lower().split())
    definitions = dict(re.findall(r"create function ([\w.]+)\((.*?)\$\$;", flat))
    lock = definitions["replica_private.lock_tts_turn"]
    assert "c.user_id = p_user_id and p.status = 'active' for update of c" in lock
    assert lock.index("for update of c") < lock.index("t.turn_no is distinct from p_expected_turn_no")
    expected = {
        "replica_private.lock_tts_turn": ("uuid,uuid,bigint", None),
        "public.start_chat_tts_guarded": ("uuid,uuid,bigint,integer", "start_chat_stage(p_user_id, p_turn_id, 'tts')"),
        "public.finish_chat_tts_guarded": ("uuid,uuid,bigint,integer,boolean,integer,text",
                                         "finish_chat_stage(p_user_id, p_turn_id, 'tts', p_attempt, p_ok"),
        "public.record_chat_tts_total_guarded": ("uuid,uuid,bigint,integer,integer",
                                               "record_turn_total_ms(p_user_id, p_turn_id, 'tts', p_attempt"),
    }
    for name, (types, delegation) in expected.items():
        body = definitions[name]
        signature = f"{name}({types})"
        assert "security invoker set search_path = ''" in body
        assert f"revoke all on function {signature} from public, anon, authenticated;" in flat
        assert f"grant execute on function {signature} to service_role;" in flat
        if delegation is not None:
            assert body.index("lock_tts_turn(p_user_id, p_turn_id, p_expected_turn_no)") < body.index(delegation)
    assert ") < p_min_attempt then" in definitions["public.start_chat_tts_guarded"]
