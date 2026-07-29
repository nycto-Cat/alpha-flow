"""HTTP request timing middleware for slow-request observability."""

from __future__ import annotations

import logging
import time
from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger("alphaflow.api")


class RequestTimingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if elapsed_ms > 500.0:
            replay_procs = 0
            try:
                from server.trading.replay_process import active_replay_count

                replay_procs = active_replay_count()
            except Exception:  # noqa: BLE001
                pass
            logger.warning(
                "slow_request path=%s method=%s ms=%.1f status=%s replay_procs=%d",
                request.url.path,
                request.method,
                elapsed_ms,
                response.status_code,
                replay_procs,
            )
        return response
