"""삭제 worker를 백엔드 프로세스의 백그라운드 작업으로 돌린다 (contracts '삭제 작업의 상태와 처리 규칙').

작업을 집고(`claim`), 단계를 처리하고, 소유 토큰으로 끝내는 일은 `app.db.DeletionWorker`가 한다. 여기서는 처리할 작업이
없을 때 잠시 쉬면서 반복할 뿐이다. 오류가 나도 반복을 멈추지 않으며(작업은 DB의 소유 토큰 기한이 지나면 다시 집힌다),
로그에는 예외 종류만 남기고 경로·토큰·예외 원문은 남기지 않는다.
"""

import asyncio
import logging
from typing import Protocol

logger = logging.getLogger(__name__)


class _Worker(Protocol):
    async def run_once(self) -> dict | None: ...


async def run_forever(worker: _Worker, *, poll_seconds: float, stop: asyncio.Event) -> None:
    """`stop`이 켜질 때까지 반복한다. 작업을 하나 끝내면 쉬지 않고 바로 다음 작업을 집는다."""
    while not stop.is_set():
        try:
            job = await worker.run_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 한 번의 실패로 worker 전체가 멈추면 삭제가 영영 끝나지 않는다
            logger.error("삭제 worker 오류 type=%s code=%s", type(exc).__name__, getattr(exc, "code", None))
            job = None
        if job is not None:
            continue
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
        except asyncio.TimeoutError:
            pass
