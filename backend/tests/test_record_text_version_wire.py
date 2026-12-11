"""확정된 큰 TXT를 실제 DB HTTP 전송과 앱 조회 라우트로 읽는다."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import auth
from app.main import app

USER_ID = str(UUID(int=10))
RECORD_ID = str(UUID(int=11))
VERSION_ID = str(UUID(int=12))
AT = "2026-11-24T02:30:05Z"
MIB = 1024 * 1024


@pytest.mark.parametrize(
    ("size", "character"),
    [(16 * MIB - 1, "x"), (16 * MIB, "x"), (16 * MIB + 1, "x"), (17 * MIB, "x"), (25 * MIB, '"')],
    ids=["16mib-minus-one", "16mib", "16mib-plus-one", "17mib", "25mib-with-json-escaping"],
)
def test_confirmed_txt_is_returned_whole_through_db_transport(
    monkeypatch: pytest.MonkeyPatch, size: int, character: str,
) -> None:
    content = character * size
    confirmed = {
        "id": VERSION_ID, "record_id": RECORD_ID, "user_id": USER_ID, "revision": 2,
        "content": content, "status": "confirmed", "updated_at": AT, "confirmed_at": AT,
    }
    prior = {
        **confirmed, "id": str(UUID(int=13)), "revision": 1, "status": "superseded", "content": "이전 합성 버전",
    }
    versions = [prior, confirmed] if size == 25 * MIB else [dict(confirmed, revision=1)]

    class Postgrest(BaseHTTPRequestHandler):
        def send_json(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            match url.path:
                case "/auth/v1/user":
                    payload = {"id": USER_ID, "role": "authenticated", "is_anonymous": False}
                case "/rest/v1/deletion_jobs":
                    payload = []
                case "/rest/v1/records":
                    payload = [{"id": RECORD_ID, "user_id": USER_ID, "status": "ready"}]
                case "/rest/v1/record_text_versions":
                    position = int(params.get("offset", ["0"])[0])
                    limit = int(params.get("limit", ["100"])[0])
                    rows = [row for row in versions if "id" not in params or params["id"] == [f"eq.{row['id']}"]]
                    columns = params.get("select", ["*"])[0].split(",")
                    page = rows[position:position + limit]
                    payload = page if columns == ["*"] else [
                        {key: value for key, value in row.items() if key in columns} for row in page
                    ]
                case _:
                    self.send_error(404)
                    return
            self.send_json(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

        def do_POST(self) -> None:
            if urlsplit(self.path).path != "/rest/v1/rpc/edit_text_draft":
                self.send_error(404)
                return
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_json(400, b'{"code":"55000","message":"Text changed"}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Postgrest) as server:
        database = db.Database(db.Settings(
            f"http://127.0.0.1:{server.server_port}", "fake-public", "fake-server", allow_local_http=True,
        ))
        monkeypatch.setattr(auth, "get_database", lambda: database)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            with TestClient(app) as client:
                res = client.get(
                    f"/records/{RECORD_ID}/text-versions", headers={"Authorization": "Bearer fake-owner"},
                )
                if size in (17 * MIB, 25 * MIB):
                    headers = {"Authorization": "Bearer fake-owner"}
                    url = f"/text-versions/{VERSION_ID}"
                    edit = client.patch(url, json={"content": "수정", "expected_updated_at": AT}, headers=headers)
                    duplicate = client.post(f"{url}/confirm", headers=headers)
                    assert (edit.status_code, edit.json()["error"]["code"]) == (409, "EDIT_CONFLICT")
                    assert (duplicate.status_code, duplicate.json()["error"]["code"]) == (409, "CONFLICT")
        finally:
            server.shutdown()
            thread.join()
    assert res.status_code == 200, res.text[:240]
    items = res.json()["items"]
    assert [item["revision"] for item in items] == list(range(1, len(versions) + 1))
    assert (items[-1]["status"], items[-1]["id"], items[-1]["confirmed_at"]) == ("confirmed", VERSION_ID, AT)
    assert len(items[-1]["content"]) == size and items[-1]["content"] == content
