"""rss_news — thin AlphaFlowPlugin wrapping knowledge/connectors/rss.

Implementation stays in connectors; this module only registers tools /
healthcheck / freshness into the plugin system.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None
_LAST_DETAIL: str = "未抓取"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _touch(*, asof: datetime | None = None, detail: str = "") -> None:
    global _LAST_SUCCESS, _LAST_ASOF, _LAST_DETAIL
    _LAST_SUCCESS = _now()
    _LAST_ASOF = asof or _LAST_SUCCESS
    if detail:
        _LAST_DETAIL = detail


def _run_async(async_fn, *args: Any, **kwargs: Any) -> Any:
    def _runner() -> Any:
        return asyncio.run(async_fn(*args, **kwargs))

    try:
        asyncio.get_running_loop()
        running = True
    except RuntimeError:
        running = False
    if running:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(_runner).result(timeout=120)
    return _runner()


def fetch_rss(url: str = "", limit: int = 10, **_extra: Any) -> ToolResult:
    """Fetch RSS items (no ingest). Delegates to knowledge.connectors.rss.fetch_rss."""
    from server.knowledge.connectors import rss as rss_conn

    feed = str(url or _extra.get("feed") or "").strip()
    if not feed:
        return ToolResult(
            data={"error": "missing url", "items": []},
            summary="fetch_rss 缺少 url",
            source="plugin.rss_news.fetch_rss",
            data_asof=_now(),
        )
    try:
        items = _run_async(rss_conn.fetch_rss, feed, limit=int(limit or 10))
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={"error": str(exc), "url": feed, "items": []},
            summary=f"RSS 抓取失败：{exc}",
            source="plugin.rss_news.fetch_rss",
            data_asof=_now(),
        )
    _touch(detail=f"fetch ok n={len(items)} feed={feed[:80]}")
    return ToolResult(
        data={"url": feed, "items": items, "count": len(items)},
        summary=f"RSS 抓取 {len(items)} 条：{feed[:60]}",
        source="plugin.rss_news.fetch_rss",
        data_asof=_LAST_ASOF,
    )


def ingest_rss(url: str = "", limit: int = 10, **_extra: Any) -> ToolResult:
    """Fetch + enqueue ingest pipeline. Delegates to connectors.rss.ingest_rss."""
    from server.knowledge.connectors import rss as rss_conn

    feed = str(url or _extra.get("feed") or "").strip()
    if not feed:
        return ToolResult(
            data={"error": "missing url", "results": []},
            summary="ingest_rss 缺少 url",
            source="plugin.rss_news.ingest_rss",
            data_asof=_now(),
        )
    try:
        results = _run_async(rss_conn.ingest_rss, feed, limit=int(limit or 10))
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={"error": str(exc), "url": feed, "results": []},
            summary=f"RSS 入库失败：{exc}",
            source="plugin.rss_news.ingest_rss",
            data_asof=_now(),
        )
    ok_n = sum(1 for r in results if isinstance(r, dict) and r.get("ok") is not False and not r.get("error"))
    fail_n = len(results) - ok_n
    _touch(detail=f"ingest ok={ok_n} fail={fail_n} feed={feed[:80]}")
    return ToolResult(
        data={"url": feed, "results": results, "ok": ok_n, "fail": fail_n},
        summary=f"RSS 入库成功 {ok_n} / 失败 {fail_n}：{feed[:60]}",
        source="plugin.rss_news.ingest_rss",
        data_asof=_LAST_ASOF,
    )


class RssNewsPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="rss_news",
        version="1.0.0",
        category="news",
        description="财经新闻 RSS 聚合（封装 knowledge/connectors/rss）",
        env_keys=[],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="fetch_rss",
                description="抓取 RSS feed 条目（不入库）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "limit": {"type": "integer", "default": 10},
                    },
                    "required": ["url"],
                },
            ),
            Tool(
                name="ingest_rss",
                description="抓取 RSS 并写入知识库入库流水线。",
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "limit": {"type": "integer", "default": 10},
                    },
                    "required": ["url"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {"fetch_rss": fetch_rss, "ingest_rss": ingest_rss}

    def healthcheck(self) -> bool:
        try:
            from server.knowledge.connectors import rss as rss_conn

            return callable(rss_conn.fetch_rss) and callable(rss_conn.ingest_rss)
        except Exception:  # noqa: BLE001
            return False

    def freshness(self) -> FreshnessReport:
        if not self.healthcheck():
            return FreshnessReport(
                source="plugin.rss_news",
                category="news",
                status="down",
                detail="connectors.rss 不可用",
            )
        status = "fresh" if _LAST_SUCCESS else "n/a"
        return FreshnessReport(
            source="plugin.rss_news",
            category="news",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=_LAST_ASOF,
            status=status,
            detail=_LAST_DETAIL if _LAST_SUCCESS else "active；实现位于 knowledge/connectors/rss",
        )
