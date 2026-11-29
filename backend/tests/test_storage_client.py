"""Supabase Storage 클라이언트: 실제 Storage에 연결하지 않고 응답 형식 가정만 시험한다."""

import asyncio
import base64
import http.client
import json
import unittest
from unittest import mock
from datetime import datetime, timezone

from app.clients.storage import BUCKET, ObjectExists, SupabaseStorage, StorageUnavailable, _token_expiry
from app.db import Settings

SETTINGS = Settings("https://example.supabase.co", "sb_publishable_fake", "sb_secret_fake")
PATH = "00000000-0000-4000-8000-000000000001/00000000-0000-4000-8000-000000000002/original"


def jwt(payload: dict) -> str:
    part = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"x.{part}.y"


class Recorder(SupabaseStorage):
    def __init__(self, status, payload):
        super().__init__(SETTINGS)
        self.status, self.payload, self.calls = status, payload, []

    def _call(self, method, path, *, max_bytes, body=None, extra=None, truncate=False):
        self.calls.append((method, path, body, dict(extra or {})))
        raw = self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode()
        if truncate:
            return self.status, raw[:max_bytes]
        if len(raw) > max_bytes:
            raise StorageUnavailable()
        return self.status, raw


def run(coro):
    return asyncio.run(coro)


class _Response:
    """`urllib`의 응답 흉내. `read(n)`은 `http.client`처럼 연결이 끊겨도 오류 없이 짧게 돌려줄 수 있다."""

    def __init__(self, code, data, declared=None, error=None):
        self.code, self.data, self.error = code, data, error
        self.headers = {} if declared is None else {"Content-Length": str(declared)}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=None):
        if self.error is not None:
            raise self.error
        return self.data if n is None else self.data[:n]


def _call_with(response, *, truncate=False, max_bytes=100):
    opener = mock.Mock()
    opener.open.return_value = response
    with mock.patch("app.clients.storage.build_opener", return_value=opener):
        return SupabaseStorage(SETTINGS)._call("GET", "/x", max_bytes=max_bytes, truncate=truncate)


