"""App settings REST API (research / news group hot-updates)."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.knowledge import rss_settings as rss_svc
from server.knowledge.connectors import rss as rss_conn
from server.research import app_settings as settings_svc
from server.research.date_window import (
    DEFAULT_LOOKBACK_YEARS,
    default_research_window,
    resolve_research_window,
    window_to_iso,
)

router = APIRouter(prefix="/api", tags=["settings"])


class FactorEvalWindowBody(BaseModel):
    start: str | None = None
    end: str | None = None
    lookback_years: int = Field(default=DEFAULT_LOOKBACK_YEARS, ge=1, le=10)


class RssFeedsBody(BaseModel):
    rsshub_base: str = Field(default=rss_svc.DEFAULT_RSSHUB_BASE)
    per_feed_limit: int = Field(default=rss_svc.DEFAULT_PER_FEED_LIMIT, ge=1, le=50)
    feeds: list[dict[str, Any]] = Field(default_factory=list)


class RssTestBody(BaseModel):
    url: str = Field(..., min_length=1)


class SettingUpsertBody(BaseModel):
    key: str
    value: dict[str, Any] = Field(default_factory=dict)
    group: str = "general"
    label: str = ""


class TradingConsultBody(BaseModel):
    consult_enabled: bool | None = None
    consult_top_n: int | None = Field(default=None, ge=3, le=10)


@router.get("/settings")
async def api_list_settings(group: str | None = None) -> dict[str, Any]:
    return await settings_svc.list_settings(group=group)


@router.get("/settings/research/factor-eval-window")
async def api_get_factor_eval_window() -> dict[str, Any]:
    cfg = await settings_svc.get_factor_eval_window_config()
    start_iso, end_iso, resolved = await settings_svc.resolve_factor_eval_job_window()
    return {
        "key": settings_svc.KEY_FACTOR_EVAL_WINDOW,
        "group": settings_svc.GROUP_RESEARCH,
        "value": cfg,
        "resolved": {"start": start_iso, "end": end_iso, **{k: v for k, v in resolved.items() if k.startswith("resolved")}},
    }


@router.put("/settings/research/factor-eval-window")
async def api_put_factor_eval_window(body: FactorEvalWindowBody) -> dict[str, Any]:
    return await settings_svc.save_factor_eval_window(
        start=body.start,
        end=body.end,
        lookback_years=body.lookback_years,
    )


@router.get("/settings/news/rss-feeds")
async def api_get_rss_feeds() -> dict[str, Any]:
    cfg = await rss_svc.get_rss_config()
    statuses = await rss_svc.list_rss_feed_statuses()
    return {
        "key": rss_svc.KEY_RSS_FEEDS,
        "group": rss_svc.GROUP_NEWS,
        "label": rss_svc.LABEL_RSS_FEEDS,
        "value": cfg,
        "recommended": rss_svc.recommended_feeds(cfg.get("rsshub_base")),
        "feed_statuses": statuses,
    }


@router.put("/settings/news/rss-feeds")
async def api_put_rss_feeds(body: RssFeedsBody) -> dict[str, Any]:
    try:
        saved = await rss_svc.save_rss_config(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    statuses = await rss_svc.list_rss_feed_statuses()
    return {
        **saved,
        "recommended": rss_svc.recommended_feeds(
            (saved.get("value") or {}).get("rsshub_base")
        ),
        "feed_statuses": statuses,
    }


@router.post("/settings/news/rss-feeds/test")
async def api_test_rss_feed(body: RssTestBody) -> dict[str, Any]:
    url = (body.url or "").strip()
    if not url.startswith(("http://", "https://")):
        return {
            "ok": False,
            "latency_ms": 0,
            "item_count": 0,
            "error": "url 必须以 http:// 或 https:// 开头",
        }
    t0 = time.perf_counter()
    try:
        items = await rss_conn.fetch_rss(url, limit=3)
        latency = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": True,
            "latency_ms": latency,
            "item_count": len(items),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        latency = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "latency_ms": latency,
            "item_count": 0,
            "error": str(exc)[:500],
        }


@router.get("/settings/trading/consult")
async def api_get_trading_consult() -> dict[str, Any]:
    from server.trading import auto_config as acfg
    from server.trading.consult_settings import resolve_consult_config

    cfg = await acfg.get_auto_config()
    resolved = await resolve_consult_config(cfg)
    return {
        "key": acfg.KEY_TRADING_AUTO,
        "group": acfg.GROUP_TRADING,
        "label": acfg.LABEL_TRADING_AUTO,
        "value": {
            "consult_enabled": bool(cfg.get("consult_enabled", True)),
            "consult_top_n": int(cfg.get("consult_top_n") or 10),
        },
        "resolved": resolved,
    }


@router.put("/settings/trading/consult")
async def api_put_trading_consult(body: TradingConsultBody) -> dict[str, Any]:
    from server.trading import auto_config as acfg
    from server.trading.consult_settings import resolve_consult_config

    payload: dict[str, Any] = {}
    if body.consult_enabled is not None:
        payload["consult_enabled"] = body.consult_enabled
    if body.consult_top_n is not None:
        payload["consult_top_n"] = body.consult_top_n
    if not payload:
        raise HTTPException(400, "no consult fields to update")
    saved = await acfg.save_auto_config(payload)
    cfg = dict(saved.get("value") or {})
    resolved = await resolve_consult_config(cfg)
    return {
        **saved,
        "resolved": resolved,
    }


@router.put("/settings/{key}")
async def api_put_setting(key: str, body: SettingUpsertBody) -> dict[str, Any]:
    if body.key and body.key != key:
        raise HTTPException(400, "key mismatch")
    return await settings_svc.upsert_setting(
        key, body.value, group=body.group, label=body.label
    )


@router.get("/research/default-window")
async def api_default_research_window(
    start: str | None = None,
    end: str | None = None,
    lookback_years: int = DEFAULT_LOOKBACK_YEARS,
) -> dict[str, Any]:
    """Resolve call-level research window (no .env; trading calendar defaults)."""
    if start is None and end is None:
        s, e = default_research_window(lookback_years=lookback_years)
    else:
        s, e = resolve_research_window(start, end, lookback_years=lookback_years)
    start_iso, end_iso = window_to_iso(s, e)
    return {
        "start": start_iso,
        "end": end_iso,
        "lookback_years": lookback_years,
        "source": "trading_calendar" if start is None and end is None else "params",
    }
