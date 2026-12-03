"""기록 업로드에서 JSON 구문 오류와 파일 내용 거부를 구분한다."""

import pytest
from fastapi.testclient import TestClient

from app.core.auth import get_user_db
from app.core.storage import get_storage
from app.main import app
from tests.fakes import FakeStorage, FakeUserDB


@pytest.mark.parametrize("path", ["/records", "/records/00000000-0000-4000-8000-000000000001/uploaded"])
@pytest.mark.parametrize(("body", "field"), [(b"x", "0"), (b"{broken", "1"), (b"   {broken", "4")])
def test_record_json_syntax_error_preserves_parser_position(
    monkeypatch: pytest.MonkeyPatch, path: str, body: bytes, field: str,
) -> None:
    monkeypatch.setitem(app.dependency_overrides, get_user_db, FakeUserDB)
    monkeypatch.setitem(app.dependency_overrides, get_storage, FakeStorage)

    with TestClient(app) as client:
        response = client.post(path, content=body, headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert (error["code"], error["field"], error["retryable"]) == ("INVALID_INPUT", field, False)
