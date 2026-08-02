"""Market regime for composite prediction book sizing (index MA20, PIT-safe)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select

from server.research.composite import next_trading_day
from server.trading.regime_filter import evaluate_regime_filter
from server.storage.db_sync import sync_session
from server.storage.models import StockDaily

_INDEX_SYMS = ("000300", "SH000300", "399300")
_LOOKBACK_DAYS = 45


def _load_hs300_closes(*, start: date, end: date) -> dict[str, float]:
    out: dict[str, float] = {}
    with sync_session() as db:
        for sym in _INDEX_SYMS:
            rows = db.execute(
                select(StockDaily.trade_date, StockDaily.close)
                .where(
                    StockDaily.symbol == sym,
                    StockDaily.trade_date >= start,
                    StockDaily.trade_date <= end,
                    StockDaily.close.is_not(None),
                )
                .order_by(StockDaily.trade_date.asc())
            ).all()
            if rows:
                for td, close in rows:
                    if close is not None and float(close) > 0:
                        out[td.isoformat()] = float(close)
                break
    return out


def prediction_regime_asof(predict_date: date) -> tuple[str, dict[str, Any]]:
    """Return ``('bull'|'bear', meta)`` using HS300 vs MA20 strictly before decision date.

    Decision date is the first trading session after ``predict_date`` (T+1 target calendar).
    ``bear`` when index close < MA20 (same semantics as ``regime_filter`` entry block).
    """
    decision = next_trading_day(predict_date)
    start = predict_date - timedelta(days=_LOOKBACK_DAYS)
    closes = _load_hs300_closes(start=start, end=predict_date)
    blocked, warning, meta = evaluate_regime_filter("index_ma20", decision, closes)
    regime = "bear" if blocked else "bull"
    out = dict(meta or {})
    out["regime"] = regime
    out["predict_date"] = predict_date.isoformat()
    out["decision_date"] = decision.isoformat()
    if warning:
        out["regime_warning"] = warning
    return regime, out
