"""프로필과 문맥 DB 조회의 전송 예외가 앱으로 새지 않는지 확인한다."""

import logging
from http.client import BadStatusLine, IncompleteRead
from unittest.mock import Mock

import pytest

from app import db
from app.db import transport
from tests.fakes import new_id
from tests.test_db import SETTINGS, U1
from tests.test_persona_flow import MARKER, ai_stub as ai_stub, flow as flow, send


@pytest.mark.parametrize(("status", "code", "app_status"), [(200, "", 200), (401, "SERVICE_UNAUTHENTICATED", 503)])
def test_http_response_reason_and_headers_are_not_logged(flow, ai_stub, caplog, status, code, app_status):
    ai_stub.status, ai_stub.code, ai_stub.wire_marker = status, code, MARKER
    response = send(flow, new_id())
    assert response.status_code == app_status
    assert len(ai_stub.calls) == 1
    assert MARKER not in caplog.text and "test-service-token" not in caplog.text


@pytest.mark.parametrize(("lookup", "error"), [
    ("get_current_style_profile", BadStatusLine(MARKER)),
    ("read_persona_context", IncompleteRead(MARKER.encode(), 1)),
])
def test_db_read_transport_error_is_hidden(flow, ai_stub, monkeypatch, caplog, lookup, error):
    _, store = flow
    caplog.set_level(logging.DEBUG)
    opener = Mock()
    opener.open.side_effect = error
    monkeypatch.setattr(transport, "build_opener", lambda *handlers: opener)
    user = db.UserDatabase(db.Database(SETTINGS), U1, "synthetic-user-token")
    if lookup == "get_current_style_profile":
        # 실제 프로필 조회 내부의 소유권 확인만 기존 가짜로 대체한다.
        monkeypatch.setattr(user, "get_persona", store.get_persona)
    monkeypatch.setattr(store, lookup, getattr(user, lookup))

    response = send(flow, new_id())
    assert response.status_code == 503 and response.json()["error"]["code"] == "DB_UNAVAILABLE"
    assert opener.open.call_count == 1 and not ai_stub.calls
    assert MARKER not in response.text and MARKER not in caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize(("method", "unknown"), [("GET", False), ("POST", True)])
async def test_db_http_protocol_error_retains_write_uncertainty(monkeypatch, method, unknown):
    opener = Mock()
    opener.open.side_effect = BadStatusLine(MARKER)
    monkeypatch.setattr(transport, "build_opener", lambda *handlers: opener)

    with pytest.raises(db.DatabaseUnavailableError) as failure:
        await transport.UrllibTransport(SETTINGS).request(method, "/rest/v1/chat_turns", headers={}, params={})
    assert failure.value.outcome_unknown is unknown
    assert failure.value.__suppress_context__ and MARKER not in str(failure.value)
