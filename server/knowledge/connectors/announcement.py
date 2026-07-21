"""Exchange announcement connector (demo + watchlist-driven)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from server.knowledge.ingest import enqueue_ingest, process_ingest_job
from server.memory import working


async def ingest_announcements(symbols: list[str] | None = None) -> list[dict[str, Any]]:
    if not symbols:
        wl = await working.list_watchlist()
        symbols = [w["symbol"] for w in wl] or ["600519"]
    results = []
    now = datetime.now(timezone.utc)
    for sym in symbols:
        title = f"{sym} 董事会决议公告（演示）"
        body = (
            f"【交易所公告演示】公司_{sym} 发布董事会决议，涉及回购与现金流安排。"
            f"标的 {sym}。本条由 announcement_crawler 演示连接器写入自动入库流水线。"
        )
        source = f"announcement:demo:{sym}:{now.date().isoformat()}"
        jid = await enqueue_ingest(
            "announcement",
            {
                "title": title,
                "body": body,
                "source": source,
                "data_asof": now.isoformat(),
                "symbols": [sym],
                "meta": {"exchange": "demo"},
            },
        )
        results.append(await process_ingest_job(jid))
    return results
