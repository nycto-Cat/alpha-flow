"""Plugins REST API (M6)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from server.config import get_settings
from server.core.tools import demo_tools_enabled, run_tool
from server.market.data_reconcile import latest_reconcile_reports, run_startup_reconcile
from server.plugins.registry import (
    freshness_by_category,
    get_plugin,
    get_plugins,
    list_plugins_public,
    plugin_public_dict,
)
from server.research import freshness as freshness_svc
from server.storage.db import get_session_factory
from server.storage.models import DataSourceStatus

router = APIRouter(prefix="/api", tags=["plugins"])


def _quote_item(symbol: str) -> dict[str, Any]:
    tr = run_tool("query_quote", {"symbol": symbol})
    data = tr.data if isinstance(tr.data, dict) else {}
    source = str(tr.source or "")
    return {
        "symbol": str(data.get("symbol") or symbol),
        "name": data.get("name"),
        "last": data.get("last"),
        "change_pct": data.get("change_pct"),
        "open": data.get("open"),
        "high": data.get("high"),
        "low": data.get("low"),
        "volume": data.get("volume"),
        "pe": data.get("pe"),
        "pb": data.get("pb"),
        "source": source,
        "data_asof": tr.data_asof.isoformat() if tr.data_asof else None,
        "demo": source.startswith("alphaflow.demo."),
        "ok": "error" not in data,
        "error": data.get("error"),
        "summary": tr.summary,
    }


@router.get("/quotes")
async def api_quotes(
    symbols: str = Query(..., min_length=1, description="Comma-separated symbols"),
) -> dict[str, Any]:
    """Batch live quotes via registered query_quote (akshare or demo).

    Prefer GET /api/stocks/snapshots for Dashboard watchlist (DB, ~ms).
    This endpoint stays for live refresh / agent tools; symbols run concurrently.
    """
    syms = [s.strip() for s in symbols.split(",") if s.strip()][:40]
    if not syms:
        raise HTTPException(400, "symbols required")

    sem = asyncio.Semaphore(6)

    def _one(sym: str) -> dict[str, Any]:
        return _quote_item(sym)

    async def _run(sym: str) -> dict[str, Any]:
        async with sem:
            return await asyncio.to_thread(_one, sym)

    items = list(await asyncio.gather(*[_run(s) for s in syms]))
    return {
        "items": items,
        "count": len(items),
        "any_demo": any(bool(i.get("demo")) for i in items),
        "demo_tools_enabled": demo_tools_enabled(),
    }


@router.get("/plugins")
async def api_list_plugins() -> dict[str, Any]:
    get_plugins()  # ensure tools synced
    items = await asyncio.to_thread(list_plugins_public)
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        by_cat.setdefault(it["category"], []).append(it)
    return {"items": items, "count": len(items), "by_category": by_cat}


@router.get("/plugins/{name}")
async def api_get_plugin(name: str) -> dict[str, Any]:
    p = get_plugin(name)
    if p is None:
        raise HTTPException(404, "plugin not found")
    return plugin_public_dict(p)


@router.post("/plugins/{name}/healthcheck")
async def api_plugin_health(name: str) -> dict[str, Any]:
    p = get_plugin(name)
    if p is None:
        raise HTTPException(404, "plugin not found")
    try:
        ok = await asyncio.to_thread(p.healthcheck)
        err = None
    except Exception as exc:  # noqa: BLE001
        ok = False
        err = str(exc)
    fr = await asyncio.to_thread(p.freshness)
    return {
        "name": name,
        "ok": ok,
        "error": err,
        "freshness": fr.model_dump(mode="json"),
        "missing_env": p.missing_env(),
    }


@router.post("/plugins/qlib_bridge/update")
async def api_qlib_bridge_update() -> dict[str, Any]:
    """Manual incremental qlib dataset update (same path as 18:35 job)."""
    get_plugins(force=False)
    p = get_plugin("qlib_bridge")
    if p is None:
        raise HTTPException(404, "plugin not found")
    from server.plugins.qlib_bridge import update_dataset_incremental

    result = await asyncio.to_thread(update_dataset_incremental)
    fr = await asyncio.to_thread(p.freshness)
    return {
        "name": "qlib_bridge",
        "ok": bool(result.get("ok")),
        "skipped": bool(result.get("skipped")),
        "message": result.get("message") or ("ok" if result.get("ok") else "failed"),
        "result": result,
        "freshness": fr.model_dump(mode="json"),
    }


@router.get("/freshness")
async def api_freshness() -> dict[str, Any]:
    """Dashboard top bar + plugins page shared freshness view."""
    cats = await asyncio.to_thread(freshness_by_category)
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
            trading_day = cat in ("compute", "dataset")
            thr = best.threshold_min or (
                0
                if trading_day
                else (
                    settings.freshness_quote_min
                    if cat in ("quote", "fundamental")
                    else settings.freshness_news_min
                )
            )
            status = best.status
            # Trading-day datasets use calendar gap status from the plugin/job —
            # do not overwrite with wall-clock minute age.
            if (
                not trading_day
                and age is not None
                and age > thr
                and status == "fresh"
            ):
                status = "stale"
            info["status"] = status
            info["age_minutes"] = (
                None
                if trading_day
                else (round(age, 1) if age is not None else info.get("age_minutes"))
            )
            info["last_data_asof"] = asof.isoformat() if asof else info.get("last_data_asof")
            info["from_job"] = True
    return {
        "categories": list(cats.values()),
        "updated_at": now.isoformat(),
    }


@router.get("/freshness/detail")
async def api_freshness_detail(
    category: str = Query(..., min_length=1, description="quote|news|announcement|fundamental|dataset"),
) -> dict[str, Any]:
    detail = await freshness_svc.category_detail(category)
    if detail is None:
        raise HTTPException(400, f"unknown category: {category}")
    return detail


@router.get("/freshness/reconcile")
async def api_freshness_reconcile() -> dict[str, Any]:
    """Latest full-range integrity reports for stock_daily / qlib (dataset tab)."""
    return await latest_reconcile_reports()


@router.post("/freshness/reconcile")
async def api_freshness_reconcile_run(
    fill: bool = Query(True, description="Whether to auto-fill recent holes"),
) -> dict[str, Any]:
    """Manual trigger: full-range audit + optional hole fill (may take minutes)."""
    return await run_startup_reconcile(fill=fill, publish=True)