class StorageClientTests(unittest.TestCase):
    def test_signed_upload_url_is_built_from_the_relative_path_and_token_expiry(self):
        exp = 1_900_000_000
        token = jwt({"exp": exp})
        storage = Recorder(200, {"url": f"/object/upload/sign/{BUCKET}/{PATH}?token={token}", "token": token})
        signed = run(storage.create_upload(PATH, mime_type="text/plain"))
        self.assertEqual(storage.calls[0][:2], ("POST", f"/storage/v1/object/upload/sign/{BUCKET}/{PATH}"))
        self.assertTrue(signed.url.startswith(f"https://example.supabase.co/storage/v1/object/upload/sign/{BUCKET}/"))
        self.assertEqual(dict(signed.headers), {"Content-Type": "text/plain"})
        self.assertEqual(signed.expires_at, datetime.fromtimestamp(exp, tz=timezone.utc))

    def test_unreadable_token_expiry_falls_back_to_two_hours(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.assertEqual((_token_expiry("not-a-jwt", now) - now).total_seconds(), 7200)

    def test_bad_signed_upload_responses_are_unavailable(self):
        for status, payload in ((200, {"url": "/x"}), (500, {"url": "/x", "token": "t"}), (200, {"url": "ftp://h/x", "token": "t"}),
                                (200, b"not json")):
            with self.subTest(status=status), self.assertRaises(StorageUnavailable):
                run(Recorder(status, payload).create_upload(PATH, mime_type="text/plain"))

    def test_object_size_reads_size_and_treats_missing_as_none(self):
        self.assertEqual(run(Recorder(200, {"size": 42}).object_size(PATH)), 42)
        self.assertIsNone(run(Recorder(404, {"error": "not_found"}).object_size(PATH)))
        self.assertIsNone(run(Recorder(400, {"error": "not_found"}).object_size(PATH)))
        for status, payload in ((200, {"size": "42"}), (200, {"size": -1}), (200, {}), (500, {"size": 1}), (200, b"x")):
            with self.subTest(payload=payload), self.assertRaises(StorageUnavailable):
                run(Recorder(status, payload).object_size(PATH))

    def test_only_a_clear_not_found_400_means_the_original_is_missing(self):
        missing = (
            {"statusCode": "404", "error": "not_found", "message": "Object not found"},
            {"error": "NoSuchKey", "message": "The specified key does not exist."},
            {"code": "NoSuchKey"},
        )
        for payload in missing:
            with self.subTest(payload=payload):
                self.assertIsNone(run(Recorder(400, payload).object_size(PATH)))
        # 원본이 없다는 뜻이 아닌 400은 '없음'이 아니라 저장소 문제다(앱에는 503). 메시지 문구만으로는 없음으로 보지 않는다.
        for payload in ({"statusCode": "400", "error": "InvalidRequest", "message": "bad"}, {"error": "Forbidden"},
                        {"error": "InvalidRequest", "message": "Bucket not found"}, {"message": "Object not found"},
                        b"not json", [], {}):
            with self.subTest(payload=payload), self.assertRaises(StorageUnavailable):
                run(Recorder(400, payload).object_size(PATH))

    def test_a_signed_upload_for_an_existing_object_is_object_exists_not_unavailable(self):
        for payload in ({"statusCode": "400", "error": "KeyAlreadyExists", "message": "The resource already exists"},
                        {"error": "Duplicate"}, {"statusCode": "409", "error": "Conflict"}, {"code": "KeyAlreadyExists"}):
            with self.subTest(payload=payload), self.assertRaises(ObjectExists):
                run(Recorder(400, payload).create_upload(PATH, mime_type="text/plain"))
        # 다른 400은 저장소 문제다.
        for payload in ({"error": "InvalidRequest"}, {}, b"not json"):
            with self.subTest(payload=payload), self.assertRaises(StorageUnavailable):
                run(Recorder(400, payload).create_upload(PATH, mime_type="text/plain"))

    def test_a_body_that_ends_early_or_breaks_while_reading_is_unavailable(self):
        self.assertEqual(_call_with(_Response(200, b"abcdefghij", declared=10)), (200, b"abcdefghij"))
        # 선언한 길이보다 짧게 끝났다(연결이 끊김).
        with self.assertRaises(StorageUnavailable):
            _call_with(_Response(200, b"abc", declared=10))
        # 읽는 도중 HTTP 읽기 오류.
        with self.assertRaises(StorageUnavailable):
            _call_with(_Response(200, b"", declared=10, error=http.client.IncompleteRead(b"abc", 7)))
        with self.assertRaises(StorageUnavailable):
            _call_with(_Response(200, b"", error=http.client.BadStatusLine("x")))
        # 길이 헤더가 없으면(chunked 등) 길이 검사는 건너뛴다.
        self.assertEqual(_call_with(_Response(200, b"abc")), (200, b"abc"))

    def test_a_range_read_that_ends_early_is_unavailable_but_a_short_file_is_fine(self):
        self.assertEqual(_call_with(_Response(206, b"RIFF1234WAVE", declared=12), truncate=True, max_bytes=16),
                         (206, b"RIFF1234WAVE"))  # 파일이 16바이트보다 짧아 선언한 길이가 12다
        with self.assertRaises(StorageUnavailable):
            _call_with(_Response(206, b"RIFF", declared=16), truncate=True, max_bytes=16)  # 16바이트를 약속했는데 4바이트
        self.assertEqual(_call_with(_Response(200, b"0123456789ABCDEF", declared=1000), truncate=True, max_bytes=16),
                         (200, b"0123456789ABCDEF"))  # Range를 무시한 전체 응답은 앞 16바이트만 읽는다

    def test_read_object_is_bounded_and_needs_200(self):
        self.assertEqual(run(Recorder(200, b"abc").read_object(PATH, max_bytes=3)), b"abc")
        with self.assertRaises(StorageUnavailable):
            run(Recorder(200, b"abcd").read_object(PATH, max_bytes=3))
        with self.assertRaises(StorageUnavailable):
            run(Recorder(404, b"").read_object(PATH, max_bytes=3))

    def test_read_head_asks_for_a_range_and_accepts_200_or_206(self):
        storage = Recorder(206, b"RIFF1234WAVE")
        self.assertEqual(run(storage.read_head(PATH, size=16)), b"RIFF1234WAVE")
        method, path, _, extra = storage.calls[-1]
        self.assertEqual((method, path), ("GET", f"/storage/v1/object/{BUCKET}/{PATH}"))
        self.assertEqual(extra, {"Range": "bytes=0-15"})
        self.assertEqual(run(Recorder(200, b"x" * 100).read_head(PATH, size=4)), b"xxxx")  # Range를 무시해도 앞부분만
        for status in (404, 416, 500):
            with self.subTest(status=status):
                with self.assertRaises(StorageUnavailable):
                    run(Recorder(status, b"").read_head(PATH, size=16))

    def test_read_head_over_http_reads_only_the_head_even_if_the_server_ignores_range(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        seen = []
        body = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x01" * (2 * 1024 * 1024)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append(self.headers.get("Range"))
                self.send_response(200)  # Range를 무시하고 전체를 보낸다
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass  # 클라이언트가 앞부분만 읽고 닫으면 끊긴다

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            local = Settings(f"http://127.0.0.1:{server.server_port}", "sb_publishable_fake", "sb_secret_fake",
                             allow_local_http=True)
            head = run(SupabaseStorage(local).read_head(PATH, size=16))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual((head, seen), (body[:16], ["bytes=0-15"]))

    def test_object_path_segments_are_quoted_and_the_secret_key_is_a_header_only(self):
        storage = Recorder(200, {"size": 1})
        run(storage.object_size("a b/c?d/original"))
        self.assertEqual(storage.calls[0][1], f"/storage/v1/object/info/{BUCKET}/a%20b/c%3Fd/original")
        self.assertEqual(storage._headers, {"apikey": "sb_secret_fake"})  # 새 secret 키는 apikey로만 보낸다
        legacy = SupabaseStorage(Settings("https://example.supabase.co", "sb_publishable_fake", "legacy.service.jwt"))
        self.assertEqual(legacy._headers["Authorization"], "Bearer legacy.service.jwt")


if __name__ == "__main__":
    unittest.main()
