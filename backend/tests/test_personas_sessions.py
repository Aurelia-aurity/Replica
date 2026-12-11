"""POST·GET·PATCH /personas, POST /sessions."""

from datetime import datetime, timedelta, timezone
from typing import Literal, assert_never
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.auth import get_user_db
from app.main import app
from tests.fakes import FakeUserDB, new_id

RPC_WHITESPACE = (
    "\u0009\u000a\u000b\u000c\u000d\u001c\u001d\u001e\u001f\u0020\u0085\u00a0"
    "\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


@pytest.fixture
def fake_db():
    fake = FakeUserDB()
    app.dependency_overrides[get_user_db] = lambda: fake
    yield fake
    app.dependency_overrides.clear()


@pytest.fixture
def client(fake_db):
    return TestClient(app, raise_server_exceptions=False)


def now_iso(delta: timedelta = timedelta()) -> str:
    return (datetime.now(timezone.utc) + delta).isoformat()


# --- 대화 상대 ---


def test_create_persona_returns_object_without_internal_fields(client):
    res = client.post("/personas", json={"name": "엄마"})
    assert res.status_code == 201
    body = res.json()
    assert set(body) == {
        "id", "name", "display_name", "provider_address", "status", "data_revision", "created_at", "updated_at",
    }
    assert body["display_name"] is body["provider_address"] is None
    assert body["name"] == "엄마" and body["status"] == "active" and body["data_revision"] == 0


def test_create_persona_with_client_id_and_duplicate_is_conflict(client):
    persona_id = new_id()
    assert client.post("/personas", json={"name": "엄마", "persona_id": persona_id}).json()["id"] == persona_id
    again = client.post("/personas", json={"name": "엄마", "persona_id": persona_id})
    assert again.status_code == 409 and again.json()["error"]["code"] == "CONFLICT"


@pytest.mark.parametrize("name", ["", "   "])
def test_blank_persona_name_is_rejected(client, name):
    res = client.post("/personas", json={"name": name})
    assert res.status_code == 422
    assert (res.json()["error"]["code"], res.json()["error"]["field"]) == ("INVALID_INPUT", "name")


def test_list_and_get_persona(client):
    first = client.post("/personas", json={"name": "엄마"}).json()
    client.post("/personas", json={"name": "아빠"})

    listed = client.get("/personas").json()
    assert (listed["limit"], listed["offset"], len(listed["items"])) == (50, 0, 2)
    assert client.get(f"/personas/{first['id']}").json()["name"] == "엄마"


@pytest.mark.parametrize("operation", ["create", "get", "list"])
def test_persona_response_includes_nulls_when_db_omits_address_columns(
    client, fake_db, monkeypatch, operation: Literal["create", "get", "list"],
):
    persona_id = new_id()
    row = {
        "id": persona_id, "user_id": "synthetic-owner", "name": "합성 대화 상대",
        "status": "active", "data_revision": 0,
        "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
    }
    fake_db.personas[persona_id] = row

    async def create_legacy_persona(name: str, *, persona_id: UUID | None = None) -> dict[str, str | int]:
        return row

    monkeypatch.setattr(fake_db, "create_persona", create_legacy_persona)

    match operation:
        case "create":
            response = client.post("/personas", json={"name": "합성 대화 상대"})
        case "get":
            response = client.get(f"/personas/{persona_id}")
        case "list":
            response = client.get("/personas")
        case unreachable:
            assert_never(unreachable)

    assert response.status_code == (201 if operation == "create" else 200)
    body = response.json()
    persona = body["items"][0] if operation == "list" else body
    assert persona["id"] == persona_id
    assert persona["display_name"] is persona["provider_address"] is None


def test_get_unknown_persona_is_404(client):
    res = client.get(f"/personas/{new_id()}")
    assert res.status_code == 404 and res.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"display_name": " \t가\n"}, ("가", "기존 호칭")),
        ({"provider_address": " " + "나" * 50 + " "}, ("기존 표시 이름", "나" * 50)),
        ({"display_name": " " + "가" * 50 + " ", "provider_address": " 나 "}, ("가" * 50, "나")),
        ({"provider_address": None}, ("기존 표시 이름", None)),
        ({"provider_address": ""}, ("기존 표시 이름", None)),
        ({"provider_address": " \t "}, ("기존 표시 이름", None)),
        (
            {"display_name": "\x1c" + "가" * 50 + "\x1e", "provider_address": "\x1f" + "나" * 50 + "\x1d"},
            ("가" * 50, "나" * 50),
        ),
        ({"provider_address": "\x1c\x1d\x1e\x1f"}, ("기존 표시 이름", None)),
        (
            {"display_name": RPC_WHITESPACE + "가" * 50 + RPC_WHITESPACE,
             "provider_address": RPC_WHITESPACE + "나" * 50 + RPC_WHITESPACE},
            ("가" * 50, "나" * 50),
        ),
        ({"provider_address": RPC_WHITESPACE}, ("기존 표시 이름", None)),
        ({"display_name": "\u200b가\u200b"}, ("\u200b가\u200b", "기존 호칭")),
    ],
)
def test_patch_persona_updates_only_sent_fields(client, fake_db, fields, expected):
    original = client.post("/personas", json={"name": "합성 대화 상대"}).json()
    fake_db.personas[original["id"]].update(
        display_name="기존 표시 이름", provider_address="기존 호칭", data_revision=3,
    )

    res = client.patch(f"/personas/{original['id']}", json=fields)

    assert res.status_code == 200
    body = res.json()
    datetime.fromisoformat(body.pop("updated_at"))
    original.pop("updated_at")
    assert body == {**original, "display_name": expected[0], "provider_address": expected[1], "data_revision": 3}


