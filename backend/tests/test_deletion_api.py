"""삭제 요청·삭제 작업 조회·다시 시작, 계정 삭제 중 쓰기 거절, 업로드 서명 등록
(contracts/app-backend/api-spec.md 'DELETE /records·/personas·/account', '/deletion-jobs', 삭제 작업의 상태와 처리 규칙).

DB 함수 자체는 DB 담당 SQL(#145)이 검증한다. 여기서는 가짜 DB로 백엔드가 계약의 응답 코드·본문·순서를 지키는지 본다.
"""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core.auth import get_user_db
from app.core.config import get_settings
from app.core.storage import get_storage
from app.main import app
from tests.fakes import ACCOUNT_ID, FakeStorage, FakeUserDB, new_id

PUBLIC_JOB_FIELDS = {"id", "target_type", "target_id", "status", "remaining_steps", "attempt_count", "last_error_code",
                     "next_attempt_at", "parent_job_id", "created_at", "updated_at", "finished_at"}


@pytest.fixture
def fake_db():
    fake = FakeUserDB()
    app.dependency_overrides[get_user_db] = lambda: fake
    yield fake
    app.dependency_overrides.clear()


@pytest.fixture
def storage():
    fake = FakeStorage()
    app.dependency_overrides[get_storage] = lambda: fake
    yield fake


@pytest.fixture
def client(fake_db, storage):
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def persona(client):
    return client.post("/personas", json={"name": "엄마"}).json()["id"]


def reserve(client, persona, **over):
    base = {"persona_id": persona, "kind": "text", "original_name": "chat.txt", "mime_type": "text/plain",
            "size_bytes": 10, "consent_at": datetime.now(timezone.utc).isoformat(), "consent_version": "v1"}
    return client.post("/records", json={**base, **over})


def code(res):
    return res.json()["error"]["code"]


# --- 삭제 요청 ---


def test_record_deletion_returns_202_with_a_public_job_and_hides_the_record(client, persona):
    record_id = reserve(client, persona).json()["id"]
    res = client.delete(f"/records/{record_id}")
    assert res.status_code == 202
    job = res.json()
    assert set(job) == PUBLIC_JOB_FIELDS  # manifest·lease_token·user_id는 앱에 보내지 않는다
    assert (job["target_type"], job["target_id"], job["status"]) == ("record", record_id, "pending")
    assert client.get(f"/records/{record_id}").status_code == 404
    assert client.get("/records").json()["items"] == []


def test_a_repeated_delete_returns_the_same_open_job(client, persona):
    record_id = reserve(client, persona).json()["id"]
    first = client.delete(f"/records/{record_id}").json()
    again = client.delete(f"/records/{record_id}")
    assert again.status_code == 202 and again.json()["id"] == first["id"]


@pytest.mark.parametrize("path", ["/records/{}", "/personas/{}"])
def test_deleting_something_that_does_not_exist_is_404(client, path):
    res = client.delete(path.format(new_id()))
    assert res.status_code == 404 and code(res) == "NOT_FOUND"


def test_persona_deletion_returns_202_with_a_persona_job(client, persona):
    res = client.delete(f"/personas/{persona}")
    assert res.status_code == 202
    assert (res.json()["target_type"], res.json()["target_id"]) == ("persona", persona)


def test_account_deletion_returns_202_and_a_repeat_returns_the_same_job(client, persona):
    first = client.delete("/account")
    assert first.status_code == 202 and first.json()["target_type"] == "account"
    again = client.delete("/account")
    assert again.status_code == 202 and again.json()["id"] == first.json()["id"]


def test_the_account_id_is_never_taken_from_the_request(client):
    res = client.request("DELETE", "/account", json={"user_id": new_id()})
    assert res.status_code == 202 and res.json()["target_id"] == ACCOUNT_ID  # 본문의 user_id는 무시한다


# --- 계정 삭제 중에는 쓰기를 거절한다 ---


def test_while_the_account_is_deleting_writes_are_409_account_deleting(client, fake_db, persona):
    record_id = reserve(client, persona).json()["id"]
    session_id = client.post("/sessions", json={"persona_id": persona, "ai_notice_ack_at":
                                                 datetime.now(timezone.utc).isoformat()}).json()["id"]
    assert client.delete("/account").status_code == 202

    attempts = [
        client.post("/personas", json={"name": "아빠"}),
        reserve(client, persona),
        client.post(f"/records/{record_id}/uploaded"),
        client.post("/sessions", json={"persona_id": persona, "ai_notice_ack_at":
                                       datetime.now(timezone.utc).isoformat()}),
        client.delete(f"/sessions/{session_id}"),
        client.post("/chat/text", json={"session_id": session_id, "turn_id": new_id(), "message": "안녕"}),
        client.post(f"/chat/turns/{new_id()}/tts"),
        client.patch(f"/personas/{persona}", json={"display_name": "아빠"}),
    ]
    for res in attempts:
        assert res.status_code == 409 and code(res) == "ACCOUNT_DELETING", res.request.url
        assert res.json()["error"]["retryable"] is False
    assert len(fake_db.personas) == 1  # 새 대화 상대가 만들어지지 않았다


