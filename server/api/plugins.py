"""Plugins REST API (M6)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from server.config import get_settings
from server.plugins.registry import (
    freshness_by_category,
    get_plugin,
    get_plugins,
    list_plugins_public,
)
from server.storage.db import get_session_factory
from server.storage.models import DataSourceStatus

router = APIRouter(prefix="/api", tags=["plugins"])


@router.get("/plugins")
async def api_list_plugins() -> dict[str, Any]:
    get_plugins()  # ensure tools synced
    items = list_plugins_public()
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        by_cat.setdefault(it["category"], []).append(it)
    return {"items": items, "count": len(items), "by_category": by_cat}


@router.get("/plugins/{name}")
async def api_get_plugin(name: str) -> dict[str, Any]:
    p = get_plugin(name)
    if p is None:
        raise HTTPException(404, "plugin not found")
    from server.plugins.registry import plugin_public_dict

    return plugin_public_dict(p)


@router.post("/plugins/{name}/healthcheck")
async def api_plugin_health(name: str) -> dict[str, Any]:
    p = get_plugin(name)
    if p is None:
        raise HTTPException(404, "plugin not found")
    try:
        ok = p.healthcheck()
        err = None
    except Exception as exc:  # noqa: BLE001
        ok = False
        err = str(exc)
    fr = p.freshness()
    return {
        "name": name,
        "ok": ok,
        "error": err,
        "freshness": fr.model_dump(mode="json"),
        "missing_env": p.missing_env(),
    }


@router.get("/freshness")
async def api_freshness() -> dict[str, Any]:
    """Dashboard top bar + plugins page shared freshness view."""
    cats = freshness_by_category()
    # Merge PG data_source_status if present (from freshness job)
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(DataSourceStatus))).scalars().all()
    pg_by_cat: dict[str, list[DataSourceStatus]] = {}
    for r in rows:
        pg_by_cat.setdefault(r.category, []).append(r)

    settings = get_settings()
    now = datetime.now(timezone.utc)
    for cat, info in cats.items():
        pg_rows = pg_by_cat.get(cat) or []
        if pg_rows:
            # Prefer freshest PG row for age display
            best = max(
                pg_rows,
                key=lambda x: x.last_data_asof or datetime.min.replace(tzinfo=timezone.utc),
            )
            asof = best.last_data_asof
            if asof and asof.tzinfo is None:
                asof = asof.replace(tzinfo=timezone.utc)
            age = (now - asof).total_seconds() / 60.0 if asof else None
            thr = best.threshold_min or (
                settings.freshness_quote_min if cat in ("quote", "fundamental") else settings.freshness_news_min
            )
            status = best.status
            if age is not None and age > thr and status == "fresh":
                status = "stale"
            info["status"] = status
            info["age_minutes"] = round(age, 1) if age is not None else info.get("age_minutes")
            info["last_data_asof"] = asof.isoformat() if asof else info.get("last_data_asof")
            info["from_job"] = True
    return {
        "categories": list(cats.values()),
        "updated_at": now.isoformat(),
    }
