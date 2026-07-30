"""Cash reserve, per-position budget, and entry gates for signal replay."""

from __future__ import annotations

import math
from typing import Any

from server.market.symbol_sources import normalize_symbol
from server.trading.engine import LOT_SIZE, buy_cash_needed


def compute_per_position_budget(
    total_assets: float,
    max_position_pct: float,
    available_cash: float,
    min_cash_reserve: float,
) -> float:
    """Single-position budget cap (log-friendly, cash-aware).

    per_position_budget = min(total_assets × max_position_pct%, available_cash − min_cash_reserve)
    """
    by_pct = float(total_assets) * float(max_position_pct) / 100.0
    after_reserve = max(0.0, float(available_cash) - float(min_cash_reserve))
    return min(by_pct, after_reserve)


def budget_explain(
    total_assets: float,
    max_position_pct: float,
    available_cash: float,
    min_cash_reserve: float,
    budget: float,
) -> str:
    by_pct = float(total_assets) * float(max_position_pct) / 100.0
    after_reserve = max(0.0, float(available_cash) - float(min_cash_reserve))
    return (
        f"min(总资产 {total_assets:.0f} × 单仓上限 {max_position_pct}% = {by_pct:.0f}, "
        f"可用现金 {available_cash:.0f} − 储备 {min_cash_reserve:.0f} = {after_reserve:.0f}) "
        f"= {budget:.0f}"
    )


def compute_price_ceiling(
    total_assets: float,
    max_position_pct: float,
    available_cash: float,
    min_cash_reserve: float,
) -> dict[str, Any]:
    """Derive affordable per-share ceiling from budget (physical pool filter)."""
    budget = compute_per_position_budget(
        total_assets, max_position_pct, available_cash, min_cash_reserve
    )
    budget_ceiling = math.floor(budget / LOT_SIZE) if budget > 0 else 0.0
    return {
        "per_symbol_budget": round(budget, 4),
        "per_position_budget": round(budget, 4),
        "budget_ceiling": float(budget_ceiling),
        "effective_price_ceiling": float(budget_ceiling),
        "max_position_pct": float(max_position_pct),
        "total_assets": round(float(total_assets), 4),
        "available_cash": round(float(available_cash), 4),
        "min_cash_reserve": round(float(min_cash_reserve), 4),
        "budget_explain": budget_explain(
            total_assets, max_position_pct, available_cash, min_cash_reserve, budget
        ),
    }


def lot_cost(price: float) -> float:
    return float(buy_cash_needed(float(price), LOT_SIZE)["total_debit"])


def pool_min_lot_cost(symbols: list[str], prices: dict[str, float]) -> float | None:
    """Minimum one-lot cost among priced symbols in the pool."""
    costs: list[float] = []
    for sym in symbols:
        px = prices.get(normalize_symbol(sym))
        if px is not None and px > 0:
            costs.append(lot_cost(float(px)))
    return min(costs) if costs else None


def resolve_min_cash_reserve(
    *,
    user_value: float | None,
    pool_symbols: list[str],
    prices: dict[str, float],
) -> float:
    """Default reserve = pool minimum one-lot cost; user may override."""
    if user_value is not None and user_value >= 0:
        return float(user_value)
    mlc = pool_min_lot_cost(pool_symbols, prices)
    if mlc is not None and mlc > 0:
        return mlc
    return lot_cost(10.0)


def evaluate_entry_gates(
    available_cash: float,
    min_cash_reserve: float,
    per_position_budget: float,
    pool_min_lot: float | None,
) -> dict[str, Any]:
    """Return entry gate flags (sells/ exits are never gated here)."""
    paused = float(available_cash) < float(min_cash_reserve)
    below_min_lot = False
    if pool_min_lot is not None and pool_min_lot > 0:
        below_min_lot = per_position_budget < pool_min_lot - 1e-6
    return {
        "paused_by_reserve": paused,
        "budget_below_min_lot": below_min_lot and not paused,
        "pool_min_lot_cost": round(pool_min_lot, 4) if pool_min_lot is not None else None,
    }