def test_while_the_account_is_deleting_job_reads_retry_and_the_same_delete_still_work(client, fake_db, persona):
    job = client.delete("/account").json()
    assert client.get("/deletion-jobs").status_code == 200
    assert client.get(f"/deletion-jobs/{job['id']}").status_code == 200
    assert client.post(f"/deletion-jobs/{job['id']}/retry").status_code == 200
    assert client.delete("/account").status_code == 202
    fake_db.deletion_jobs[job["id"]]["status"] = "failed"  # failed여도 쓰기를 열지 않는다
    assert code(client.post("/personas", json={"name": "아빠"})) == "ACCOUNT_DELETING"


def test_a_newer_absorbed_record_job_does_not_hide_open_account_deletion(client, fake_db, persona):
    record_id = reserve(client, persona).json()["id"]
    record_job = client.delete(f"/records/{record_id}").json()
    account_job = client.delete("/account").json()
    # Transaction start time can put the absorbed record ahead of the account that absorbed it.
    fake_db.deletion_jobs[record_job["id"]].update(parent_job_id=account_job["id"], _seq=2)
    assert client.get("/deletion-jobs?limit=1").json()["items"][0]["id"] == record_job["id"]

    for response in (client.post("/personas", json={"name": "아빠"}), client.delete(f"/personas/{persona}")):
        assert response.status_code == 409
        assert code(response) == "ACCOUNT_DELETING"


def test_account_deletion_can_start_between_preflight_and_write(client, fake_db, monkeypatch):
    async def reject_insert(*args, **kwargs):
        await fake_db.request_account_deletion()
        raise db.NotFoundError(code="P0002")

    monkeypatch.setattr(fake_db, "create_persona", reject_insert)
    response = client.post("/personas", json={"name": "아빠"})
    assert response.status_code == 409
    assert code(response) == "ACCOUNT_DELETING"


def test_another_target_deletion_during_account_deletion_is_409_account_deleting(client, persona):
    record_id = reserve(client, persona).json()["id"]
    client.delete("/account")
    for path in (f"/records/{record_id}", f"/personas/{persona}"):
        res = client.delete(path)
        assert res.status_code == 409 and code(res) == "ACCOUNT_DELETING"


def test_a_completed_account_job_does_not_block_writes(client, fake_db):
    job = client.delete("/account").json()
    fake_db.deletion_jobs[job["id"]]["status"] = "completed"
    assert client.post("/personas", json={"name": "아빠"}).status_code == 201


def test_a_missing_target_during_account_deletion_is_still_404_when_no_account_job_is_open(client):
    res = client.delete(f"/records/{new_id()}")
    assert res.status_code == 404 and code(res) == "NOT_FOUND"


# --- 삭제 작업 조회 ---


def test_list_and_detail_return_public_jobs_newest_first(client, persona):
    first = reserve(client, persona).json()["id"]
    second = reserve(client, persona).json()["id"]
    client.delete(f"/records/{first}")
    client.delete(f"/records/{second}")
    res = client.get("/deletion-jobs", params={"limit": 1})
    assert res.status_code == 200
    body = res.json()
    assert (body["limit"], body["offset"], len(body["items"])) == (1, 0, 1)
    assert set(body["items"][0]) == PUBLIC_JOB_FIELDS
    detail = client.get(f"/deletion-jobs/{body['items'][0]['id']}")
    assert detail.status_code == 200 and set(detail.json()) == PUBLIC_JOB_FIELDS


