"""Index EOD bars → stock_daily (dedicated index APIs only).

Never use stock hist for 000300/000688 — bare codes collide with stocks
(e.g. 科创50 sh000688 vs 国城矿业 000688).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from server.market.stock_daily_backfill import resolve_date_range, upsert_daily_rows_sync
from server.storage.db import get_session_factory

logger = logging.getLogger(__name__)

SOURCE_INDEX = "akshare.index.daily"

# Bare codes that collide with A-share stocks → store under exchange prefix in stock_daily.
DUAL_USE_INDEX_CODES = frozenset({"000001", "000688"})

# Prefixed akshare symbols → bare code stored in stock_daily.symbol
ARCHIVE_INDICES: list[dict[str, str]] = [
    {"prefixed": "sh000300", "code": "000300", "name": "沪深300"},
    {"prefixed": "sh000001", "code": "000001", "name": "上证指数"},
    {"prefixed": "sz399006", "code": "399006", "name": "创业板指"},
    {"prefixed": "sh000905", "code": "000905", "name": "中证500"},
    {"prefixed": "sz399001", "code": "399001", "name": "深证成指"},
    {"prefixed": "sh000688", "code": "000688", "name": "科创50"},
]


def index_storage_symbol(code: str, prefixed: str) -> str:
    """PK ``symbol`` for stock_daily: prefixed for dual-use indices, bare otherwise."""
    bare = (code or "").strip()
    if bare in DUAL_USE_INDEX_CODES:
        key = (prefixed or "").strip().lower()
        return key if key else f"sh{bare}"
    return bare


def _f(v: Any) -> float | None:
    try:
        if v is None or v == "" or str(v) in ("-", "--", "nan", "None"):
            return None
        x = float(v)
        if x != x:
            return None
        return x
    except (TypeError, ValueError):
        return None


def fetch_index_daily_df(prefixed: str):
    """Pull full index daily via ak.stock_zh_index_daily (prefixed only)."""
    import akshare as ak

    key = (prefixed or "").strip().lower()
    if not key or not (key.startswith("sh") or key.startswith("sz") or key.startswith("bj")):
        raise ValueError(f"index daily requires prefixed symbol, got {prefixed!r}")
    df = ak.stock_zh_index_daily(symbol=key)
    if df is None or getattr(df, "empty", True):
        # alternate exchange prefix (rare)
        code = key[2:]
        alt = f"sz{code}" if key.startswith("sh") else f"sh{code}"
        df = ak.stock_zh_index_daily(symbol=alt)
        if df is not None and not getattr(df, "empty", True):
            key = alt
    if df is None or getattr(df, "empty", True):
        raise RuntimeError(f"empty index daily for {prefixed}")
    return df, key


def index_df_to_daily_rows(
    df: Any,
    *,
    code: str,
    name: str,
    prefixed: str,
    start: date | None = None,
    end: date | None = None,
    only_date: date | None = None,
) -> list[dict[str, Any]]:
    """Convert akshare index daily frame → stock_daily upsert rows."""
    storage_sym = index_storage_symbol(code, prefixed)
    rows: list[dict[str, Any]] = []
    date_col = "date" if "date" in df.columns else df.columns[0]
    for _, r in df.iterrows():
        raw_d = r.get(date_col)
        try:
            if hasattr(raw_d, "date"):
                td = raw_d.date() if not isinstance(raw_d, date) else raw_d
            else:
                td = date.fromisoformat(str(raw_d)[:10])
        except ValueError:
            continue
        if only_date is not None and td != only_date:
            continue
        if start is not None and td < start:
            continue
        if end is not None and td > end:
            continue
        close = _f(r.get("close"))
        if close is None:
            continue
        open_p = _f(r.get("open"))
        high = _f(r.get("high"))
        low = _f(r.get("low"))
        vol = _f(r.get("volume"))
        # change_pct from open/close if available
        chg = None
        if open_p and open_p > 0 and close is not None:
            chg = round((close / open_p - 1.0) * 100, 4)
        rows.append(
            {
                "symbol": storage_sym,
                "trade_date": td,
                "name": name,
                "close": close,
                "change_pct": chg,
                "volume": vol,
                "turnover": None,
                "turnover_rate": None,
                "volume_ratio": None,
                "pe": None,
                "pb": None,
                "total_market_cap": None,
                "circ_market_cap": None,
                "industry": "指数",
                "source": SOURCE_INDEX,
                "meta": {
                    "kind": "index",
                    "prefixed": prefixed,
                    "open": open_p,
                    "high": high,
                    "low": low,
                },
            }
        )
    return rows


def fetch_index_rows_for_range(
    *,
    start: date,
    end: date,
    indices: list[dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for spec in indices or ARCHIVE_INDICES:
        prefixed = spec["prefixed"]
        code = spec["code"]
        name = spec["name"]
        try:
            df, used = fetch_index_daily_df(prefixed)
            part = index_df_to_daily_rows(
                df, code=code, name=name, prefixed=used, start=start, end=end
            )
            out.extend(part)
            logger.info(
                "index daily fetched %s (%s) rows=%d range=%s..%s",
                name,
                used,
                len(part),
                start,
                end,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("index daily fetch soft-fail %s: %s", prefixed, exc)
    return out


def fetch_index_rows_for_date(
    trade_date: date,
    *,
    indices: list[dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Close on ``trade_date`` for each watch index (exact date match only)."""
    out: list[dict[str, Any]] = []
    for spec in indices or ARCHIVE_INDICES:
        prefixed = spec["prefixed"]
        code = spec["code"]
        name = spec["name"]
        try:
            df, used = fetch_index_daily_df(prefixed)
            part = index_df_to_daily_rows(
                df, code=code, name=name, prefixed=used, only_date=trade_date
            )
            if not part:
                logger.info("index %s: no bar on %s", code, trade_date)
            out.extend(part)
        except Exception as exc:  # noqa: BLE001
            logger.warning("index daily archive soft-fail %s: %s", prefixed, exc)
    return out


async def archive_indices_for_date(trade_date: date) -> dict[str, Any]:
    """Close-job hook: archive index EOD into stock_daily for ``trade_date``."""
    import asyncio

    rows = await asyncio.to_thread(fetch_index_rows_for_date, trade_date)
    if not rows:
        return {"ok": True, "archived": 0, "trade_date": trade_date.isoformat(), "symbols": []}
    n = await asyncio.to_thread(upsert_daily_rows_sync, rows)
    return {
        "ok": True,
        "archived": n,
        "trade_date": trade_date.isoformat(),
        "symbols": [r["symbol"] for r in rows],
    }


def backfill_indices(
    *,
    months: int = 12,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Historical index daily → stock_daily (default ~1Y for HS300 bench)."""
    start_d, end_d = resolve_date_range(months=months, start=start, end=end)
    rows = fetch_index_rows_for_range(start=start_d, end=end_d)
    written = upsert_daily_rows_sync(rows) if rows else 0
    by_sym: dict[str, int] = {}
    for r in rows:
        by_sym[r["symbol"]] = by_sym.get(r["symbol"], 0) + 1
    return {
        "ok": True,
        "mode": "indices",
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "rows": written,
        "by_symbol": by_sym,
        "indices": [x["prefixed"] for x in ARCHIVE_INDICES],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


async def count_index_daily(symbol: str = "000300") -> int:
    from sqlalchemy import func, select

    from server.storage.models import StockDaily

    factory = get_session_factory()
    async with factory() as db:
        n = (
            await db.execute(
                select(func.count()).select_from(StockDaily).where(StockDaily.symbol == symbol)
            )
        ).scalar_one()
    return int(n or 0)
