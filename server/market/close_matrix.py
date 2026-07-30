"""Close-price heat matrix for multi-symbol × trading-day comparison."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select

from server.market.symbol_sources import normalize_symbol
from server.research.prediction_replay import trading_days_between
from server.storage.db import get_session_factory
from server.storage.models import StockDaily, StockSnapshot

MAX_SYMBOLS = 20
MAX_RANGE_DAYS = 93
LOOKBACK_BUFFER_DAYS = 120

_SYMBOL_RE = re.compile(r"^\d{6}$")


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


async def _load_closes_bulk(
    symbols: list[str] | None,
    dates: set[date],
) -> dict[str, dict[str, float]]:
    if not dates:
        return {}
    factory = get_session_factory()
    out: dict[str, dict[str, float]] = {}
    if symbols:
        out = {s: {} for s in symbols}
    async with factory() as db:
        stmt = select(StockDaily.symbol, StockDaily.trade_date, StockDaily.close).where(
            StockDaily.trade_date.in_(sorted(dates)),
            StockDaily.close.isnot(None),
        )
        if symbols:
            stmt = stmt.where(StockDaily.symbol.in_(symbols))
        rows = (await db.execute(stmt)).all()
    for sym, td, close in rows:
        code = normalize_symbol(sym)
        if close is None or not _SYMBOL_RE.fullmatch(code):
            continue
        if symbols and code not in out:
            continue
        out.setdefault(code, {})[td.isoformat()] = float(close)
    return out


async def _load_names(symbols: list[str] | None = None) -> dict[str, str]:
    factory = get_session_factory()
    names: dict[str, str] = {}
    async with factory() as db:
        stmt = select(StockSnapshot.symbol, StockSnapshot.name)
        if symbols:
            stmt = stmt.where(StockSnapshot.symbol.in_(symbols))
        rows = (await db.execute(stmt)).all()
    for sym, name in rows:
        names[normalize_symbol(sym)] = str(name or sym)
    if symbols:
        for sym in symbols:
            names.setdefault(sym, sym)
    return names


async def fetch_close_matrix(
    symbols: list[str] | None,
    start: date,
    end: date,
) -> dict[str, Any]:
    validate_date_range(start, end)
    all_mode = symbols is None
    if not all_mode:
        if not symbols:
            raise ValueError("symbols required")
        if len(symbols) > MAX_SYMBOLS:
            raise ValueError(f"at most {MAX_SYMBOLS} symbols")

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

    symbol_list = list(symbols) if symbols else None
    closes = await _load_closes_bulk(symbol_list, query_dates)
    if all_mode:
        symbol_list = sorted(closes.keys())
    if not symbol_list:
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "trade_dates": [d.isoformat() for d in display_days],
            "items": [],
            "all_symbols": True,
        }

    names = await _load_names(symbol_list if not all_mode else None)
    for sym in symbol_list:
        names.setdefault(sym, sym)

    items = [
        build_symbol_rows(sym, names.get(sym, sym), display_days, calendar, closes.get(sym, {}))
        for sym in symbol_list
    ]
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "trade_dates": [d.isoformat() for d in display_days],
        "items": items,
        "all_symbols": all_mode,
        "symbol_count": len(items),
    }