@pytest.mark.parametrize("query", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
def test_list_rejects_out_of_range_paging(client, query):
    assert client.get("/deletion-jobs", params=query).status_code == 422


def test_detail_of_a_missing_job_is_404(client):
    res = client.get(f"/deletion-jobs/{new_id()}")
    assert res.status_code == 404 and code(res) == "NOT_FOUND"


# --- 다시 시작 ---


def _job(fake_db, client, persona, **over):
    record_id = reserve(client, persona).json()["id"]
    job = client.delete(f"/records/{record_id}").json()
    fake_db.deletion_jobs[job["id"]].update(over)
    return job["id"]


def test_retry_of_a_failed_job_is_202_and_returns_it_to_pending(client, fake_db, persona):
    job_id = _job(fake_db, client, persona, status="failed", last_error_code="storage_error")
    res = client.post(f"/deletion-jobs/{job_id}/retry")
    assert res.status_code == 202
    assert (res.json()["id"], res.json()["status"], res.json()["next_attempt_at"]) == (job_id, "pending", None)


@pytest.mark.parametrize("status", ["pending", "running", "completed"])
def test_retry_of_a_job_that_is_not_failed_is_200_and_changes_nothing(client, fake_db, persona, status):
    job_id = _job(fake_db, client, persona, status=status)
    res = client.post(f"/deletion-jobs/{job_id}/retry")
    assert res.status_code == 200 and res.json()["status"] == status


def test_retry_of_an_absorbed_failed_job_is_200_and_unchanged(client, fake_db, persona):
    job_id = _job(fake_db, client, persona, status="failed", parent_job_id=new_id())
    res = client.post(f"/deletion-jobs/{job_id}/retry")
    assert res.status_code == 200 and res.json()["status"] == "failed"


def test_retry_of_a_missing_job_is_404(client):
    res = client.post(f"/deletion-jobs/{new_id()}/retry")
    assert res.status_code == 404 and code(res) == "NOT_FOUND"


# --- 업로드 서명 등록 ('발급 등록: 진행 중인 서명 발급과 삭제 표시의 조정') ---


def test_the_signature_expiry_is_registered_before_the_signature_is_returned(client, fake_db, persona, storage):
    res = reserve(client, persona)
    assert res.status_code == 201
    record_id = res.json()["id"]
    assert [rid for rid, _ in fake_db.registered_uploads] == [record_id]
    assert fake_db.registered_uploads[0][1].isoformat().startswith(res.json()["upload"]["expires_at"][:19])


def test_a_refused_registration_discards_the_signature_and_answers_404(client, fake_db, persona):
    fake_db.register_error = db.NotFoundError(code="P0002")  # 삭제 표시가 먼저 일어남
    res = reserve(client, persona)
    assert res.status_code == 404 and code(res) == "NOT_FOUND"
    assert "upload" not in res.text and "storage.test" not in res.text  # 서명 주소가 앱에 나가지 않는다


def test_a_database_outage_during_registration_is_503_without_a_signature(client, fake_db, persona):
    fake_db.register_error = db.DatabaseUnavailableError()
    res = reserve(client, persona)
    assert res.status_code == 503 and code(res) == "DB_UNAVAILABLE" and res.json()["error"]["retryable"] is True
    assert "storage.test" not in res.text


def test_an_unexpected_registration_error_is_500_without_a_signature(client, fake_db, persona):
    fake_db.register_error = db.ValidationError(code="22023")
    res = reserve(client, persona)
    assert res.status_code == 500 and code(res) == "INTERNAL_ERROR" and "storage.test" not in res.text


def test_a_rereservation_registers_the_new_signature_and_a_finished_upload_registers_none(client, fake_db, persona, storage):
    consent = datetime.now(timezone.utc).isoformat()
    record_id = reserve(client, persona, consent_at=consent).json()["id"]
    again = reserve(client, persona, record_id=record_id, consent_at=consent)
    assert again.status_code == 200 and again.json()["upload"] is not None
    assert [rid for rid, _ in fake_db.registered_uploads] == [record_id, record_id]
    storage.files[fake_db.records[record_id]["object_path"]] = b"x" * 10
    done = reserve(client, persona, record_id=record_id, consent_at=consent)
    assert done.json()["upload"] is None and len(fake_db.registered_uploads) == 2  # 서명이 없으니 등록도 없다


# --- 삭제 worker 실행기 ---

import asyncio  # noqa: E402

from app.services.deletion_runner import run_forever  # noqa: E402


class _ScriptedWorker:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def run_once(self):
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _run(worker, stop_after_calls):
    async def go():
        stop = asyncio.Event()

        async def watcher():
            while worker.calls < stop_after_calls:
                await asyncio.sleep(0)
            stop.set()

        await asyncio.wait_for(asyncio.gather(run_forever(worker, poll_seconds=0.01, stop=stop), watcher()), 5)

    asyncio.run(go())


def test_runner_takes_the_next_job_at_once_and_keeps_going_after_an_error(caplog):
    worker = _ScriptedWorker({"id": "j1"}, db.DatabaseUnavailableError(code="boom"), {"id": "j2"})
    with caplog.at_level("ERROR"):
        _run(worker, 4)
    assert worker.calls >= 4  # 작업 → 오류 → 작업 → (없음) 뒤에도 계속 돈다
    assert "DatabaseUnavailableError" in caplog.text and "boom" in caplog.text


def test_runner_stops_when_asked_even_while_idle():
    worker = _ScriptedWorker()
    _run(worker, 2)
    assert worker.calls >= 2


def test_review_and_analysis_writes_are_refused_while_the_account_is_deleting(client, persona):
    """삭제 API 뒤에 들어온 쓰기 경로(전사 수정·확정, 말투 분석 접수)도 같은 규칙을 따른다."""
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"profile_job_timeout_seconds": 60})
    client.delete("/account")
    version = new_id()
    attempts = [
        client.patch(f"/text-versions/{version}",
                     json={"content": "합성", "expected_updated_at": datetime.now(timezone.utc).isoformat()}),
        client.post(f"/text-versions/{version}/confirm"),
        client.post(f"/personas/{persona}/style-profile/analysis"),
    ]
    for res in attempts:
        assert res.status_code == 409 and code(res) == "ACCOUNT_DELETING", res.request.url
