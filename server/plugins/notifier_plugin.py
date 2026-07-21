"""Notifier plugin (active) — WS hub status tool."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler
from server.plugins.notifier import notifier

_LAST_SUCCESS: datetime | None = None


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
