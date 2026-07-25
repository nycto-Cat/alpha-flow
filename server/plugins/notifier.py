"""Notifier plugin — WebSocket hub + AlphaFlowPlugin registration.

Merged from former notifier.py (hub) + notifier_plugin.py (plugin wrapper).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket

from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

logger = logging.getLogger(__name__)

_LAST_SUCCESS: datetime | None = None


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


def mark_notifier_activity() -> None:
    global _LAST_SUCCESS
    _LAST_SUCCESS = datetime.now(timezone.utc)


def notifier_status(**_kw: Any) -> ToolResult:
    mark_notifier_activity()
    now = datetime.now(timezone.utc)
    data = {"clients": notifier.client_count, "ok": True}
    return ToolResult(
        data=data,
        summary=f"notifier 在线客户端 {data['clients']}",
        source="plugin.notifier.status",
        data_asof=now,
    )


class NotifierPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="notifier",
        version="1.0.0",
        category="notify",
        description="平台内推送 / WebSocket 广播（主动消息）",
        env_keys=[],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="notifier_status",
                description="查询推送通道状态（客户端数）。",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {"notifier_status": notifier_status}

    def healthcheck(self) -> bool:
        return True

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.notifier",
            category="notify",
            last_success_at=_LAST_SUCCESS or datetime.now(timezone.utc),
            last_data_asof=_LAST_SUCCESS,
            status="fresh",
            detail=f"WS clients={notifier.client_count}",
        )
