"""Exercise record response validation through the HTTP server's real exception logger."""
import logging
import socket
import traceback
from threading import Thread
from uuid import uuid4

import httpx
import pytest
import uvicorn

from app.core.auth import get_user_db
from app.main import app


@pytest.mark.parametrize("listing", [False, True], ids=["detail", "list"])
def test_invalid_record_logs_no_filename(listing, monkeypatch, caplog):
    marker = "synthetic-private-filename.txt"
    row = {"id": str(uuid4()), "persona_id": str(uuid4()), "kind": "text", "original_name": marker,
           "mime_type": "text/plain", "status": "ready", "created_at": "2026-01-01T00:00:00Z",
           "updated_at": "2026-01-01T00:00:00Z"}

    class Records:
        async def get_record(self, record_id):
            return dict(row)

        async def list_records(self, **page):
            return [dict(row)]

        async def get_record_reflection(self, record_id):
            return "pending"

    monkeypatch.setitem(app.dependency_overrides, get_user_db, Records)
    caplog.set_level(logging.ERROR)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="off", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", trust_env=False, timeout=5) as client:
                path = "/records" if listing else f"/records/{row['id']}"
                valid = client.get(path)
                assert valid.status_code == 200
                item = valid.json()["items"][0] if listing else valid.json()
                assert item["original_name"] == marker and item["reflection_status"] == "pending"
                del row["updated_at"]
                invalid = client.get(path)
                assert invalid.status_code == 500 and marker not in invalid.text
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    assert not thread.is_alive()
    errors = [r.exc_info[1] for r in caplog.records if r.name == "uvicorn.error" and r.exc_info]
    assert len(errors) == 1 and "updated_at" in str(errors[0])
    assert any(r.name == "app.core.errors" for r in caplog.records)
    assert all(marker not in text for text in (
        str(errors[0]), repr(errors[0]), "".join(traceback.format_exception(errors[0])), caplog.text))


def test_record_list_omits_record_deleted_during_reflection_lookup(monkeypatch):
    from fastapi.testclient import TestClient

    from app.db import NotFoundError

    keep, deleted = (str(uuid4()) for _ in range(2))
    common = {"persona_id": str(uuid4()), "kind": "text", "original_name": "fixture.txt",
              "mime_type": "text/plain", "status": "ready", "created_at": "2026-01-01T00:00:00Z",
              "updated_at": "2026-01-01T00:00:00Z"}
    records = {identifier: {**common, "id": identifier} for identifier in (deleted, keep)}

    class Records:
        async def list_records(self, **page):
            listed = list(records.values())
            del records[deleted]
            return listed

        async def get_record_reflection(self, record_id):
            if record_id not in records:
                raise NotFoundError(code="P0002")
            return "reflected"

    monkeypatch.setitem(app.dependency_overrides, get_user_db, Records)
    with TestClient(app) as client:
        response = client.get("/records")
    assert response.status_code == 200
    assert [(row["id"], row["reflection_status"]) for row in response.json()["items"]] == [(keep, "reflected")]
