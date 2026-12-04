"""로그인 계정이 사라진 토큰의 401 신호(contracts/app-backend/api-spec.md 계정 삭제 '완료 판정').

`get_user_db`와 `app.db`는 그대로 두고 Supabase 응답만 가짜로 바꾼다. 실제 Supabase가 삭제된 사용자의 토큰에
`user_not_found`를 주는지는 이 시험이 확인하지 못한다.
"""

import base64
import json

import pytest
from fastapi.testclient import TestClient

from app.core import auth
from app.db import Database, Settings
from app.db.transport import Response
from app.main import app

SUB = "00000000-0000-4000-8000-0000000000a1"
SETTINGS = Settings("https://example.supabase.co", "sb_publishable_fake", "sb_secret_fake")


def _part(value) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def token(sub=SUB) -> str:
    return f"{_part({'alg': 'HS256'})}.{_part({'sub': sub})}.sig"


class _Supabase:
    def __init__(self, auth_response, jobs):
        self.auth_response, self.jobs, self.calls = auth_response, jobs, []

    async def request(self, method, path, *, headers, params, body=None):
        self.calls.append((method, path, dict(headers), dict(params)))
        return self.auth_response if path == "/auth/v1/user" else self.jobs


GONE = Response(403, {"code": 403, "error_code": "user_not_found", "msg": "User from sub claim in JWT does not exist"})


def call(monkeypatch, auth_response=GONE, jobs=Response(200, []), bearer=None):
    supabase = _Supabase(auth_response, jobs)
    database = Database(SETTINGS, transport=supabase)
    monkeypatch.setattr(auth, "get_database", lambda: database)
    res = TestClient(app, raise_server_exceptions=False).get(
        "/deletion-jobs", headers={"Authorization": "Bearer " + (token() if bearer is None else bearer)})
    return res, supabase.calls


def test_a_completed_account_job_is_reported_as_account_deleted(monkeypatch):
    res, calls = call(monkeypatch, jobs=Response(200, [{"status": "completed"}]))
    error = res.json()["error"]
    assert (res.status_code, error["code"], error["retryable"]) == (401, "ACCOUNT_DELETED", False)
    method, path, headers, params = calls[-1]
    assert (method, path) == ("GET", "/rest/v1/deletion_jobs")
    assert params["target_type"] == "eq.account" and params["target_id"] == "eq." + SUB
    assert params["select"] == "status" and params["limit"] == "1"
    assert headers["apikey"] == "sb_secret_fake" and "Authorization" not in headers  # 사용자 토큰으로 조회하지 않는다


@pytest.mark.parametrize("status", ["pending", "running", "failed"])
def test_an_unfinished_account_job_is_incomplete_not_deleted(monkeypatch, status):
    res, _ = call(monkeypatch, jobs=Response(200, [{"status": status}]))
    error = res.json()["error"]
    assert (res.status_code, error["code"], error["retryable"]) == (401, "ACCOUNT_DELETION_INCOMPLETE", True)


@pytest.mark.parametrize("body", [
    {"error_code": "user_not_found"}, {"code": "user_not_found", "message": "x"},
])
def test_both_auth_error_shapes_are_recognised(monkeypatch, body):
    res, _ = call(monkeypatch, auth_response=Response(403, body), jobs=Response(200, [{"status": "completed"}]))
    assert res.json()["error"]["code"] == "ACCOUNT_DELETED"


def test_a_deleted_login_without_a_deletion_job_is_a_plain_401(monkeypatch):
    res, _ = call(monkeypatch)
    assert (res.status_code, res.json()["error"]["code"]) == (401, "UNAUTHENTICATED")


@pytest.mark.parametrize("response", [
    Response(401, {"error_code": "bad_jwt"}), Response(403, {"error_code": "session_not_found"}), Response(401, {}),
])
def test_other_auth_failures_never_look_up_deletion_jobs(monkeypatch, response):
    res, calls = call(monkeypatch, auth_response=response, jobs=Response(200, [{"status": "completed"}]))
    assert res.json()["error"]["code"] == "UNAUTHENTICATED"
    assert [path for _, path, _, _ in calls] == ["/auth/v1/user"]


@pytest.mark.parametrize("bearer", ["opaque", "a.b.c", f"x.{_part({})}.y", f"x.{_part({'sub': 'me'})}.y",
                                    f"x.{_part(['sub'])}.y", f"x.{_part({'sub': 5})}.y"])
def test_a_token_without_a_usable_subject_is_a_plain_401(monkeypatch, bearer):
    res, calls = call(monkeypatch, jobs=Response(200, [{"status": "completed"}]), bearer=bearer)
    assert (res.status_code, res.json()["error"]["code"]) == (401, "UNAUTHENTICATED")
    assert [path for _, path, _, _ in calls] == ["/auth/v1/user"]


def test_a_job_lookup_failure_is_503_and_never_claims_completion(monkeypatch):
    res, _ = call(monkeypatch, jobs=Response(503, {}))
    assert (res.status_code, res.json()["error"]["code"]) == (503, "DB_UNAVAILABLE")
