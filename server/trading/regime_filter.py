"""Market regime filter for signal replay (PIT-safe entry gating)."""

from __future__ import annotations

from datetime import date
from typing import Any

VALID_MARKET_FILTERS = frozenset({"none", "index_ma20", "ma20", "ma60", "prediction_driven"})


def normalize_market_filter(value: str | None) -> str:
    v = (value or "none").strip().lower()
    if v == "index_ma20":
        return "ma20"
    return v if v in VALID_MARKET_FILTERS else "none"


def normalize_exit_mode(value: str | None) -> str:
    """Map API exit_mode to internal simulate branch."""
    v = (value or "conservative").strip().lower()
    if v in {"conservative", "rule_based"}:
        return "conservative"
    if v in {"aggressive", "rebalance"}:
        return v
    return "conservative"


def _ma_window(market_filter: str) -> int:
    if market_filter == "ma20":
        return 20
    if market_filter == "ma60":
        return 60
    return 0


def evaluate_regime_filter(
    market_filter: str,
    trade_date: date,
    index_closes_by_date: dict[str, float],
) -> tuple[bool, str | None, dict[str, Any]]:
    """Return (blocks_new_entries, warning, meta).

    Decision at trade_date t uses only index rows with trade_date < t.
    Missing index data → blocks entries + warning (fail-closed).
    """
    mf = normalize_market_filter(market_filter)
    if mf == "none":
        return False, None, {"market_filter": mf, "regime_blocked": False}

    window = _ma_window(mf)
    prior = sorted(d for d in index_closes_by_date if d < trade_date.isoformat())
    if not prior:
        return (
            True,
            "index_data_missing: no index closes before decision date",
            {"market_filter": mf, "regime_blocked": True},
        )

    latest_key = prior[-1]
    latest_close = float(index_closes_by_date.get(latest_key) or 0.0)
    if latest_close <= 0:
        return (
            True,
            "index_data_missing: latest index close invalid",
            {"market_filter": mf, "regime_blocked": True, "index_date": latest_key},
        )

    if len(prior) < window:
        return (
            True,
            f"index_data_missing: need {window} prior days, have {len(prior)}",
            {
                "market_filter": mf,
                "regime_blocked": True,
                "index_date": latest_key,
                "index_close": latest_close,
            },
        )

    ma_keys = prior[-window:]
    ma_vals = [float(index_closes_by_date[k]) for k in ma_keys]
    if any(v <= 0 for v in ma_vals):
        return (
            True,
            "index_data_missing: incomplete MA window",
            {"market_filter": mf, "regime_blocked": True, "index_date": latest_key},
        )

    ma = sum(ma_vals) / window
    blocked = latest_close < ma
    meta = {
        "market_filter": mf,
        "regime_blocked": blocked,
        "index_date": latest_key,
        "index_close": round(latest_close, 4),
        "index_ma": round(ma, 4),
        "ma_window": window,
    }
    return blocked, None, meta


def count_regime_blocked_entries(
    pool_symbols: list[str],
    held_symbols: set[str],
    *,
    max_entries_per_day: int,
    blocked: bool,
) -> int:
    if not blocked:
        return 0
    candidates = [s for s in pool_symbols if s not in held_symbols]
    return min(len(candidates), max(0, int(max_entries_per_day)))
