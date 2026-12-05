"""텍스트 응답은 최초 검증한 턴의 생성 건에 속해야 한다."""

from datetime import datetime, timezone

import pytest

from app import db
from app.clients.llm import LLMResult
from tests.fakes import FakeLLM, FakeUserDB, new_id
from tests.test_chat_text import client as client, fake_db as fake_db, send, use_llm

ORIGINAL = "원래 합성 답변"
REPLACEMENT = "교체된 합성 답변"


async def replace_turn(store: FakeUserDB, session_id: str, turn_id: str) -> None:
    del store.turns[turn_id]
    await FakeUserDB.create_chat_turn(store, session_id, turn_id, input_mode="text", question="교체된 합성 질문")
    store.turns[turn_id].update(answer=REPLACEMENT, answer_status="done", llm_attempt=1, finish_reason="stop")


@pytest.mark.parametrize("boundary", ["refresh", "replay", "fresh-return"])
def test_text_rejects_replacement_without_returning_either_answer(client, fake_db, monkeypatch, boundary):
    llm = use_llm(FakeLLM(LLMResult(ORIGINAL, "stop")))
    session_id, turn_id = fake_db.add_session(), new_id()
    if boundary != "fresh-return":
        assert send(client, session_id, turn_id).status_code == 200
        llm.calls.clear()
        fake_db.calls.clear()
    create, expire, timing = fake_db.create_chat_turn, fake_db.expire_chat_stages, fake_db.record_turn_total_ms

    async def create_then_replace(*args, **kwargs) -> db.Row:
        row = await create(*args, **kwargs)
        await replace_turn(fake_db, session_id, turn_id)
        return row

    async def expire_then_replace(**cutoffs) -> int:
        count = await expire(**cutoffs)
        await replace_turn(fake_db, session_id, turn_id)
        return count

    async def timing_then_replace(*args, **kwargs) -> db.Row:
        row = await timing(*args, **kwargs)
        await replace_turn(fake_db, session_id, turn_id)
        return row

    match boundary:
        case "refresh":
            fake_db.turns[turn_id].update(answer_status="pending", answer=None, llm_started_at=datetime.now(timezone.utc))
            monkeypatch.setattr(fake_db, "expire_chat_stages", expire_then_replace)
        case "replay":
            monkeypatch.setattr(fake_db, "create_chat_turn", create_then_replace)
        case "fresh-return":
            monkeypatch.setattr(fake_db, "record_turn_total_ms", timing_then_replace)

    response = send(client, session_id, turn_id)

    assert response.status_code == 500, response.json()
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "answer" not in response.json() and ORIGINAL not in response.text and REPLACEMENT not in response.text
    assert fake_db.turns[turn_id]["answer"] == REPLACEMENT
    if boundary == "fresh-return":
        assert len(llm.calls) == 1
        assert fake_db.calls == [("start", "llm"), ("finish", "llm", True), ("total", "llm")]
    else:
        assert llm.calls == fake_db.calls == []
