"""Data freshness helpers for research + chat warnings (plan §7.4)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from server.config import get_settings
from server.storage.db import get_session_factory
from server.storage.models import DataSourceStatus


async def list_source_status() -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(DataSourceStatus))).scalars().all()
    now = datetime.now(timezone.utc)
    settings = get_settings()
    items: list[dict[str, Any]] = []
    any_stale = False
    for r in rows:
        asof = r.last_data_asof
        if asof and asof.tzinfo is None:
            asof = asof.replace(tzinfo=timezone.utc)
        age = (now - asof).total_seconds() / 60.0 if asof else None
        thr = r.threshold_min or (
            settings.freshness_quote_min
            if r.category in ("quote", "fundamental")
            else settings.freshness_news_min
        )
        status = r.status
        if age is not None and age > thr:
            status = "stale" if status != "down" else status
        if status in ("stale", "down"):
            any_stale = True
        items.append(
            {
                "source": r.source,
                "category": r.category,
                "last_success_at": r.last_success_at.isoformat() if r.last_success_at else None,
                "last_data_asof": asof.isoformat() if asof else None,
                "threshold_min": thr,
                "status": status,
                "age_minutes": round(age, 1) if age is not None else None,
                "detail": dict(r.detail or {}),
            }
        )
    return {
        "items": items,
        "any_stale": any_stale,
        "updated_at": now.isoformat(),
        "warning": "数据可能过期" if any_stale else None,
    }


async def is_data_stale() -> bool:
    data = await list_source_status()
    return bool(data.get("any_stale"))