@pytest.mark.parametrize(("fields", "field"), [
    ({}, None),
    ([], None),
    ({"display_name": None}, "display_name"),
    ({"display_name": ""}, "display_name"),
    ({"display_name": " \t"}, "display_name"),
    ({"display_name": "\x1e\x1f"}, "display_name"),
    ({"display_name": "가" * 51}, "display_name"),
    ({"provider_address": "나" * 51}, "provider_address"),
    ({"display_name": 42}, "display_name"),
    ({"provider_address": False}, "provider_address"),
    ({"provider_address": "합성\x00호칭"}, "provider_address"),
    ({"display_name": "합성 표시 이름", "user_id": "synthetic-other-user"}, None),
])
def test_patch_persona_invalid_body_reports_request_field(client, fields, field):
    res = client.patch(f"/personas/{new_id()}", json=fields)
    assert res.status_code == 422
    error = res.json()["error"]
    assert (error["code"], error["field"]) == ("INVALID_INPUT", field)


@pytest.mark.parametrize(("request_body", "status"), [
    (b"", 422), (b"x", 422), (b"{broken", 422), (b"   {broken", 422), (b"\xff", 400),
])
def test_patch_persona_unreadable_or_missing_json_has_no_error_field(client, request_body, status):
    res = client.patch(f"/personas/{new_id()}", content=request_body, headers={"Content-Type": "application/json"})
    assert res.status_code == status
    error = res.json()["error"]
    assert (error["code"], error["field"]) == ("INVALID_INPUT", None)


def test_create_persona_json_syntax_error_preserves_parser_position(client):
    res = client.post("/personas", content=b"{broken", headers={"Content-Type": "application/json"})
    assert res.status_code == 422
    error = res.json()["error"]
    assert (error["code"], error["field"]) == ("INVALID_INPUT", "1")


@pytest.mark.parametrize("state", ["missing", "deleting", "other_owner"])
def test_patch_persona_unavailable_target_returns_not_found(client, fake_db, state):
    persona_id = new_id()
    if state != "missing":
        client.post("/personas", json={"name": "합성 대화 상대", "persona_id": persona_id})
        fake_db.personas[persona_id].update(
            status="deleting" if state == "deleting" else "active",
            user_id="synthetic-other-user" if state == "other_owner" else "u-secret",
        )

    res = client.patch(f"/personas/{persona_id}", json={"provider_address": "합성 호칭"})

    assert res.status_code == 404 and res.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.parametrize("query, field", [("limit=101", "limit"), ("limit=0", "limit"), ("offset=-1", "offset")])
def test_list_paging_limits(client, query, field):
    res = client.get(f"/personas?{query}")
    assert res.status_code == 422 and res.json()["error"]["field"] == field


# --- 대화방 ---


def test_create_session(client):
    persona = client.post("/personas", json={"name": "엄마"}).json()
    res = client.post(
        "/sessions",
        json={"persona_id": persona["id"], "ai_notice_ack_at": now_iso(timedelta(seconds=-5)), "title": "첫 대화"},
    )
    assert res.status_code == 201
    body = res.json()
    assert set(body) == {"id", "persona_id", "title", "ai_notice_ack_at", "created_at", "updated_at"}
    assert body["persona_id"] == persona["id"] and body["title"] == "첫 대화"


def test_session_for_unknown_persona_is_404(client):
    res = client.post("/sessions", json={"persona_id": new_id(), "ai_notice_ack_at": now_iso(timedelta(seconds=-5))})
    assert res.status_code == 404 and res.json()["error"]["code"] == "NOT_FOUND"


def test_future_ack_time_is_rejected(client):
    persona = client.post("/personas", json={"name": "엄마"}).json()
    res = client.post("/sessions", json={"persona_id": persona["id"], "ai_notice_ack_at": now_iso(timedelta(hours=1))})
    assert res.status_code == 422
    assert (res.json()["error"]["code"], res.json()["error"]["field"]) == ("INVALID_INPUT", "ai_notice_ack_at")


@pytest.mark.parametrize(
    "ack, field",
    [("2026-10-27T10:00:00", "ai_notice_ack_at"), ("not-a-date", "ai_notice_ack_at")],
)
def test_ack_time_needs_timezone(client, ack, field):
    persona = client.post("/personas", json={"name": "엄마"}).json()
    res = client.post("/sessions", json={"persona_id": persona["id"], "ai_notice_ack_at": ack})
    assert res.status_code == 422 and res.json()["error"]["field"] == field


def test_session_title_limits(client):
    persona = client.post("/personas", json={"name": "엄마"}).json()
    base = {"persona_id": persona["id"], "ai_notice_ack_at": now_iso(timedelta(seconds=-5))}
    assert client.post("/sessions", json={**base, "title": "가" * 200}).status_code == 201
    too_long = client.post("/sessions", json={**base, "title": "가" * 201})
    blank = client.post("/sessions", json={**base, "title": "  "})
    assert too_long.status_code == blank.status_code == 422
    assert too_long.json()["error"]["field"] == blank.json()["error"]["field"] == "title"


def test_unknown_key_name_is_not_echoed(client):
    response = client.post("/personas", json={"name": "합성 대상", "synthetic-secret-key": "x"})
    assert response.status_code == 422
    assert response.json()["error"]["field"] is None
    assert "synthetic-secret-key" not in response.text
