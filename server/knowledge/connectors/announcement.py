"""Exchange announcement connector — cninfo-backed ingest for watchlist/positions."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from server.core.tools import run_tool
from server.memory import working
from server.plugins.announcement_crawler import fetch_announcement_pdf, is_major_announcement

logger = logging.getLogger(__name__)


async def ingest_announcements(
    symbols: list[str] | None = None,
    *,
    days: int = 7,
    auto_pdf: bool = True,
    max_pdf_per_symbol: int = 3,
) -> list[dict[str, Any]]:
    """Query recent announcements and optionally ingest PDFs for new items."""
    if not symbols:
        wl = await working.list_watchlist()
        pos = await working.list_positions()
        symbols = sorted(
            {
                *(w["symbol"] for w in wl if w.get("symbol")),
                *(p["symbol"] for p in pos if p.get("symbol")),
            }
        )
    if not symbols:
        # No watchlist/positions and no explicit symbols — do not fetch a demo ticker.
        return []

    results: list[dict[str, Any]] = []
    for sym in symbols:
        tr = await asyncio.to_thread(run_tool, "query_announcements", {"symbol": sym, "days": days})
        items = list((tr.data or {}).get("items") or [])
        entry: dict[str, Any] = {
            "symbol": sym,
            "count": len(items),
            "summary": tr.summary,
            "source": tr.source,
            "ok": tr.source != "announcement.unavailable",
            "items": items,
            "ingested": [],
            "major": [x for x in items if is_major_announcement(x)],
        }
        if auto_pdf and entry["ok"]:
            for it in items[:max_pdf_per_symbol]:
                pdf = it.get("pdf_url")
                if not pdf:
                    continue
                try:
                    pdf_tr = fetch_announcement_pdf(
                        str(pdf),
                        symbol=sym,
                        title=str(it.get("title") or ""),
                    )
                    entry["ingested"].append(
                        {
                            "title": it.get("title"),
                            "source": pdf_tr.source,
                            "summary": pdf_tr.summary,
                            "data": pdf_tr.data,
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.info("pdf ingest soft-fail %s: %s", sym, exc)
        results.append(entry)
    return results


async def watchlist_and_position_symbols() -> list[str]:
    wl = await working.list_watchlist()
    pos = await working.list_positions()
    return sorted(
        {
            *(str(w["symbol"]) for w in wl if w.get("symbol")),
            *(str(p["symbol"]) for p in pos if p.get("symbol")),
        }
    )
