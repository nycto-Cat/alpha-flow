"""Stocks market center API."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from server.market import index_spot as index_spot_svc
from server.market import overview as overview_svc
from server.market import snapshots as snap

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["stocks"])


@router.get("/indices/spot")
async def api_indices_spot() -> dict[str, Any]:
    """Watch-list index spot: EM → Sina(s_) → Tencent (index-only APIs)."""
    try:
        return await asyncio.to_thread(index_spot_svc.fetch_watch_indices)
    except Exception as exc:  # noqa: BLE001
        logger.warning("indices/spot failed: %s", exc)
        raise HTTPException(502, f"index spot failed: {exc}") from exc


@router.get("/stocks")
async def api_list_stocks(
    keyword: str | None = None,
    industry: str | None = None,
    boards: str | None = Query(None, description="comma-separated board names"),
    tags: str | None = Query(None, description="comma-separated tag names"),
    change_pct_min: float | None = None,
    change_pct_max: float | None = None,
    turnover_rate_min: float | None = None,
    turnover_rate_max: float | None = None,
    market_cap_min: float | None = None,
    market_cap_max: float | None = None,
    pe_min: float | None = None,
    pe_max: float | None = None,
    pb_min: float | None = None,
    pb_max: float | None = None,
    volume_ratio_min: float | None = None,
    volume_ratio_max: float | None = None,
    sort: str = Query("change_pct"),
    order: str = Query("desc"),
    page: int = Query(1, ge=1),
    size: int = Query(100, ge=1, le=500),
    as_of: str | None = Query(None, description="YYYY-MM-DD for stock_daily EOD; omit for live snapshot"),
    skip_refresh: bool = Query(
        False,
        description="Skip ensure_fresh kick (quiet UI polls / enrichment reload)",
    ),
) -> dict[str, Any]:
    board_list = [x.strip() for x in (boards or "").split(",") if x.strip()] or None
    tag_list = [x.strip() for x in (tags or "").split(",") if x.strip()] or None
    return await snap.list_stocks(
        keyword=keyword,
        industry=industry,
        boards=board_list,
        tags=tag_list,
        change_pct_min=change_pct_min,
        change_pct_max=change_pct_max,
        turnover_rate_min=turnover_rate_min,
        turnover_rate_max=turnover_rate_max,
        market_cap_min=market_cap_min,
        market_cap_max=market_cap_max,
        pe_min=pe_min,
        pe_max=pe_max,
        pb_min=pb_min,
        pb_max=pb_max,
        volume_ratio_min=volume_ratio_min,
        volume_ratio_max=volume_ratio_max,
        sort=sort,
        order=order,
        page=page,
        size=size,
        as_of=as_of,
        skip_refresh=skip_refresh,
    )


@router.get("/stocks/trade-dates")
async def api_trade_dates(limit: int = Query(60, ge=1, le=365)) -> dict[str, Any]:
    return await snap.list_trade_dates(limit=limit)


@router.get("/stocks/snapshots")
async def api_stock_snapshots(
    symbols: str = Query(..., min_length=1, description="Comma-separated symbols"),
) -> dict[str, Any]:
    """Batch quotes from stock_snapshots (fast DB path for Dashboard watchlist)."""
    syms = [s.strip() for s in symbols.split(",") if s.strip()]
    if not syms:
        raise HTTPException(400, "symbols required")
    return await snap.get_snapshots(syms)


@router.get("/stocks/industries")
async def api_industries(as_of: str | None = None) -> dict[str, Any]:
    return await snap.list_industries(as_of=as_of)


@router.get("/stocks/refresh-status")
async def api_refresh_status() -> dict[str, Any]:
    return snap.get_refresh_status()


@router.post("/stocks/refresh")
async def api_refresh_stocks(archive: bool = Query(False)) -> dict[str, Any]:
    """Non-blocking force refresh — poll GET /api/stocks/refresh-status until idle."""
    kicked = snap.kick_refresh_background(force=True, archive_daily=archive)
    status = snap.get_refresh_status()
    return {**status, **kicked}


@router.get("/stocks/intraday-spark")
async def api_intraday_spark(
    symbols: str = Query(..., min_length=1, description="Comma-separated symbols, max 100"),
    trade_date: str | None = Query(None, description="YYYY-MM-DD; default latest trade day"),
) -> dict[str, Any]:
    """Batch intraday 5m sparkline for screen table (symbols without bars omitted)."""
    from datetime import date as date_type

    from server.market import minute_bars as mb

    syms = [s.strip() for s in symbols.split(",") if s.strip()][:100]
    td: date_type | None = None
    if trade_date:
        try:
            td = date_type.fromisoformat(trade_date[:10])
        except ValueError as exc:
            raise HTTPException(400, "invalid trade_date") from exc
    return await mb.query_intraday_spark(syms, trade_date=td)


@router.get("/stocks/{symbol}/minute-bars")
async def api_stock_minute_bars(
    symbol: str,
    period: str = Query(..., description="5|30|60"),
    start: str | None = Query(None, description="YYYY-MM-DD or ISO datetime"),
    end: str | None = Query(None, description="YYYY-MM-DD or ISO datetime"),
    limit: int = Query(1000, ge=1, le=5000),
) -> dict[str, Any]:
    """Historical minute bars from stock_minute_bars (empty bars when no data)."""
    from server.market import minute_bars as mb

    return await mb.query_minute_bars(
        symbol, period=period, start=start, end=end, limit=limit
    )


@router.get("/stocks/{symbol}/minute-bars/coverage")
async def api_stock_minute_bars_coverage(symbol: str) -> dict[str, Any]:
    from server.market import minute_bars as mb

    return await mb.minute_bars_coverage(symbol)


@router.get("/stocks/{symbol}/overview")
async def api_stock_overview(
    symbol: str,
    kline_source: str = Query(
        "live",
        description="live=akshare 多源；qlib=本地 Qlib 二进制（可断网）",
    ),
    kline_period: str = Query(
        "day",
        description="day|week|month|quarter|year|minute|minute5d",
    ),
    sections: str = Query(
        "full",
        description="full=全景；kline=仅K线+指标（周期切换用，避免重拉行情/新闻）",
    ),
) -> dict[str, Any]:
    """Aggregate quote / kline / indicators / financials / cards / cases / graph / news."""
    if not symbol or symbol in ("industries", "refresh", "trade-dates", "refresh-status"):
        raise HTTPException(404, "not found")
    try:
        return await overview_svc.build_overview(
            symbol,
            kline_source=kline_source,
            kline_period=kline_period,
            sections=sections,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"overview failed: {exc}") from exc
