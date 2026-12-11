from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.auth import get_user_db
from app.core.config import Settings, get_settings
from app.db import NotFoundError
from app.main import app


def test_profile_receipt_round_trip_and_hidden_owner(monkeypatch):
    owner, persona, operation = (str(uuid4()) for _ in range(3))
    stamp = datetime.now(UTC).isoformat()
    received = []
    skip = {"stage": "analyze", "node_id": str(uuid4()), "request_id": str(uuid4()),
            "label": "INFERENCE_FAILED", "http_status": 500,
            "utterances": [{"utterance_id": str(uuid4()), "record_id": str(uuid4())}]}

    class ScopedDB:
        user_id = owner

        async def has_open_account_deletion(self):
            return False

        async def _rpc(self, name, **args):
            if args["p_persona_id"] != persona:
                raise NotFoundError()
            if name == "enqueue_personalization_job":
                received.append(args["p_operation_id"])
                return {"job": {"operation_id": operation, "persona_id": persona, "user_id": owner,
                                "generation": 7}, "created": len(received) == 1}
            assert name == "get_personalization_status"
            return {"profile": None, "profile_state": "building" if received else "none",
                    "analysis": {"operation_id": operation, "attempt": None, "started_at": stamp,
                                 "updated_at": stamp, "status": "running", "error_code": None, "skips": [skip]} if received else None}

    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: Settings(profile_job_timeout_seconds=60))
    path = f"/personas/{persona}/style-profile"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        monkeypatch.setitem(app.dependency_overrides, get_user_db, ScopedDB)
        assert client.get(path).json() == {"profile": None, "profile_state": "none", "analysis": None}
        assert client.get(f"/personas/{uuid4()}/style-profile").status_code == 404
        assert client.post(path + "/analysis", json={"user_id": owner}).status_code == 422
        for code in (202, 200):
            result = client.post(path + "/analysis", json={"operation_id": operation})
            assert result.status_code == code
            assert result.json() == client.get(path).json()["analysis"]
            assert set(result.json()) == {"operation_id", "attempt", "started_at", "updated_at", "status", "error_code", "skips"}
            assert result.json()["skips"] == [skip]
        assert received == [operation, operation]
        assert client.post(path + "/analysis").status_code == 200
        assert received[-1] is None
