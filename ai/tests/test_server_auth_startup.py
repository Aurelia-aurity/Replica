"""AI 서버 진입점의 서비스 토큰 설정과 실제 루프백 응답을 검증한다."""

import logging
from threading import Thread

import pytest

from server_test_support import Engine, call, request
import server

TOKEN = "SYNTHETIC_STARTUP_TEST_TOKEN"


@pytest.mark.parametrize(("token", "exit_code", "auth_state"), [
    (None, 0, "blocked"),
    ("", 1, None),
    (" \t\u2003 ", 1, None),
    (TOKEN, 0, "enabled"),
])
def test_service_token_configuration_at_startup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    token: str | None, exit_code: int, auth_state: str | None,
) -> None:
    if token is None:
        monkeypatch.delenv("REPLICA_SERVICE_TOKEN", raising=False)
    else:
        monkeypatch.setenv("REPLICA_SERVICE_TOKEN", token)
    monkeypatch.setattr(server.baseline, "read_settings", lambda *_args: {"model_id": "synthetic-model"})
    monkeypatch.setattr(server, "Inference", lambda *_args: Engine())
    # main은 운영 로깅 필터를 설치한다. 시험 밖으로 필터가 남지 않게 복구한다.
    for handler in logging.getLogger().handlers:
        monkeypatch.setattr(handler, "filters", handler.filters.copy())
    monkeypatch.setenv("TQDM_DISABLE", "1")
    monkeypatch.setenv("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    observed: list[tuple[int, int, int, int]] = []

    class LoopbackServer(server.Server):
        def __init__(self, port: int, service: server.Service) -> None:
            super().__init__(0, service)

        def serve_forever(self) -> None:
            self.service.loader.join(5)
            assert self.service.ready.is_set()
            worker = Thread(target=super().serve_forever, kwargs={"poll_interval": 0.01})
            worker.start()
            try:
                port = self.server_port
                observed.append((
                    call(port, request())[0],
                    call(port, request(), headers={"Authorization": f"Bearer {TOKEN}"})[0],
                    call(port, method="GET", path="/healthz")[0],
                    call(port, method="GET", path="/readyz")[0],
                ))
            finally:
                self.shutdown()
                worker.join(5)

    monkeypatch.setattr(server, "Server", LoopbackServer)
    with caplog.at_level(logging.INFO, logger=server.LOGGER.name):
        result = server.main(["--port", "18078"])

    assert result == exit_code
    assert TOKEN not in caplog.text
    startup_logs = [record.getMessage() for record in caplog.records if "service_auth=" in record.getMessage()]
    if auth_state is None:
        assert observed == []
        assert startup_logs == []
        assert "REPLICA_SERVICE_TOKEN" in caplog.text
        assert "empty or whitespace-only" in caplog.text
        if token:
            assert token not in caplog.text
    else:
        # 토큰 없이 시작하면 어떤 Bearer를 보내도 거절한다. 상태 확인 경로는 인증 대상이 아니다.
        assert observed == [(401, 200 if auth_state == "enabled" else 401, 200, 200)]
        assert startup_logs == [f"service_auth={auth_state}"]
