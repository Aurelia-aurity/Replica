"""앱의 세 전사 버전 호출과 HTTP 오류 계약."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core.auth import get_user_db
from app.db.record_text_types import ProcessedText
from app.main import app

RECORD = UUID(int=21)
VERSION = UUID(int=22)
PERSONA = UUID(int=23)
TIME = datetime(2026, 11, 24, 2, 30, 5, 123456, tzinfo=timezone.utc)
REVIEWED = {"X-Expected-Updated-At": TIME.isoformat()}


class ReviewStore:
    def __init__(self) -> None:
        self.owner = True
        self.status = "ready"
        self.record_kind = "audio"
        self.source_format = "audio"
        self.new_revision = False
        self.edit_during_confirmation = False
        self.speaker_changed = False
        self.source: ProcessedText | None = None
        self.row: db.Row = {
            "id": str(VERSION), "record_id": str(RECORD), "revision": 1, "status": "draft",
            "content": "합성 초안 🎧", "updated_at": TIME.isoformat(), "confirmed_at": None,
            "user_id": "not-public", "source_units": [],
        }

    async def has_open_account_deletion(self) -> bool:
        return False

    async def get_record(self, record_id: UUID) -> db.Row:
        if record_id != RECORD or not self.owner or self.status == "deleting":
            raise db.NotFoundError()
        return {"status": self.status, "kind": self.record_kind, "source_format": self.source_format,
                "persona_id": str(PERSONA)}

    async def get_text_version(self, text_version_id: UUID, *, include_content: bool = True) -> db.Row:
        if text_version_id != VERSION:
            raise db.NotFoundError()
        await self.get_record(RECORD)
        return {key: value for key, value in self.row.items() if include_content or key != "content"}

    async def list_text_versions(self, record_id: UUID) -> list[db.Row]:
        await self.get_record(record_id)
        return [dict(self.row)]

    async def edit_text_draft(
        self, text_version_id: UUID, *, content: str, expected_updated_at: datetime,
    ) -> db.Row:
        version = await self.get_text_version(text_version_id)
        if version["status"] != "draft" or self.new_revision or datetime.fromisoformat(version["updated_at"]) != expected_updated_at:
            raise db.ConflictError(code="55000")
        self.row.update(content=content, updated_at=(expected_updated_at + timedelta(microseconds=1)).isoformat())
        return dict(self.row)

    async def confirm_current_record_text(
        self, text_version_id: UUID, *, expected_updated_at: datetime, source: ProcessedText,
    ) -> db.Row:
        if self.edit_during_confirmation:
            await self.edit_text_draft(text_version_id, content="경쟁 편집", expected_updated_at=TIME)
        version = await self.get_text_version(text_version_id)
        if version["status"] != "draft" or self.new_revision or datetime.fromisoformat(version["updated_at"]) != expected_updated_at:
            raise db.ConflictError(code="55000")
        self.source = source
        if self.speaker_changed:
            raise db.ValidationError(code="P1201")
        at = (expected_updated_at + timedelta(microseconds=1)).isoformat()
        self.row.update(status="confirmed", updated_at=at, confirmed_at=at, source_units=source["units"])
        return dict(self.row)


@pytest.fixture
def review_api(monkeypatch: pytest.MonkeyPatch):
    store = ReviewStore()
    monkeypatch.setitem(app.dependency_overrides, get_user_db, lambda: store)
    with TestClient(app) as client:
        yield client, store


def test_edit_returns_the_app_version_and_list_envelope(review_api):
    client, _ = review_api
    url = f"/text-versions/{VERSION}"
    res = client.patch(url, json={"content": "교정 🎤\n둘째 줄", "expected_updated_at": TIME.isoformat()})
    assert res.status_code == 200
    assert res.json() == {
        "id": str(VERSION), "record_id": str(RECORD), "revision": 1, "content": "교정 🎤\n둘째 줄",
        "status": "draft", "updated_at": "2026-11-24T02:30:05.123457Z", "confirmed_at": None,
    }
    assert client.get(f"/records/{RECORD}/text-versions").json() == {"items": [res.json()]}


@pytest.mark.parametrize(("prefix", "suffix", "first_message"), [
    ("\ufeff", "", True),
    ("\ufeff", "\ufeff", True),
    ("\ufeff\ufeff", "", True),
    ("\u200b", "", True),
    ("\u00a0", "", True),
    ("\ufeff ", "", False),
    ("", "\u200b \t", True),
])
def test_kakao_review_candidates_and_spans_share_invisible_character_handling(
    review_api, prefix: str, suffix: str, first_message: bool,
):
    client, store = review_api
    store.record_kind, store.source_format = "text", "kakao"
    store.row["revision"] = 2
    content = f"{prefix}[A] [오전 9:00] 첫말🌱\r\n[B] [오전 9:01] 둘째\r[C] [오전 9:02] 끝{suffix}"
    url = f"/text-versions/{VERSION}"
    edit = client.patch(url, json={"content": content, "expected_updated_at": TIME.isoformat()})
    assert (edit.status_code, edit.json()["content"]) == (200, content)
    confirmed = client.post(f"{url}/confirm", headers={"X-Expected-Updated-At": edit.json()["updated_at"]})
    assert (confirmed.status_code, confirmed.json()["content"]) == (200, content)
    assert store.source is not None
    expected = [("B", "둘째"), ("C", f"끝{suffix}")]
    if first_message:
        expected.insert(0, ("A", "첫말🌱"))
    assert store.source["speaker_candidates"] == [name for name, _ in expected]
    assert [(unit["speaker"], content[unit["start"]:unit["end"]])
            for unit in store.source["units"]] == expected


@pytest.mark.parametrize("access", ["foreign", "deleting", "anonymous"])
def test_all_review_routes_respect_record_access(review_api, monkeypatch: pytest.MonkeyPatch, access: str):
    client, store = review_api
    match access:
        case "foreign":
            store.owner = False
        case "deleting":
            store.status = "deleting"
        case "anonymous":
            monkeypatch.delitem(app.dependency_overrides, get_user_db)
    requests = [
        client.get(f"/records/{RECORD}/text-versions"),
        client.patch(f"/text-versions/{VERSION}", json={"content": "수정", "expected_updated_at": TIME.isoformat()}),
        client.post(f"/text-versions/{VERSION}/confirm"),
    ]
    expected = (401, "UNAUTHENTICATED") if access == "anonymous" else (404, "NOT_FOUND")
    assert [(r.status_code, r.json()["error"]["code"]) for r in requests] == [expected] * 3
    assert store.row["status"] == "draft" and store.row["content"] == "합성 초안 🎧"


@pytest.mark.parametrize("stale", ["timestamp", "revision", "confirmed"])
def test_edit_conflict_keeps_stored_content(review_api, stale: str):
    client, store = review_api
    store.new_revision = stale == "revision"
    if stale == "confirmed":
        store.row["status"] = "confirmed"
    at = TIME - timedelta(microseconds=1) if stale == "timestamp" else TIME
    res = client.patch(f"/text-versions/{VERSION}", json={"content": "충돌", "expected_updated_at": at.isoformat()})
    assert (res.status_code, res.json()["error"]["code"]) == (409, "EDIT_CONFLICT")
    assert store.row["content"] == "합성 초안 🎧"


@pytest.mark.parametrize("stale", ["header", "revision", "edit-in-flight"])
def test_confirm_rejects_stale_text(review_api, stale: str):
    client, store = review_api
    store.new_revision = stale == "revision"
    store.edit_during_confirmation = stale == "edit-in-flight"
    headers = {"X-Expected-Updated-At": (TIME - timedelta(microseconds=1)).isoformat()} if stale == "header" else REVIEWED
    res = client.post(f"/text-versions/{VERSION}/confirm", headers=headers)
    assert (res.status_code, res.json()["error"]["code"]) == (409, "CONFLICT")
    assert store.row["status"] == "draft"


def test_duplicate_confirm_is_409_and_get_recovers_original_success(review_api):
    client, _ = review_api
    url = f"/text-versions/{VERSION}/confirm"
    done = client.post(url, headers=REVIEWED)
    assert done.status_code == 200
    assert done.json() == {
        "id": str(VERSION), "record_id": str(RECORD), "revision": 1, "content": "합성 초안 🎧",
        "status": "confirmed", "updated_at": "2026-11-24T02:30:05.123457Z",
        "confirmed_at": "2026-11-24T02:30:05.123457Z",
    }
    duplicate = client.post(url, headers=REVIEWED)
    assert (duplicate.status_code, duplicate.json()["error"]["code"]) == (409, "CONFLICT")
    assert client.get(f"/records/{RECORD}/text-versions").json() == {"items": [done.json()]}


def test_kakao_speaker_error_returns_current_labels_without_confirming(review_api):
    client, store = review_api
    store.row["content"] = "[대상] [오전 1:12] 안녕\n[새 화자] [오전 1:13] \u3000"
    store.record_kind, store.source_format, store.speaker_changed = "text", "kakao", True
    res = client.post(f"/text-versions/{VERSION}/confirm", headers=REVIEWED)
    assert res.status_code == 422
    error = res.json()["error"]
    assert (error["code"], error["speakers"]) == ("SPEAKER_REQUIRED", ["대상", "새 화자"])
    assert store.row["status"] == "draft"
    assert store.source is not None and [u["speaker"] for u in store.source["units"]] == ["대상"]


def test_confirm_only_accepts_the_reviewed_instant_across_clients(review_api):
    first, _ = review_api
    listing = f"/records/{RECORD}/text-versions"
    url = f"/text-versions/{VERSION}"
    reviewed, = first.get(listing).json()["items"]
    missing = first.post(f"{url}/confirm")
    assert (missing.status_code, missing.json()["error"]["code"]) == (409, "CONFLICT")
    assert first.get(listing).json() == {"items": [reviewed]}
    with TestClient(app) as second:
        edited = second.patch(url, json={"content": "다른 기기에서 교정", "expected_updated_at": reviewed["updated_at"]})
    assert edited.status_code == 200
    stale = first.post(f"{url}/confirm", headers={"X-Expected-Updated-At": reviewed["updated_at"]})
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "CONFLICT")
    assert edited.json()["status"] == "draft"
    assert first.get(listing).json() == {"items": [edited.json()]}


@pytest.mark.parametrize("route", ["list", "confirm", "edit"])
def test_malformed_row_is_handled_without_leaking_inputs(review_api, caplog, route):
    client, store = review_api
    marker = "SYNTHETIC_PRIVATE_ROW_VALUE"
    store.row["confirmed_at"] = marker
    url = f"/text-versions/{VERSION}"
    if route == "list":
        response = client.get(f"/records/{RECORD}/text-versions")
    elif route == "confirm":
        response = client.post(f"{url}/confirm", headers=REVIEWED)
    else:
        response = client.patch(url, json={"content": "수정", "expected_updated_at": TIME.isoformat()})
    assert response.status_code == 500
    assert marker not in response.text and marker not in caplog.text
    assert "invalid_response" in caplog.text
