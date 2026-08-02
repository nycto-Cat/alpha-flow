"""Point-in-time snapshot helpers for agent predictions (≤ predict_date only)."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select

from server.research.composite import _to_a_code

logger = logging.getLogger(__name__)


def trading_days_on_or_before(ref: date, n: int) -> list[date]:
    """Last ``n`` trading days ending at ``ref`` (inclusive), ascending."""
    if n <= 0:
        return []
    try:
        from qlib.data import D

        start = ref - timedelta(days=max(n * 3, 15))
        cal = list(
            D.calendar(
                start_time=start.isoformat(),
                end_time=ref.isoformat(),
            )
        )
        days: list[date] = []
        for ts in cal:
            d = ts.date() if hasattr(ts, "date") else date.fromisoformat(str(ts)[:10])
            if d <= ref:
                days.append(d)
        if days:
            return sorted(days)[-n:]
    except Exception as exc:  # noqa: BLE001
        logger.info("qlib calendar soft-fail for support_5d: %s", exc)

    # Weekday fallback
    out: list[date] = []
    d = ref
    while len(out) < n and (ref - d).days < n * 3:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def _eod_close_sync(db: Any, symbol: str, on_or_before: date) -> tuple[date | None, float | None]:
    from server.storage.models import StockDaily

    row = (
        db.execute(
            select(StockDaily)
            .where(
                StockDaily.symbol == symbol,
                StockDaily.trade_date <= on_or_before,
                StockDaily.close.is_not(None),
            )
            .order_by(StockDaily.trade_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None or row.close is None:
        return None, None
    return row.trade_date, float(row.close)


def _eod_closes_sync(db: Any, symbol: str, days: list[date]) -> dict[date, float]:
    from server.storage.models import StockDaily

    if not days:
        return {}
    start, end = min(days), max(days)
    rows = (
        db.execute(
            select(StockDaily.trade_date, StockDaily.close)
            .where(
                StockDaily.symbol == symbol,
                StockDaily.trade_date >= start,
                StockDaily.trade_date <= end,
                StockDaily.close.is_not(None),
            )
            .order_by(StockDaily.trade_date)
        )
    ).all()
    return {r[0]: float(r[1]) for r in rows if r[1] is not None}


def _qlib_inst(symbol: str) -> str:
    code = _to_a_code(symbol)
    if code.startswith("6"):
        return f"SH{code}"
    if code.startswith(("0", "3")):
        return f"SZ{code}"
    if code.startswith(("4", "8")):
        return f"BJ{code}"
    return code


def _qlib_lows(symbol: str, days: list[date]) -> dict[date, float]:
    if not days:
        return {}
    try:
        from qlib.data import D

        from server.plugins.qlib_bridge import ensure_qlib_init

        ok, _ = ensure_qlib_init()
        if not ok:
            return {}
        inst = _qlib_inst(symbol)
        start, end = min(days), max(days)
        df = D.features(
            [inst],
            ["$low"],
            start_time=start.isoformat(),
            end_time=end.isoformat(),
        )
        if df is None or df.empty:
            return {}
        out: dict[date, float] = {}
        for idx, row in df.iterrows():
            ts = idx[1] if isinstance(idx, tuple) else idx
            d = ts.date() if hasattr(ts, "date") else date.fromisoformat(str(ts)[:10])
            low = row.get("$low") if hasattr(row, "get") else row.iloc[0]
            if low == low and low is not None:
                out[d] = float(low)
        return out
    except Exception as exc:  # noqa: BLE001
        logger.info("qlib low fetch soft-fail %s: %s", symbol, exc)
        return {}


def price_at_predict_pit(symbol: str, predict_date: date) -> tuple[float | None, dict[str, Any]]:
    """Predict-day close from stock_daily (on_or_before predict_date)."""
    from server.storage.db_sync import sync_session

    code = _to_a_code(symbol)
    with sync_session() as db:
        td, px = _eod_close_sync(db, code, predict_date)
    meta: dict[str, Any] = {
        "price_source": "stock_daily.close",
        "price_trade_date": td.isoformat() if td else None,
    }
    if px is not None:
        return round(px, 4), meta
    return None, meta


def support_5d_pit(symbol: str, predict_date: date) -> tuple[float | None, dict[str, Any]]:
    """Min(low) over predict_date and prior 4 trading sessions (5 total)."""
    from server.storage.db_sync import sync_session

    code = _to_a_code(symbol)
    days = trading_days_on_or_before(predict_date, 5)
    meta: dict[str, Any] = {
        "support_5d_window": [d.isoformat() for d in days],
        "support_5d_days": len(days),
    }
    if len(days) < 5:
        meta["support_5d_insufficient"] = True

    lows = _qlib_lows(code, days)
    vals: list[float] = []
    if lows:
        for d in days:
            if d in lows:
                vals.append(lows[d])
        meta["support_5d_source"] = "qlib.low_min"
    else:
        with sync_session() as db:
            closes = _eod_closes_sync(db, code, days)
        vals = [closes[d] for d in days if d in closes]
        meta["support_5d_source"] = "stock_daily.close_min"
        if vals:
            meta["support_5d_low_fallback"] = True

    if not vals:
        return None, meta
    return round(min(vals), 4), meta


def assert_pit_dates(predict_date: date, used_dates: list[date]) -> None:
    """Raise if any used date is after predict_date (test helper)."""
    for d in used_dates:
        if d > predict_date:
            raise ValueError(f"PIT violation: {d} > {predict_date}")
