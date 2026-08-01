"""Close-price heat matrix for multi-symbol × trading-day comparison."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, timedelta
from typing import Any

from sqlalchemy import and_, distinct, func, select

from server.market.index_daily import SOURCE_INDEX
from server.market.instrument_registry import is_index_only, resolve_stock
from server.market.symbol_sources import fetch_daily_hist_failover, normalize_symbol
from server.research.prediction_replay import trading_days_between
from server.storage.db import get_session_factory
from server.storage.models import StockDaily

MAX_SYMBOLS = 20
MAX_RANGE_DAYS = 93
LOOKBACK_BUFFER_DAYS = 120
DEFAULT_ALL_PAGE_SIZE = 50
MAX_ALL_PAGE_SIZE = 200

# Stock codes that share bare symbols with archived indices (000001 上证 vs 平安银行).
DUAL_USE_STOCK_CODES = frozenset({"000001", "000688"})

_SYMBOL_RE = re.compile(r"^\d{6}$")
logger = logging.getLogger(__name__)


def parse_symbol_list(raw: str) -> tuple[list[str], list[str]]:
    """Return (valid normalized symbols, invalid tokens)."""
    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()
    for part in (raw or "").split(","):
        token = part.strip()
        if not token:
            continue
        code = normalize_symbol(token)
        if not _SYMBOL_RE.fullmatch(code):
            invalid.append(token)
            continue
        if code not in seen:
            seen.add(code)
            valid.append(code)
    return valid, invalid


def validate_date_range(start: date, end: date) -> None:
    if end < start:
        raise ValueError("end before start")
    if (end - start).days > MAX_RANGE_DAYS:
        raise ValueError(f"range exceeds {MAX_RANGE_DAYS} calendar days")


def _prev_trading_day(calendar: list[date], t: date) -> date | None:
    for d in reversed(calendar):
        if d < t:
            return d
    return None


def change_direction(close: float | None, prev_close: float | None) -> str:
    if close is None:
        return "nodata"
    if prev_close is None:
        return "nodata"
    if close > prev_close:
        return "up"
    if close < prev_close:
        return "down"
    return "flat"


def build_symbol_rows(
    symbol: str,
    name: str,
    display_days: list[date],
    calendar: list[date],
    closes_by_date: dict[str, float],
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for td in display_days:
        key = td.isoformat()
        close_val = closes_by_date.get(key)
        prev_day = _prev_trading_day(calendar, td)
        prev_close = closes_by_date.get(prev_day.isoformat()) if prev_day else None
        direction = change_direction(close_val, prev_close)
        rows.append(
            {
                "trade_date": key,
                "close": round(float(close_val), 2) if close_val is not None else None,
                "prev_close": round(float(prev_close), 2) if prev_close is not None else None,
                "change_direction": direction,
            }
        )
    return {"symbol": symbol, "name": name or symbol, "rows": rows}


def is_all_symbols(raw: str | None) -> bool:
    v = (raw or "").strip().lower()
    return not v or v in {"all", "*", "__all__"}


def _stock_daily_clause():
    """Exclude index EOD rows archived under bare codes (000001 上证 vs 平安银行)."""
    return and_(
        StockDaily.industry != "指数",
        StockDaily.source != SOURCE_INDEX,
    )


def _resolve_display_name(symbol: str, daily_name: str | None) -> str:
    if daily_name and daily_name.strip() and daily_name.strip() != symbol:
        return daily_name.strip()
    try:
        return str(resolve_stock(symbol).get("name") or symbol)
    except ValueError:
        return symbol


async def _load_closes_bulk(
    symbols: list[str] | None,
    dates: set[date],
) -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    if not dates:
        return {}, {}
    factory = get_session_factory()
    out: dict[str, dict[str, float]] = {}
    names: dict[str, str] = {}
    if symbols:
        out = {s: {} for s in symbols}
    async with factory() as db:
        stmt = (
            select(StockDaily.symbol, StockDaily.trade_date, StockDaily.close, StockDaily.name)
            .where(
                StockDaily.trade_date.in_(sorted(dates)),
                StockDaily.close.isnot(None),
                _stock_daily_clause(),
            )
        )
        if symbols:
            stmt = stmt.where(StockDaily.symbol.in_(symbols))
        rows = (await db.execute(stmt)).all()
    for sym, td, close, name in rows:
        code = normalize_symbol(sym)
        if close is None or not _SYMBOL_RE.fullmatch(code):
            continue
        if is_index_only(code):
            continue
        if symbols and code not in out:
            continue
        out.setdefault(code, {})[td.isoformat()] = float(close)
        if name and str(name).strip():
            names[code] = str(name).strip()
    return out, names


async def _count_distinct_symbols(display_days: list[date]) -> int:
    """Approximate universe size from latest display session (fast single-day scan)."""
    if not display_days:
        return 0
    anchor = max(display_days)
    factory = get_session_factory()
    async with factory() as db:
        n = (
            await db.execute(
                select(func.count(distinct(StockDaily.symbol))).where(
                    StockDaily.trade_date == anchor,
                    StockDaily.close.isnot(None),
                    _stock_daily_clause(),
                )
            )
        ).scalar_one()
    return int(n or 0)


async def _load_symbol_page(display_days: list[date], offset: int, limit: int) -> list[str]:
    if not display_days:
        return []
    anchor = max(display_days)
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockDaily.symbol)
                .where(
                    StockDaily.trade_date == anchor,
                    StockDaily.close.isnot(None),
                    _stock_daily_clause(),
                )
                .order_by(StockDaily.symbol)
                .offset(offset)
                .limit(limit)
            )
        ).all()
    out: list[str] = []
    seen: set[str] = set()
    for (sym,) in rows:
        code = normalize_symbol(sym)
        if not _SYMBOL_RE.fullmatch(code) or is_index_only(code) or code in seen:
            continue
        seen.add(code)
        out.append(code)
    return out


async def _load_names(symbols: list[str], daily_names: dict[str, str]) -> dict[str, str]:
    names = dict(daily_names)
    for sym in symbols:
        names[sym] = _resolve_display_name(sym, names.get(sym))
    return names


def _needs_kline_supplement(by_date: dict[str, float], query_dates: set[date]) -> bool:
    if not query_dates:
        return False
    needed = {d.isoformat() for d in query_dates}
    if not by_date:
        return True
    hit = sum(1 for k in needed if k in by_date)
    return hit < len(needed) * 0.5


async def _supplement_dual_use_closes(
    symbols: list[str] | None,
    query_dates: set[date],
    closes: dict[str, dict[str, float]],
) -> None:
    """Fill sparse dual-use stock rows from kline failover (read-only, no DB write)."""
    if not query_dates or not symbols:
        return
    targets = [s for s in symbols if s in DUAL_USE_STOCK_CODES]
    if not targets:
        return

    start_s = min(query_dates).isoformat()
    end_s = max(query_dates).isoformat()
    needed = {d.isoformat() for d in query_dates}

    async def _fill(sym: str) -> None:
        by_date = closes.get(sym, {})
        if not _needs_kline_supplement(by_date, query_dates):
            return
        try:
            bars, tag = await asyncio.to_thread(
                fetch_daily_hist_failover,
                sym,
                start_s,
                end_s,
                adjust="",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("close matrix kline supplement failed %s: %s", sym, exc)
            return
        merged = dict(by_date)
        for bar in bars:
            day = str(bar.get("date") or "")[:10]
            if day not in needed:
                continue
            close_val = bar.get("close")
            if close_val is not None:
                merged[day] = float(close_val)
        if merged:
            closes[sym] = merged
            logger.info(
                "close matrix supplemented %s from %s (%d bars)",
                sym,
                tag,
                len(merged),
            )
            await _persist_dual_use_stock_rows(sym, bars, tag, query_dates)

    await asyncio.gather(*(_fill(sym) for sym in targets))


async def _persist_dual_use_stock_rows(
    symbol: str,
    bars: list[dict[str, Any]],
    source_tag: str,
    query_dates: set[date],
) -> None:
    """Overwrite bare-code index collisions in stock_daily with stock EOD bars."""
    from server.market.stock_daily_backfill import bars_to_daily_rows, upsert_daily_rows_sync

    try:
        info = resolve_stock(symbol)
        name = str(info.get("name") or symbol)
    except ValueError:
        name = symbol
    rows = bars_to_daily_rows(
        symbol,
        bars,
        source_tag=source_tag,
        name=name,
        industry="",
        trade_date_set=query_dates,
    )
    if not rows:
        return
    written = await asyncio.to_thread(upsert_daily_rows_sync, rows)
    logger.info("close matrix repaired stock_daily %s rows=%d", symbol, written)


async def fetch_close_matrix(
    symbols: list[str] | None,
    start: date,
    end: date,
    *,
    offset: int = 0,
    limit: int = DEFAULT_ALL_PAGE_SIZE,
) -> dict[str, Any]:
    validate_date_range(start, end)
    all_mode = symbols is None
    if not all_mode:
        if not symbols:
            raise ValueError("symbols required")
        if len(symbols) > MAX_SYMBOLS:
            raise ValueError(f"at most {MAX_SYMBOLS} symbols")
    else:
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if limit < 1 or limit > MAX_ALL_PAGE_SIZE:
            raise ValueError(f"limit must be 1..{MAX_ALL_PAGE_SIZE}")

    lookback_start = start - timedelta(days=LOOKBACK_BUFFER_DAYS)
    calendar = trading_days_between(lookback_start, end)
    display_days = [d for d in calendar if start <= d <= end]
    if not display_days:
        raise ValueError("no trading days in range")

    query_dates = set(display_days)
    for td in display_days:
        prev = _prev_trading_day(calendar, td)
        if prev:
            query_dates.add(prev)

    pagination: dict[str, Any] | None = None
    if all_mode:
        total_symbols, symbol_list = await asyncio.gather(
            _count_distinct_symbols(display_days),
            _load_symbol_page(display_days, offset, limit),
        )
        pagination = {
            "offset": offset,
            "limit": limit,
            "total": total_symbols,
            "has_more": offset + len(symbol_list) < total_symbols,
        }
    else:
        symbol_list = list(symbols or [])

    closes, daily_names = await _load_closes_bulk(symbol_list or None, query_dates)
    await _supplement_dual_use_closes(symbol_list, query_dates, closes)

    if not symbol_list:
        payload: dict[str, Any] = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "trade_dates": [d.isoformat() for d in display_days],
            "items": [],
            "all_symbols": all_mode,
        }
        if pagination:
            payload["pagination"] = pagination
        return payload

    names = await _load_names(symbol_list, daily_names)

    items = [
        build_symbol_rows(sym, names.get(sym, sym), display_days, calendar, closes.get(sym, {}))
        for sym in symbol_list
    ]
    payload = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "trade_dates": [d.isoformat() for d in display_days],
        "items": items,
        "all_symbols": all_mode,
        "symbol_count": len(items),
    }
    if pagination:
        payload["pagination"] = pagination
        payload["symbol_count"] = pagination["total"]
    return payload
