"""기록 확정 뒤 분석 작업 자동 접수(#177)."""

import logging
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core.auth import get_user_db
from app.core.config import Settings, get_settings
from app.core.storage import get_storage
from app.main import app
from app.services.record_processing import get_record_stt
from tests.fakes import FakeStorage, FakeUserDB
from tests.test_record_processing import KAKAO, WAV, OfflineSTT, reserve_original
from tests.test_record_text_versions import PERSONA, REVIEWED, VERSION, ReviewStore


class QueueRPC:
    """분석 큐 RPC 두 개만 흉내 낸다."""

    user_id = str(uuid4())

    def __init__(self) -> None:
        super().__init__()
        self.enqueued: list[dict] = []
        self.failure: Exception | None = None

    async def _rpc(self, name: str, **params):
        operation = "00000000-0000-0000-0000-0000000000aa"
        if name == "enqueue_personalization_job":
            self.enqueued.append(params)
            if self.failure is not None:
                raise self.failure
            return {"created": True, "job": {
                "operation_id": operation, "persona_id": params["p_persona_id"], "user_id": self.user_id}}
        assert name == "get_personalization_status"
        stamp = datetime.now(UTC).isoformat()
        return {"profile": None, "profile_state": "building", "analysis": {
            "operation_id": operation, "attempt": None, "started_at": stamp, "updated_at": stamp,
            "status": "running", "error_code": None, "skips": []}}


class QueueUserDB(QueueRPC, FakeUserDB):
    pass


class QueueReviewStore(QueueRPC, ReviewStore):
    pass


def use_job_timeout(monkeypatch: pytest.MonkeyPatch, seconds: int | None) -> None:
    monkeypatch.setitem(app.dependency_overrides, get_settings,
                        lambda: Settings(profile_job_timeout_seconds=seconds))


@pytest.fixture
def upload_api(monkeypatch: pytest.MonkeyPatch):
    store, storage, stt = QueueUserDB(), FakeStorage(), OfflineSTT()
    monkeypatch.setitem(app.dependency_overrides, get_user_db, lambda: store)
    monkeypatch.setitem(app.dependency_overrides, get_storage, lambda: storage)
    monkeypatch.setitem(app.dependency_overrides, get_record_stt, lambda: lambda: stt)
    use_job_timeout(monkeypatch, 600)
    with TestClient(app) as client:
        yield client, store, storage, stt


@pytest.fixture
def review_api(monkeypatch: pytest.MonkeyPatch):
    store = QueueReviewStore()
    monkeypatch.setitem(app.dependency_overrides, get_user_db, lambda: store)
    use_job_timeout(monkeypatch, 600)
    with TestClient(app) as client:
        yield client, store


@pytest.mark.parametrize("status", ["ready", "failed"])
def test_finished_upload_enqueues_once_for_its_persona(upload_api, status: str):
    client, store, _, stt = upload_api
    stt.failure = status == "failed"
    data, audio = (WAV, True) if stt.failure else ("합성 기록".encode(), False)
    record_id = reserve_original(upload_api, data, audio=audio)
    before = datetime.now(UTC)
    assert client.post(f"/records/{record_id}/uploaded").json()["status"] == status
    (call,) = store.enqueued
    assert call["p_persona_id"] == store.records[record_id]["persona_id"]
    assert call["p_operation_id"] is None  # 같은 자료의 중복 접수는 DB가 막는다.
    assert 590 < (datetime.fromisoformat(call["p_deadline"]) - before).total_seconds() <= 601


def test_upload_waiting_for_speaker_choice_does_not_enqueue(upload_api):
    client, store, _, _ = upload_api
    record_id = reserve_original(upload_api, KAKAO.encode())
    assert client.post(f"/records/{record_id}/uploaded").status_code == 422
    assert store.enqueued == []


def test_no_job_timeout_keeps_enqueue_disabled(upload_api, monkeypatch: pytest.MonkeyPatch):
    client, store, _, _ = upload_api
    use_job_timeout(monkeypatch, None)
    record_id = reserve_original(upload_api, "합성 기록".encode())
    assert client.post(f"/records/{record_id}/uploaded").json()["status"] == "ready"
    assert store.enqueued == []


@pytest.mark.parametrize("failure, warns", [
    (db.ValidationError(code="22023"), False),
    (db.ValidationError(code="23514"), True),
    (db.DatabaseUnavailableError(), True),
    (RuntimeError("private-detail"), True),
])
def test_enqueue_failure_keeps_the_upload_response(upload_api, caplog, failure: Exception, warns: bool):
    client, store, _, _ = upload_api
    store.failure = failure
    record_id = reserve_original(upload_api, "합성 기록".encode())
    with caplog.at_level(logging.WARNING, logger="app.services.analysis_trigger"):
        res = client.post(f"/records/{record_id}/uploaded")
    assert (res.status_code, res.json()["status"]) == (200, "ready")
    assert len(store.enqueued) == 1
    assert ("분석 작업 접수 실패" in caplog.text) is warns
    assert "private-detail" not in caplog.text


def test_audio_draft_upload_ignores_missing_confirmed_input(upload_api):
    client, store, _, _ = upload_api
    store.failure = db.ValidationError(code="22023")
    record_id = reserve_original(upload_api, WAV, audio=True)
    res = client.post(f"/records/{record_id}/uploaded")
    assert (res.status_code, res.json()["status"]) == (200, "ready")


def test_confirming_a_draft_enqueues(review_api):
    client, store = review_api
    res = client.post(f"/text-versions/{VERSION}/confirm", headers=REVIEWED)
    assert (res.status_code, res.json()["status"]) == (200, "confirmed")
    assert [call["p_persona_id"] for call in store.enqueued] == [str(PERSONA)]


def test_confirm_succeeds_when_enqueue_fails(review_api):
    client, store = review_api
    store.failure = db.DatabaseUnavailableError()
    res = client.post(f"/text-versions/{VERSION}/confirm", headers=REVIEWED)
    assert (res.status_code, res.json()["status"]) == (200, "confirmed")


def test_rejected_confirmation_does_not_enqueue(review_api):
    client, store = review_api
    assert client.post(f"/text-versions/{VERSION}/confirm").status_code == 409
    assert store.enqueued == []
