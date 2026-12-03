"""Loopback regression for closing an early HTTP response with pending input."""
import json
import select
import socket
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from server_test_support import serving
import server
from http_contract import JSON


class EarlyConnectionCloseTests(TestCase):
    def test_unready_response_drains_pending_input(self) -> None:
        self.assert_early_close_drains("GET /readyz", 503, {"ready": False})

    def test_forbidden_response_drains_pending_input(self) -> None:
        self.assert_early_close_drains("POST /v1/persona/generate", 403, {
            "request_id": None,
            "error": {"code": "SERVICE_FORBIDDEN", "message": "서비스 호출 권한이 없습니다."},
        })

    def assert_early_close_drains(self, request_line: str, status: int, expected: JSON) -> None:
        entered, pending = Event(), Event()
        at_close: list[bytes] = []
        respond = server.Handler.respond
        close_request = server.Server.close_request

        def wait_for_body(handler: server.Handler, response_status: int, body: JSON) -> None:
            # Send the body only after header parsing, so it cannot be buffered by rfile.
            entered.set()
            connection = handler.connection
            if select.select([connection], [], [], 5)[0] and connection.recv(1, socket.MSG_PEEK):
                pending.set()
            respond(handler, response_status, body)

        def observe_close(httpd: server.Server, request: socket.socket) -> None:
            # Observe the real receive queue without draining it or relying on a TCP reset.
            try:
                if select.select([request], [], [], 5)[0]:
                    at_close.append(request.recv(1, socket.MSG_PEEK))
            finally:
                close_request(httpd, request)

        with (
            patch.object(server.Handler, "respond", wait_for_body),
            patch.object(server.Server, "close_request", observe_close),
            serving(server.Service(auth=lambda _: 403), join_handlers=True) as port,
            socket.create_connection(("127.0.0.1", port), timeout=5) as client,
        ):
            client.sendall(f"{request_line} HTTP/1.1\r\nHost: localhost\r\n"
                           "Content-Length: 4\r\n\r\n".encode("ascii"))
            self.assertTrue(entered.wait(5), "the server did not reach the early response")
            client.sendall(b"null")
            client.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as stream:
                response = stream.read()

        self.assertTrue(pending.is_set(), "the server did not observe the pending body")
        self.assertEqual(at_close, [b""], "request bytes remained at close or EOF was not observed")
        headers, payload = response.split(b"\r\n\r\n", 1)
        self.assertEqual(int(headers.split(b" ", 2)[1]), status)
        self.assertEqual(json.loads(payload), expected)
