"""Notifier plugin — WebSocket broadcast for proactive messages (plan §3 / M5)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class NotifierHub:
    """In-process WS fan-out. Clients subscribe on /ws/notify."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)
        logger.info("notifier client connected (%d)", len(self._clients))

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, event: dict[str, Any]) -> int:
        async with self._lock:
            clients = list(self._clients)
        dead: list[WebSocket] = []
        sent = 0
        for ws in clients:
            try:
                await ws.send_json(event)
                sent += 1
            except Exception:  # noqa: BLE001
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._clients.discard(ws)
        return sent

    @property
    def client_count(self) -> int:
        return len(self._clients)


notifier = NotifierHub()
