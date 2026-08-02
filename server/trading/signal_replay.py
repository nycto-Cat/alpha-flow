"""Signal-layer historical replay: as-of candidate pool + equal-weight mechanical sim (no LLM)."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select

from server.market.capital_flow import rank_flow
from server.market.symbol_sources import normalize_symbol
from server.research.composite import rank_by_composite
from server.research.flow_divergence import scan_flow_divergence
from server.research.prediction_replay import trading_days_between
from server.storage.db import get_session_factory
from server.storage.models import SignalReplayDaily, SignalReplayRun, StockDaily
from server.trading.candidate_pool import build_candidate_pool
from server.trading.engine import (
    HS300_SYMBOL,
    LOT_SIZE,
    buy_cash_needed,
    sell_cash_proceeds,
)

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

MAX_RANGE_DAYS = 365 * 3
FLOW_WINDOW_DAYS = 5
COMPOSITE_TOP_N = 20
FLOW_TOP_N = 20
PROGRESS_INTERVAL = 5  # fallback; runtime uses settings.replay_commit_every
DEFAULT_INITIAL_CASH = 1_000_000.0


@dataclass
class SimPosition:
    quantity: int = 0
    cost: float = 0.0
    buys_on_date: dict[str, int] = field(default_factory=dict)
    entry_date: str | None = None
    entry_price: float = 0.0
    peak_price: float = 0.0


@dataclass
class SimPortfolio:
    cash: float
    positions: dict[str, SimPosition] = field(default_factory=dict)


def _lot_floor(shares: float) -> int:
    return max(0, int(shares // LOT_SIZE) * LOT_SIZE)


def _flow_window_start(calendar: list[date], t: date, n: int = FLOW_WINDOW_DAYS) -> date:
    eligible = [d for d in calendar if d <= t]
    if not eligible:
        return t
    idx = max(0, len(eligible) - n)
    return eligible[idx]


async def build_market_bundle_asof(
    t: date,
    *,
    universe: str,
    calendar: list[date],
) -> dict[str, Any]:
    """Point-in-time bundle for candidate pool (PIT flow/divergence/composite)."""
    t_str = t.isoformat()
    composite = rank_by_composite(
        date_s=t_str,
        as_of=t,
        top_n=COMPOSITE_TOP_N,
        universe=universe,
    )
    ws = _flow_window_start(calendar, t, FLOW_WINDOW_DAYS)
    flow = await rank_flow(
        scope="stock",
        start=ws.isoformat(),
        end=t.isoformat(),
        top_n=FLOW_TOP_N,
    )
    div = await scan_flow_divergence(trade_date=t, days=FLOW_WINDOW_DAYS, top_n=FLOW_TOP_N)
    return {
        "rank_by_composite": {"data": composite},
        "capital_flow_rank": {"data": flow},
        "flow_divergence": {"data": div},
    }


async def _load_index_closes(
    *,
    start: date,
    end: date,
    lookback_days: int = 120,
) -> dict[str, float]:
    """Load HS300 index closes for regime filter (includes lookback before start)."""
    from datetime import timedelta

    load_start = start - timedelta(days=lookback_days)
    cal = trading_days_between(load_start, end)
    if not cal:
        return {}
    sym = normalize_symbol(HS300_SYMBOL)
    closes = await _load_closes({sym}, set(cal))
    return dict(closes.get(sym) or {})


async def _load_closes(symbols: set[str], dates: set[date]) -> dict[str, dict[str, float]]:
    if not symbols or not dates:
        return {}
    factory = get_session_factory()
    out: dict[str, dict[str, float]] = {}
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockDaily.symbol, StockDaily.trade_date, StockDaily.close).where(
                    StockDaily.symbol.in_(sorted(symbols)),
                    StockDaily.trade_date.in_(sorted(dates)),
                    StockDaily.close.isnot(None),
                )
            )
        ).all()
    for sym, td, close in rows:
        code = normalize_symbol(sym)
        if close is None:
            continue
        out.setdefault(code, {})[td.isoformat()] = float(close)
    return out


def _resolve_close(
    sym: str,
    t: date,
    cache: dict[str, dict[str, float]],
    last_close: dict[str, float],
) -> float | None:
    px = (cache.get(sym) or {}).get(t.isoformat())
    if px is not None and px > 0:
        last_close[sym] = px
        return px
    return last_close.get(sym)


def _portfolio_equity(
    portfolio: SimPortfolio,
    prices: dict[str, float],
    last_close: dict[str, float],
) -> float:
    mv = 0.0
    for sym, pos in portfolio.positions.items():
        if pos.quantity <= 0:
            continue
        px = prices.get(sym)
        if px is None or px <= 0:
            px = last_close.get(sym) or 0.0
        mv += pos.quantity * px
    return portfolio.cash + mv


def _sellable(pos: SimPosition, t: date) -> int:
    bought = pos.buys_on_date.get(t.isoformat(), 0)
    return max(0, pos.quantity - bought)


def _count_priced(symbols: list[str], prices: dict[str, float]) -> int:
    return sum(1 for sym in symbols if (prices.get(sym) or 0) > 0)


def _pool_empty_reason(pool: dict[str, Any], composite: dict[str, Any]) -> str | None:
    if int(pool.get("count") or 0) > 0:
        return None
    if composite.get("skipped"):
        reason = str(composite.get("reason") or "").strip()
        if "无 status=valid 因子" in reason:
            return "no_valid_factors"
        if "ICIR 均为 0" in reason:
            return "zero_icir_weights"
        if "截面为空" in reason:
            return "empty_factor_cross_section"
        if "qlib" in reason.lower() or "覆盖" in reason:
            return "qlib_not_fresh"
        return reason or "composite_skipped"
    long_n = len(composite.get("long") or [])
    if long_n == 0:
        return str(composite.get("reason") or "composite_long_empty")
    meta = pool.get("meta") or {}
    if int(meta.get("composite_n") or 0) > 0:
        return "filtered_by_flow_or_divergence"
    return "unknown"


NO_TRADE_REASON_CODES = (
    "llm_rejected",
    "out_of_pool",
    "daily_limit",
    "budget_insufficient",
    "regime_blocked",
    "parse_error",
    "paused_by_reserve",
    "budget_below_min_lot",
    "blocked_by_prediction",
)

NO_TRADE_REASON_LABELS: dict[str, str] = {
    "llm_rejected": "LLM 拒绝",
    "out_of_pool": "未入执行池",
    "daily_limit": "当日新开仓上限",
    "budget_insufficient": "预算不足一手",
    "regime_blocked": "市场过滤拦截",
    "parse_error": "决策解析失败",
    "paused_by_reserve": "现金储备不足暂停开仓",
    "budget_below_min_lot": "单笔预算低于池内最低单手",
    "blocked_by_prediction": "预测战绩拦截",
}


def build_no_trade_reasons(
    *,
    pool_symbols: list[str],
    exec_targets: list[str],
    trades: list[dict[str, Any]],
    skipped_buys: list[dict[str, Any]],
    allow_entries: bool,
    held_syms: set[str],
    unfilled_slots: int,
    entries_blocked_by_regime: int,
    regime_warning: str | None,
    use_llm: bool,
    day_llm: dict[str, Any] | None,
    llm_summary: str | None,
    paused_by_reserve: bool = False,
    budget_below_min_lot: bool = False,
    blocked_by_prediction: bool = False,
) -> dict[str, Any] | None:
    """Classify why affordable targets did not produce buy trades."""
    buys = [t for t in trades if t.get("side") == "buy"]
    if buys:
        return None

    new_pool = [s for s in pool_symbols if s not in held_syms]
    if not new_pool and not skipped_buys and unfilled_slots <= 0:
        return None

    items: list[dict[str, Any]] = []
    counts: dict[str, int] = {}

    def _add(
        code: str,
        count: int,
        *,
        detail: str | None = None,
        symbols: list[str] | None = None,
    ) -> None:
        if count <= 0 or code not in NO_TRADE_REASON_LABELS:
            return
        counts[code] = counts.get(code, 0) + count
        items.append(
            {
                "code": code,
                "count": count,
                "label": NO_TRADE_REASON_LABELS[code],
                "detail": (detail or "").strip()[:300] or None,
                "symbols": [str(s) for s in (symbols or [])[:20]],
            }
        )

    budget_syms = [str(s["symbol"]) for s in skipped_buys if s.get("reason") == "lot_unaffordable" and s.get("symbol")]
    _add("budget_insufficient", len(budget_syms), symbols=budget_syms)

    reserve_syms = [str(s["symbol"]) for s in skipped_buys if s.get("reason") == "paused_by_reserve" and s.get("symbol")]
    if paused_by_reserve and not reserve_syms and new_pool:
        reserve_syms = new_pool[:1]
    _add("paused_by_reserve", len(reserve_syms) if paused_by_reserve else 0, symbols=reserve_syms)

    min_lot_syms = [
        str(s["symbol"]) for s in skipped_buys if s.get("reason") == "budget_below_min_lot" and s.get("symbol")
    ]
    if budget_below_min_lot and not min_lot_syms and new_pool:
        min_lot_syms = new_pool[:1]
    _add("budget_below_min_lot", len(min_lot_syms) if budget_below_min_lot else 0, symbols=min_lot_syms)

    if blocked_by_prediction and new_pool:
        _add("blocked_by_prediction", len(new_pool), symbols=new_pool[:20], detail=regime_warning)

    limit_syms = [str(s["symbol"]) for s in skipped_buys if s.get("reason") == "daily_limit" and s.get("symbol")]
    _add("daily_limit", len(limit_syms), symbols=limit_syms)

    regime_syms = [str(s["symbol"]) for s in skipped_buys if s.get("reason") == "regime_blocked" and s.get("symbol")]
    regime_n = len(regime_syms)
    if regime_n <= 0 and not allow_entries and new_pool:
        regime_n = int(entries_blocked_by_regime or len(new_pool))
        regime_syms = new_pool[:regime_n]
    _add("regime_blocked", regime_n, detail=regime_warning, symbols=regime_syms)

    if use_llm and day_llm:
        if day_llm.get("parse_failed"):
            _add(
                "parse_error",
                1,
                detail=str(day_llm.get("parse_error_detail") or "LLM 输出无法解析为有效动作"),
            )
        rejected_items = day_llm.get("llm_rejected_items") or []
        if rejected_items:
            syms = [str(x.get("symbol") or "") for x in rejected_items if x.get("symbol")]
            rationales = [str(x.get("rationale") or "").strip() for x in rejected_items if x.get("rationale")]
            detail = (rationales[0] if rationales else None) or llm_summary
            _add("llm_rejected", len(rejected_items), detail=detail, symbols=syms)

        outside = day_llm.get("out_of_pool_items") or []
        if outside:
            syms = [str(x.get("symbol") or "") for x in outside if x.get("symbol")]
            _add("out_of_pool", len(outside), symbols=syms)

    if unfilled_slots > 0:
        _add("out_of_pool", unfilled_slots, detail="可负担标的不足填满 TopK")

    if not use_llm and new_pool:
        skipped_syms = {str(s.get("symbol")) for s in skipped_buys if s.get("symbol")}
        exec_set = set(exec_targets)
        unexplained = [s for s in new_pool if s not in exec_set and s not in skipped_syms]
        if unexplained and not any(it["code"] == "out_of_pool" for it in items):
            _add("out_of_pool", len(unexplained), symbols=unexplained)

    if not counts:
        return None
    return {"counts": counts, "items": items, "total": sum(counts.values())}


def aggregate_no_trade_reasons(daily: list[dict[str, Any]]) -> dict[str, int]:
    dist: dict[str, int] = {}
    for row in daily:
        ntr = (row.get("meta") or {}).get("no_trade_reasons") or {}
        for code, n in (ntr.get("counts") or {}).items():
            key = str(code)
            if key in NO_TRADE_REASON_LABELS:
                dist[key] = dist.get(key, 0) + int(n)
    return dist


def _entry_blocked_note(
    *,
    affordable_n: int,
    trades: list[dict[str, Any]],
    skipped_buys: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Deprecated shim; prefer build_no_trade_reasons."""
    buys = [t for t in trades if t.get("side") == "buy"]
    if affordable_n <= 0 or buys:
        return None
    reasons: dict[str, int] = {}
    for row in skipped_buys:
        key = str(row.get("reason") or "other")
        if key == "lot_unaffordable":
            key = "budget_insufficient"
        reasons[key] = reasons.get(key, 0) + 1
    if not reasons:
        reasons["out_of_pool"] = affordable_n
    return {"affordable_n": affordable_n, "reasons": reasons}


def _record_lot_skip(skipped: list[dict[str, Any]], sym: str, price: float) -> None:
    skipped.append(
        {
            "symbol": sym,
            "price": round(float(price), 4),
            "reason": "lot_unaffordable",
            "need": round(float(price) * LOT_SIZE, 4),
        }
    )


def _pool_items_ranked(pool: dict[str, Any]) -> list[str]:
    """Full candidate pool sorted by score (desc), not truncated."""
    items = [x for x in (pool.get("items") or []) if isinstance(x, dict)]
    if items:
        ranked = sorted(
            items,
            key=lambda x: (-float(x.get("score") or 0), str(x.get("symbol") or "")),
        )
        return [normalize_symbol(str(x.get("symbol") or "")) for x in ranked if x.get("symbol")]
    return [normalize_symbol(s) for s in (pool.get("symbols") or [])]


def _pool_symbols_ranked(pool: dict[str, Any], top_k: int) -> list[str]:
    return _pool_items_ranked(pool)[:top_k]


def _per_symbol_budget(
    equity: float,
    top_k: int,
    max_position_pct: float,
    *,
    available_cash: float | None = None,
    min_cash_reserve: float = 0.0,
) -> float:
    """Legacy shim; delegates to replay_budget formula (top_k ignored)."""
    from server.trading.replay_budget import compute_per_position_budget

    cash = float(available_cash if available_cash is not None else equity)
    return compute_per_position_budget(equity, max_position_pct, cash, min_cash_reserve)


def _budget_explain(
    equity: float,
    top_k: int,
    max_position_pct: float,
    budget: float,
    *,
    available_cash: float | None = None,
    min_cash_reserve: float = 0.0,
) -> str:
    from server.trading.replay_budget import budget_explain

    cash = float(available_cash if available_cash is not None else equity)
    return budget_explain(equity, max_position_pct, cash, min_cash_reserve, budget)


def compute_price_ceiling(
    equity: float,
    top_k: int,
    max_position_pct: float,
    price_max: float | None = None,
    *,
    available_cash: float | None = None,
    min_cash_reserve: float = 0.0,
) -> dict[str, Any]:
    """Derive effective per-share price ceiling from cash-aware budget."""
    from server.trading.replay_budget import compute_price_ceiling as _ceiling

    cash = float(available_cash if available_cash is not None else equity)
    info = _ceiling(equity, max_position_pct, cash, min_cash_reserve)
    info["top_k"] = int(top_k)
    info["equity"] = round(float(equity), 4)
    if price_max is not None:
        user_cap = float(price_max)
        effective = min(user_cap, float(info["effective_price_ceiling"]))
        info["effective_price_ceiling"] = float(effective)
        info["price_max_user"] = user_cap
    return info


def _lot_cost(price: float) -> float:
    return float(buy_cash_needed(float(price), LOT_SIZE)["total_debit"])


def build_affordable_targets(
    pool: dict[str, Any],
    prices: dict[str, float],
    *,
    equity: float,
    top_k: int,
    max_position_pct: float,
    price_max: float | None = None,
    available_cash: float | None = None,
    min_cash_reserve: float = 0.0,
) -> tuple[list[str], list[dict[str, Any]], int, dict[str, Any]]:
    """Select up to top_k affordable symbols; price filter uses budget-derived ceiling."""
    k = max(1, int(top_k))
    cash = float(available_cash if available_cash is not None else equity)
    ceiling_info = compute_price_ceiling(
        equity,
        k,
        max_position_pct,
        price_max,
        available_cash=cash,
        min_cash_reserve=min_cash_reserve,
    )
    budget = float(ceiling_info["per_symbol_budget"])
    effective_ceiling = float(ceiling_info["effective_price_ceiling"])
    skipped_unaffordable: list[dict[str, Any]] = []
    targets: list[str] = []
    filtered_by_price_n = 0
    price_missing: list[str] = []

    for sym in _pool_items_ranked(pool):
        price = prices.get(sym)
        if price is None or price <= 0:
            price_missing.append(sym)
            continue
        if float(price) > effective_ceiling + 1e-9:
            filtered_by_price_n += 1
            continue
        lot_cost = _lot_cost(price)
        if lot_cost <= budget + 1e-6:
            if len(targets) < k:
                targets.append(sym)
        else:
            skipped_unaffordable.append(
                {
                    "symbol": sym,
                    "price": round(float(price), 4),
                    "lot_cost": round(lot_cost, 4),
                    "budget": round(budget, 4),
                }
            )
            logger.debug(
                "signal_replay unaffordable lot %s @%s need>=%s budget=%s ceiling=%s",
                sym,
                price,
                lot_cost,
                budget,
                effective_ceiling,
            )

    unfilled_slots = k - len(targets)
    meta = {
        **ceiling_info,
        "filtered_by_price_n": filtered_by_price_n,
        "filtered_price_max": filtered_by_price_n,
        "price_missing": price_missing,
        "pool_after_price_filter_n": len(_pool_items_ranked(pool)) - filtered_by_price_n - len(price_missing),
    }
    return targets, skipped_unaffordable, unfilled_slots, meta


def apply_price_missing_warning(
    summary: dict[str, Any],
    daily: list[dict[str, Any]],
) -> None:
    """If >50% of days have missing pool prices, attach a data-coverage warning."""
    if not daily:
        return
    days_with_missing = sum(
        1
        for row in daily
        if (row.get("meta") or {}).get("price_missing")
    )
    if days_with_missing / len(daily) > 0.5:
        summary["warning"] = "日线价格数据覆盖不足，建议先运行日线回填"


def _trading_days_held(entry: date, t: date, calendar: list[date]) -> int:
    if t <= entry:
        return 0
    return sum(1 for d in calendar if entry < d <= t)


def _sell_ret_pct(entry_price: float, qty: int, sell_price: float, sell_fee: float) -> float:
    buy_cost = float(buy_cash_needed(entry_price, qty)["total_debit"])
    proceeds = float(sell_cash_proceeds(sell_price, qty)["total_credit"])
    if buy_cost <= 0:
        return 0.0
    return (proceeds - buy_cost) / buy_cost * 100.0


def simulate_rebalance(
    portfolio: SimPortfolio,
    *,
    targets: list[str],
    prices: dict[str, float],
    trade_date: date,
    top_k: int,
    max_position_pct: float,
    allow_entries: bool = True,
    per_position_budget: float | None = None,
    skip_entry_reason: str = "regime_blocked",
) -> tuple[SimPortfolio, list[dict[str, Any]], float, list[dict[str, Any]]]:
    """Mechanical equal-weight rebalance at trade_date close prices."""
    trades: list[dict[str, Any]] = []
    skipped_buys: list[dict[str, Any]] = []
    sell_amount = 0.0
    k = max(1, int(top_k))
    target_list = [normalize_symbol(s) for s in targets[:k] if s]
    target_set = set(target_list)

    equity = _portfolio_equity(portfolio, prices, {})
    if equity <= 0:
        return portfolio, trades, sell_amount, skipped_buys

    weight = min(1.0 / k, float(max_position_pct) / 100.0)
    target_mv = equity * weight
    buy_budget = float(per_position_budget) if per_position_budget is not None else target_mv

    # 1) Exit non-targets
    for sym, pos in list(portfolio.positions.items()):
        if sym in target_set or pos.quantity <= 0:
            continue
        qty = _lot_floor(_sellable(pos, trade_date))
        if qty <= 0:
            continue
        price = prices.get(sym)
        if price is None or price <= 0:
            continue
        proceeds = sell_cash_proceeds(price, qty)
        portfolio.cash += float(proceeds["total_credit"])
        sell_amount += float(proceeds["amount"])
        pos.quantity -= qty
        if pos.quantity <= 0:
            portfolio.positions.pop(sym, None)
        trades.append(
            {
                "side": "sell",
                "symbol": sym,
                "quantity": qty,
                "price": price,
                "amount": proceeds["amount"],
                "fee": round(float(proceeds["commission"]) + float(proceeds["tax"]), 4),
                "reason": "rebalance",
            }
        )

    equity = _portfolio_equity(portfolio, prices, {})
    target_mv = equity * weight

    if not allow_entries:
        for sym in target_list:
            pos = portfolio.positions.get(sym)
            if not pos or pos.quantity <= 0:
                price = prices.get(sym)
                if price is not None and price > 0:
                    skipped_buys.append(
                        {
                            "symbol": sym,
                            "price": round(float(price), 4),
                            "reason": skip_entry_reason,
                        }
                    )
        return portfolio, trades, sell_amount, skipped_buys

    # 2) Buy / top-up targets
    for sym in target_list:
        price = prices.get(sym)
        if price is None or price <= 0:
            continue
        pos = portfolio.positions.setdefault(sym, SimPosition())
        held = pos.quantity
        current_mv = held * price
        need_mv = buy_budget - current_mv if held == 0 else target_mv - current_mv
        if need_mv < price * LOT_SIZE:
            if held == 0:
                _record_lot_skip(skipped_buys, sym, price)
            continue
        budget = min(need_mv, portfolio.cash * 0.98)
        qty = _lot_floor(budget / price)
        if qty <= 0:
            _record_lot_skip(skipped_buys, sym, price)
            continue
        need = buy_cash_needed(price, qty)
        if need["total_debit"] > portfolio.cash + 1e-6:
            qty = _lot_floor(portfolio.cash * 0.98 / (price * (1 + 0.00025)))
            if qty <= 0:
                _record_lot_skip(skipped_buys, sym, price)
                continue
            need = buy_cash_needed(price, qty)
            if need["total_debit"] > portfolio.cash + 1e-6:
                _record_lot_skip(skipped_buys, sym, price)
                continue
        portfolio.cash -= float(need["total_debit"])
        prev_qty = pos.quantity
        pos.quantity += qty
        if prev_qty + qty > 0:
            pos.cost = (pos.cost * prev_qty + price * qty) / (prev_qty + qty)
        day_key = trade_date.isoformat()
        pos.buys_on_date[day_key] = pos.buys_on_date.get(day_key, 0) + qty
        trades.append(
            {
                "side": "buy",
                "symbol": sym,
                "quantity": qty,
                "price": price,
                "amount": need["amount"],
                "fee": need["commission"],
                "reason": "rebalance",
            }
        )

    # 3) Trim overweight
    equity = _portfolio_equity(portfolio, prices, {})
    target_mv = equity * weight
    for sym in target_list:
        pos = portfolio.positions.get(sym)
        if not pos or pos.quantity <= 0:
            continue
        price = prices.get(sym)
        if price is None or price <= 0:
            continue
        current_mv = pos.quantity * price
        excess = current_mv - target_mv
        if excess < price * LOT_SIZE:
            continue
        qty = _lot_floor(min(_sellable(pos, trade_date), excess / price))
        if qty <= 0:
            continue
        proceeds = sell_cash_proceeds(price, qty)
        portfolio.cash += float(proceeds["total_credit"])
        sell_amount += float(proceeds["amount"])
        pos.quantity -= qty
        trades.append(
            {
                "side": "sell",
                "symbol": sym,
                "quantity": qty,
                "price": price,
                "amount": proceeds["amount"],
                "fee": round(float(proceeds["commission"]) + float(proceeds["tax"]), 4),
                "source": "trim",
                "reason": "rebalance",
            }
        )
        if pos.quantity <= 0:
            portfolio.positions.pop(sym, None)

    return portfolio, trades, sell_amount, skipped_buys


def simulate_rule_based(
    portfolio: SimPortfolio,
    *,
    targets: list[str],
    prices: dict[str, float],
    trade_date: date,
    calendar: list[date],
    top_k: int,
    max_position_pct: float,
    hold_days_max: int,
    take_profit_pct: float,
    stop_loss_pct: float,
    max_entries_per_day: int,
    allow_entries: bool = True,
    trailing_enabled: bool = False,
    trail_activate_pct: float = 2.0,
    trail_pct: float = 1.5,
    per_position_budget: float | None = None,
    skip_entry_reason: str = "regime_blocked",
    skip_exits: bool = False,
) -> tuple[SimPortfolio, list[dict[str, Any]], float, list[dict[str, Any]]]:
    """Rule-based short-term exits then limited new entries (as-of close on trade_date)."""
    trades: list[dict[str, Any]] = []
    skipped_buys: list[dict[str, Any]] = []
    sell_amount = 0.0
    k = max(1, int(top_k))

    # a) Exit checks before entries (conservative)
    if not skip_exits:
        for sym, pos in list(portfolio.positions.items()):
            if pos.quantity <= 0:
                continue
            price = prices.get(sym)
            if price is None or price <= 0:
                continue
            qty = _lot_floor(_sellable(pos, trade_date))
            if qty <= 0:
                continue
            entry_price = float(pos.entry_price or pos.cost or 0.0)
            if entry_price <= 0:
                continue
            entry_d = date.fromisoformat(pos.entry_date) if pos.entry_date else trade_date
            if pos.peak_price <= 0:
                pos.peak_price = max(entry_price, price)
            elif price > pos.peak_price:
                pos.peak_price = price
            ret = (price - entry_price) / entry_price * 100.0
            reason: str | None = None
            if ret >= float(take_profit_pct):
                reason = "take_profit"
            elif ret <= -float(stop_loss_pct):
                reason = "stop_loss"
            else:
                if trailing_enabled and pos.peak_price > 0:
                    peak_ret = (pos.peak_price - entry_price) / entry_price * 100.0
                    if peak_ret >= float(trail_activate_pct):
                        drawdown = (pos.peak_price - price) / pos.peak_price * 100.0
                        if drawdown >= float(trail_pct):
                            reason = "trailing"
                if reason is None and _trading_days_held(entry_d, trade_date, calendar) >= int(hold_days_max):
                    reason = "expired"
            if reason is None:
                continue
            proceeds = sell_cash_proceeds(price, qty)
            sell_fee = round(float(proceeds["commission"]) + float(proceeds["tax"]), 4)
            ret_pct = _sell_ret_pct(entry_price, qty, price, sell_fee)
            hold_days = _trading_days_held(entry_d, trade_date, calendar)
            portfolio.cash += float(proceeds["total_credit"])
            sell_amount += float(proceeds["amount"])
            pos.quantity -= qty
            if pos.quantity <= 0:
                portfolio.positions.pop(sym, None)
            trades.append(
                {
                    "side": "sell",
                    "symbol": sym,
                    "quantity": qty,
                    "price": price,
                    "amount": proceeds["amount"],
                    "fee": sell_fee,
                    "reason": reason,
                    "entry_price": round(entry_price, 4),
                    "entry_date": entry_d.isoformat(),
                    "ret_pct": round(ret_pct, 4),
                    "hold_days": hold_days,
                }
            )

    held = {s for s, p in portfolio.positions.items() if p.quantity > 0}
    candidates = [normalize_symbol(s) for s in targets if normalize_symbol(s) not in held]

    # b) New entries from ranked pool (not already held)
    if not allow_entries:
        for sym in candidates:
            price = prices.get(sym)
            if price is not None and price > 0:
                skipped_buys.append(
                    {
                        "symbol": sym,
                        "price": round(float(price), 4),
                        "reason": skip_entry_reason,
                    }
                )
        return portfolio, trades, sell_amount, skipped_buys

    entries_made = 0
    equity = _portfolio_equity(portfolio, prices, {})
    if equity <= 0:
        return portfolio, trades, sell_amount, skipped_buys

    weight = min(1.0 / k, float(max_position_pct) / 100.0)
    target_mv = float(per_position_budget) if per_position_budget is not None else equity * weight

    for i, sym in enumerate(candidates):
        if entries_made >= int(max_entries_per_day):
            for rest in candidates[i:]:
                price = prices.get(rest)
                if price is not None and price > 0:
                    skipped_buys.append(
                        {
                            "symbol": rest,
                            "price": round(float(price), 4),
                            "reason": "daily_limit",
                        }
                    )
            break
        price = prices.get(sym)
        if price is None or price <= 0:
            continue
        if target_mv < price * LOT_SIZE:
            _record_lot_skip(skipped_buys, sym, price)
            continue
        budget = min(target_mv, portfolio.cash * 0.98)
        qty = _lot_floor(budget / price)
        if qty <= 0:
            _record_lot_skip(skipped_buys, sym, price)
            continue
        need = buy_cash_needed(price, qty)
        if need["total_debit"] > portfolio.cash + 1e-6:
            qty = _lot_floor(portfolio.cash * 0.98 / (price * (1 + 0.00025)))
            if qty <= 0:
                _record_lot_skip(skipped_buys, sym, price)
                continue
            need = buy_cash_needed(price, qty)
            if need["total_debit"] > portfolio.cash + 1e-6:
                _record_lot_skip(skipped_buys, sym, price)
                continue
        portfolio.cash -= float(need["total_debit"])
        pos = SimPosition()
        pos.quantity = qty
        pos.cost = price
        pos.entry_date = trade_date.isoformat()
        pos.entry_price = price
        pos.peak_price = price
        day_key = trade_date.isoformat()
        pos.buys_on_date[day_key] = qty
        portfolio.positions[sym] = pos
        entries_made += 1
        trades.append(
            {
                "side": "buy",
                "symbol": sym,
                "quantity": qty,
                "price": price,
                "amount": need["amount"],
                "fee": need["commission"],
                "reason": "entry",
                "entry_price": round(price, 4),
                "entry_date": trade_date.isoformat(),
            }
        )

    return portfolio, trades, sell_amount, skipped_buys


def compute_trade_stats(
    daily: list[dict[str, Any]],
    *,
    initial_cash: float,
) -> dict[str, Any]:
    closed: list[dict[str, Any]] = []
    total_fees = 0.0
    exit_reason_dist: dict[str, int] = {}

    for row in daily:
        for tr in row.get("trades") or []:
            total_fees += float(tr.get("fee") or 0)
            if tr.get("side") == "sell" and tr.get("ret_pct") is not None:
                closed.append(tr)
                reason = str(tr.get("reason") or "unknown")
                exit_reason_dist[reason] = exit_reason_dist.get(reason, 0) + 1

    closed_trades = len(closed)
    wins = [float(c["ret_pct"]) for c in closed if float(c["ret_pct"]) > 0]
    losses = [float(c["ret_pct"]) for c in closed if float(c["ret_pct"]) <= 0]
    win_rate = len(wins) / closed_trades if closed_trades else 0.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    expectancy = win_rate * avg_win + (1.0 - win_rate) * avg_loss if closed_trades else 0.0
    hold_vals = [float(c.get("hold_days") or 0) for c in closed]
    avg_hold = sum(hold_vals) / len(hold_vals) if hold_vals else 0.0
    fee_ratio = total_fees / initial_cash * 100.0 if initial_cash > 0 else 0.0
    payoff_ratio: float | None = None
    if avg_loss < 0 and avg_win > 0:
        payoff_ratio = round(avg_win / abs(avg_loss), 4)

    return {
        "closed_trades": closed_trades,
        "win_rate": round(win_rate, 6),
        "avg_win": round(avg_win, 6),
        "avg_loss": round(avg_loss, 6),
        "expectancy_pct": round(expectancy, 6),
        "payoff_ratio": payoff_ratio,
        "avg_hold_days": round(avg_hold, 4),
        "fee_ratio_pct": round(fee_ratio, 6),
        "exit_reason_dist": exit_reason_dist,
        "sample_too_small": closed_trades < 5,
    }


def summarize_replay(
    daily: list[dict[str, Any]],
    *,
    initial_cash: float,
    bench_daily: list[dict[str, Any]],
) -> dict[str, Any]:
    if not daily:
        return {
            "annual_return": 0.0,
            "sharpe": 0.0,
            "max_drawdown": 0.0,
            "cumulative_return": 0.0,
            "win_rate": 0.0,
            "turnover": 0.0,
            "excess_cumulative": 0.0,
            "bench_cumulative_return": 0.0,
            "n_days": 0,
        }

    equities = [float(d["equity"]) for d in daily]
    rets: list[float] = []
    for i in range(1, len(equities)):
        prev, cur = equities[i - 1], equities[i]
        rets.append((cur - prev) / prev if prev > 0 else 0.0)

    bench_eq = [float(b["equity"]) for b in bench_daily] if bench_daily else []
    bench_rets: list[float] = []
    for i in range(1, len(bench_eq)):
        prev, cur = bench_eq[i - 1], bench_eq[i]
        bench_rets.append((cur - prev) / prev if prev > 0 else 0.0)

    n = len(rets)
    mean = sum(rets) / n if n else 0.0
    var = sum((r - mean) ** 2 for r in rets) / n if n else 0.0
    std = math.sqrt(var)
    sharpe = (mean / std * math.sqrt(252)) if std > 1e-12 else 0.0

    peak = equities[0]
    max_dd = 0.0
    for eq in equities:
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak)

    total_ret = equities[-1] / initial_cash - 1.0 if initial_cash > 0 else 0.0
    years = n / 252.0 if n else 0.0
    annual = ((1.0 + total_ret) ** (1.0 / years) - 1.0) if years > 0 and total_ret > -1 else total_ret

    bench_total = bench_eq[-1] / bench_eq[0] - 1.0 if len(bench_eq) >= 2 and bench_eq[0] > 0 else 0.0
    excess_cum = total_ret - bench_total
    win_rate = sum(1 for r in rets if r > 0) / n if n else 0.0

    sell_total = sum(float(d.get("sell_amount") or 0) for d in daily)
    avg_eq = sum(equities) / len(equities) if equities else 1.0
    turnover = sell_total / avg_eq if avg_eq > 0 else 0.0

    return {
        "annual_return": round(float(annual), 6),
        "sharpe": round(float(sharpe), 6),
        "max_drawdown": round(float(max_dd), 6),
        "cumulative_return": round(float(total_ret), 6),
        "win_rate": round(float(win_rate), 6),
        "turnover": round(float(turnover), 6),
        "excess_cumulative": round(float(excess_cum), 6),
        "bench_cumulative_return": round(float(bench_total), 6),
        "n_days": len(daily),
    }


async def run_signal_replay(
    *,
    start: date,
    end: date,
    top_k: int = 4,
    max_position_pct: float = 40.0,
    initial_cash: float = DEFAULT_INITIAL_CASH,
    universe: str = "CSI300",
    exit_mode: str = "rebalance",
    hold_days_max: int = 3,
    take_profit_pct: float = 5.0,
    stop_loss_pct: float = 2.5,
    max_entries_per_day: int = 2,
    price_max: float | None = None,
    market_filter: str = "none",
    trailing_enabled: bool = False,
    trail_activate_pct: float = 2.0,
    trail_pct: float = 1.5,
    decision_mode: str = "mechanical",
    llm_model: str | None = None,
    min_cash_reserve: float | None = None,
    hard_stop_pct: float = 10.0,
    prediction_lookback_days: int = 5,
    prediction_hit_threshold: float = 0.55,
    prediction_min_samples: int = 10,
    prediction_bull_threshold: float = 0.6,
    run_id: str | None = None,
    persist: bool = True,
    matrix_id: str | None = None,
    matrix_combo_key: str | None = None,
    matrix_window_key: str | None = None,
) -> dict[str, Any]:
    if end < start:
        raise ValueError("end before start")
    if (end - start).days > MAX_RANGE_DAYS:
        raise ValueError(f"range exceeds {MAX_RANGE_DAYS} days")

    calendar = trading_days_between(start, end)
    if not calendar:
        raise ValueError("no trading days in range")

    from server.trading.prediction_filter import evaluate_market_filter
    from server.trading.regime_filter import (
        count_regime_blocked_entries,
        normalize_exit_mode,
        normalize_market_filter,
    )
    from server.trading.replay_budget import (
        evaluate_entry_gates,
        pool_min_lot_cost,
        resolve_min_cash_reserve,
    )

    mf = normalize_market_filter(market_filter)
    exit_internal = normalize_exit_mode(exit_mode)
    index_closes = await _load_index_closes(start=start, end=end, lookback_days=120)

    portfolio = SimPortfolio(cash=float(initial_cash))
    last_close: dict[str, float] = {}
    close_cache: dict[str, dict[str, float]] = {}
    daily_rows: list[dict[str, Any]] = []
    bench_rows: list[dict[str, Any]] = []

    bench_symbol = normalize_symbol(HS300_SYMBOL)
    bench_base: float | None = None
    total_days = len(calendar)
    last_flushed = 0
    from server.config import get_settings

    commit_every = max(1, int(get_settings().replay_commit_every))

    mode = (decision_mode or "mechanical").strip().lower()
    use_llm = mode == "llm"
    if use_llm:
        from server.core.llm_budget import llm_task_budget_skip

        skip = await llm_task_budget_skip("signal_replay.llm")
        if skip:
            raise ValueError("paused_by_budget")
    llm_stats: dict[str, Any] = {
        "calls": 0,
        "failures": 0,
        "guard_blocked": 0,
        "pool_rejected": 0,
        "consult_veto": 0,
    }
    contamination_risk = False
    last_llm_summary: str | None = None
    if use_llm:
        from server.trading.replay_llm import knowledge_contamination_risk

        contamination_risk = knowledge_contamination_risk(start)

    for idx, t in enumerate(calendar, start=1):
        needed = {bench_symbol} | set(portfolio.positions.keys())
        bundle = await build_market_bundle_asof(t, universe=universe, calendar=calendar)
        composite = (bundle.get("rank_by_composite") or {}).get("data") or {}
        pool = build_candidate_pool(bundle)
        ranked_syms = _pool_items_ranked(pool)
        needed |= set(ranked_syms) | set(portfolio.positions.keys())

        day_closes = await _load_closes(needed, {t})
        for sym, by_d in day_closes.items():
            close_cache.setdefault(sym, {}).update(by_d)

        prices: dict[str, float] = {}
        for sym in needed:
            px = _resolve_close(sym, t, close_cache, last_close)
            if px is not None and px > 0:
                prices[sym] = px

        pre_equity = _portfolio_equity(portfolio, prices, last_close)
        reserve = resolve_min_cash_reserve(
            user_value=min_cash_reserve,
            pool_symbols=ranked_syms,
            prices=prices,
        )
        pool_min_lot = pool_min_lot_cost(ranked_syms, prices)
        pool_symbols, skipped_unaffordable, unfilled_slots, day_meta = build_affordable_targets(
            pool,
            prices,
            equity=pre_equity,
            top_k=top_k,
            max_position_pct=max_position_pct,
            price_max=price_max,
            available_cash=portfolio.cash,
            min_cash_reserve=reserve,
        )
        per_position_budget = float(day_meta.get("per_position_budget") or 0)
        gates = evaluate_entry_gates(portfolio.cash, reserve, per_position_budget, pool_min_lot)
        day_meta.update(gates)
        day_meta["min_cash_reserve"] = round(reserve, 4)
        priced_n = _count_priced(ranked_syms, prices)
        affordable_n = len(pool_symbols)
        day_meta["priced_n"] = priced_n
        day_meta["affordable_n"] = affordable_n
        day_meta["composite_long_n"] = len(composite.get("long") or [])
        if composite.get("reason"):
            day_meta["composite_reason"] = str(composite.get("reason"))
        empty_reason = _pool_empty_reason(pool, composite)
        if empty_reason:
            day_meta["pool_empty_reason"] = empty_reason
        if day_meta.get("price_missing"):
            day_meta["price_missing"] = list(day_meta["price_missing"])[:20]

        regime_blocked, regime_warning, regime_meta = await evaluate_market_filter(
            mf,
            t,
            calendar,
            index_closes,
            ranked_syms,
            prediction_lookback_days=prediction_lookback_days,
            prediction_hit_threshold=prediction_hit_threshold,
            prediction_min_samples=prediction_min_samples,
            prediction_bull_threshold=prediction_bull_threshold,
        )
        allow_entries = not regime_blocked
        skip_entry_reason = "regime_blocked"
        if gates.get("paused_by_reserve"):
            allow_entries = False
            skip_entry_reason = "paused_by_reserve"
            sched_log.info(
                "signal_replay %s: paused_by_reserve cash=%.2f reserve=%.2f",
                t.isoformat(),
                portfolio.cash,
                reserve,
            )
        elif gates.get("budget_below_min_lot"):
            allow_entries = False
            skip_entry_reason = "budget_below_min_lot"
            sched_log.info(
                "signal_replay %s: budget_below_min_lot budget=%.2f min_lot=%s",
                t.isoformat(),
                per_position_budget,
                pool_min_lot,
            )
        blocked_by_prediction = bool(regime_meta.get("blocked_by_prediction"))
        if regime_meta:
            day_meta.update(regime_meta)
        if regime_warning:
            day_meta["regime_warning"] = regime_warning
            sched_log.warning("signal_replay regime %s: %s", t.isoformat(), regime_warning)

        held_syms = {s for s, p in portfolio.positions.items() if p.quantity > 0}
        entries_blocked_by_regime = count_regime_blocked_entries(
            pool_symbols,
            held_syms,
            max_entries_per_day=max_entries_per_day if exit_internal in {"conservative", "aggressive"} else top_k,
            blocked=regime_blocked or not allow_entries,
        )
        if entries_blocked_by_regime > 0:
            day_meta["entries_blocked_by_regime"] = entries_blocked_by_regime

        exec_targets = pool_symbols
        day_llm: dict[str, Any] | None = None
        if use_llm:
            from server.trading.replay_llm import (
                build_replay_llm_bundle,
                llm_decision_to_targets,
                persist_replay_decision,
                replay_llm_decide_day,
                replay_progress_snapshot,
            )

            progress = replay_progress_snapshot(
                equity=pre_equity,
                initial_cash=float(initial_cash),
                day_index=idx,
                total_days=total_days,
            )
            llm_bundle = await build_replay_llm_bundle(
                trade_date=t,
                portfolio=portfolio,
                prices=prices,
                market_bundle=bundle,
                candidate_pool=pool,
                initial_cash=float(initial_cash),
                day_index=idx,
                total_days=total_days,
                last_decision_summary=last_llm_summary,
            )
            decision, llm_meta = await replay_llm_decide_day(
                llm_bundle,
                progress,
                pool,
                llm_model=llm_model,
            )
            llm_stats["calls"] += 1
            if not llm_meta.get("ok", True):
                llm_stats["failures"] += 1
            last_llm_summary = str(decision.get("summary") or "")
            exec_targets, day_llm = llm_decision_to_targets(
                decision,
                candidate_pool=pool,
                portfolio=portfolio,
                prices=prices,
                trade_date=t,
                top_k=top_k,
                max_position_pct=max_position_pct,
                mechanical_targets=pool_symbols,
                llm_failed=not llm_meta.get("ok", True),
                parse_failed=bool(llm_meta.get("parse_error")),
            )
            if llm_meta.get("parse_error"):
                day_llm["parse_failed"] = True
                day_llm["parse_error_detail"] = ", ".join(llm_meta.get("parse_warnings") or [])[:200]
            llm_chosen = list(day_llm.get("llm_chosen_symbols") or [])
            if llm_chosen:
                llm_meta["llm_chosen_symbol"] = llm_chosen[0]
                llm_meta["llm_chosen_symbols"] = llm_chosen
            for k in ("guard_blocked", "pool_rejected", "consult_veto"):
                llm_stats[k] += int(day_llm.get(k) or 0)
            day_meta["llm"] = {
                **day_llm,
                "summary": last_llm_summary,
                "latency_ms": llm_meta.get("latency_ms"),
                "llm_chosen_symbol": llm_meta.get("llm_chosen_symbol"),
                "llm_chosen_symbols": llm_chosen,
                "action_rationale_mismatch": llm_meta.get("action_rationale_mismatch") or [],
            }
            if llm_meta.get("llm_chosen_symbol"):
                day_meta["llm_chosen_symbol"] = llm_meta["llm_chosen_symbol"]
            if llm_chosen:
                day_meta["llm_chosen_symbols"] = llm_chosen
            if run_id and persist:
                await persist_replay_decision(run_id, t, llm_meta)

        exit_decisions: list[dict[str, Any]] = []
        if exit_internal == "aggressive":
            from server.trading.replay_exit_aggressive import apply_aggressive_exits

            portfolio, exit_trades, exit_sell_amount, exit_decisions, exit_warnings = await apply_aggressive_exits(
                portfolio,
                prices=prices,
                trade_date=t,
                calendar=calendar,
                hard_stop_pct=hard_stop_pct,
                pool_symbols=ranked_syms,
                llm_model=llm_model,
                run_id=run_id,
                persist=persist,
            )
            if exit_warnings:
                day_meta["exit_warnings"] = exit_warnings
            day_meta["exit_decisions"] = exit_decisions
            sell_amount = exit_sell_amount
            trades = list(exit_trades)
            skipped_buys = []
            portfolio, entry_trades, _, skipped_buys = simulate_rule_based(
                portfolio,
                targets=exec_targets,
                prices=prices,
                trade_date=t,
                calendar=calendar,
                top_k=top_k,
                max_position_pct=max_position_pct,
                hold_days_max=hold_days_max,
                take_profit_pct=take_profit_pct,
                stop_loss_pct=stop_loss_pct,
                max_entries_per_day=max_entries_per_day,
                allow_entries=allow_entries,
                trailing_enabled=bool(trailing_enabled),
                trail_activate_pct=float(trail_activate_pct),
                trail_pct=float(trail_pct),
                per_position_budget=per_position_budget,
                skip_entry_reason=skip_entry_reason,
                skip_exits=True,
            )
            trades.extend(entry_trades)
        elif exit_internal == "conservative":
            portfolio, trades, sell_amount, skipped_buys = simulate_rule_based(
                portfolio,
                targets=exec_targets,
                prices=prices,
                trade_date=t,
                calendar=calendar,
                top_k=top_k,
                max_position_pct=max_position_pct,
                hold_days_max=hold_days_max,
                take_profit_pct=take_profit_pct,
                stop_loss_pct=stop_loss_pct,
                max_entries_per_day=max_entries_per_day,
                allow_entries=allow_entries,
                trailing_enabled=bool(trailing_enabled),
                trail_activate_pct=float(trail_activate_pct),
                trail_pct=float(trail_pct),
                per_position_budget=per_position_budget,
                skip_entry_reason=skip_entry_reason,
            )
        else:
            portfolio, trades, sell_amount, skipped_buys = simulate_rebalance(
                portfolio,
                targets=exec_targets,
                prices=prices,
                trade_date=t,
                top_k=top_k,
                max_position_pct=max_position_pct,
                allow_entries=allow_entries,
                per_position_budget=per_position_budget,
                skip_entry_reason=skip_entry_reason,
            )

        equity = _portfolio_equity(portfolio, prices, last_close)
        positions_out = []
        for sym, pos in portfolio.positions.items():
            if pos.quantity <= 0:
                continue
            close_px = _resolve_close(sym, t, close_cache, last_close)
            positions_out.append(
                {
                    "symbol": sym,
                    "quantity": pos.quantity,
                    "cost": round(pos.cost, 4),
                    "close": close_px,
                    "entry_date": pos.entry_date,
                    "entry_price": round(pos.entry_price, 4) if pos.entry_price else None,
                }
            )

        no_trade_reasons = build_no_trade_reasons(
            pool_symbols=pool_symbols,
            exec_targets=exec_targets,
            trades=trades,
            skipped_buys=skipped_buys,
            allow_entries=allow_entries,
            held_syms=held_syms,
            unfilled_slots=unfilled_slots,
            entries_blocked_by_regime=entries_blocked_by_regime,
            regime_warning=regime_warning,
            use_llm=use_llm,
            day_llm=day_llm,
            llm_summary=last_llm_summary if use_llm else None,
            paused_by_reserve=bool(gates.get("paused_by_reserve")),
            budget_below_min_lot=bool(gates.get("budget_below_min_lot")),
            blocked_by_prediction=blocked_by_prediction,
        )
        if no_trade_reasons:
            day_meta["no_trade_reasons"] = no_trade_reasons
            day_meta["entry_blocked"] = {
                "affordable_n": affordable_n,
                "reasons": no_trade_reasons["counts"],
            }

        pool_n = len(ranked_syms)
        filtered_price_n = int(day_meta.get("filtered_by_price_n") or 0)
        sched_log.info(
            "signal_replay pool %s: 池 %d 只 → 价格过滤 %d 只（上限 %.2f 元，%s）→ 可负担 %d 只",
            t.isoformat(),
            pool_n,
            filtered_price_n,
            float(day_meta.get("effective_price_ceiling") or 0),
            day_meta.get("budget_explain") or "",
            affordable_n,
        )
        sched_log.debug(
            "signal_replay_diag %s",
            json.dumps(
                {
                    "date": t.isoformat(),
                    "raw_pool_n": pool_n,
                    "priced_n": priced_n,
                    "affordable_n": affordable_n,
                    "filtered_by_price_n": filtered_price_n,
                    "effective_price_ceiling": day_meta.get("effective_price_ceiling"),
                    "per_symbol_budget": day_meta.get("per_symbol_budget"),
                    "trades": len(trades),
                    "skipped_unaffordable_n": len(skipped_unaffordable),
                    "pool_empty_reason": empty_reason,
                },
                ensure_ascii=False,
            ),
        )

        daily_rows.append(
            {
                "trade_date": t.isoformat(),
                "equity": round(equity, 4),
                "cash": round(portfolio.cash, 4),
                "positions": positions_out,
                "trades": trades,
                "skipped_buys": skipped_buys,
                "skipped_unaffordable": skipped_unaffordable,
                "unfilled_slots": unfilled_slots,
                "meta": day_meta,
                "raw_pool_n": len(ranked_syms),
                "pool": exec_targets if use_llm else pool_symbols,
                "pool_mechanical": pool_symbols if use_llm else None,
                "pool_llm": exec_targets if use_llm else None,
                "sell_amount": round(sell_amount, 4),
            }
        )

        bpx = prices.get(bench_symbol) or _resolve_close(bench_symbol, t, close_cache, last_close)
        if bpx is not None and bpx > 0:
            if bench_base is None:
                bench_base = bpx
            bench_eq = initial_cash * (bpx / bench_base) if bench_base else initial_cash
            bench_rows.append({"trade_date": t.isoformat(), "equity": round(bench_eq, 4), "close": bpx})

        if run_id and persist and (
            idx == 1 or idx == total_days or idx % commit_every == 0
        ):
            batch = daily_rows[last_flushed:]
            await checkpoint_run(
                run_id,
                batch,
                done=idx,
                total=total_days,
                current_date=t,
            )
            last_flushed = len(daily_rows)

    summary = summarize_replay(daily_rows, initial_cash=initial_cash, bench_daily=bench_rows)
    apply_price_missing_warning(summary, daily_rows)
    summary["no_trade_reason_dist"] = aggregate_no_trade_reasons(daily_rows)
    if use_llm:
        summary["llm_stats"] = llm_stats
    if exit_internal in {"conservative", "aggressive"}:
        summary["trade_stats"] = compute_trade_stats(daily_rows, initial_cash=initial_cash)
    rid = run_id or uuid4().hex
    result = {
        "id": rid,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "params": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "top_k": int(top_k),
            "max_position_pct": float(max_position_pct),
            "initial_cash": float(initial_cash),
            "universe": universe,
            "exit_mode": exit_mode,
            "hold_days_max": int(hold_days_max),
            "take_profit_pct": float(take_profit_pct),
            "stop_loss_pct": float(stop_loss_pct),
            "max_entries_per_day": int(max_entries_per_day),
            "market_filter": mf,
            "trailing_enabled": bool(trailing_enabled),
            "trail_activate_pct": float(trail_activate_pct),
            "trail_pct": float(trail_pct),
            "decision_mode": mode,
            "llm_model": llm_model,
            "min_cash_reserve": float(min_cash_reserve) if min_cash_reserve is not None else None,
            "hard_stop_pct": float(hard_stop_pct),
            "prediction_lookback_days": int(prediction_lookback_days),
            "prediction_hit_threshold": float(prediction_hit_threshold),
            "prediction_min_samples": int(prediction_min_samples),
            "prediction_bull_threshold": float(prediction_bull_threshold),
            "contamination_risk": contamination_risk,
            **(
                {
                    "matrix_id": matrix_id,
                    "matrix_combo_key": matrix_combo_key,
                    "matrix_window_key": matrix_window_key,
                }
                if matrix_id
                else {}
            ),
        },
        "status": "done",
        "summary": summary,
        "daily": daily_rows,
        "benchmark": bench_rows,
        "n_daily": len(daily_rows),
    }
    if persist:
        remaining = daily_rows[last_flushed:]
        await persist_signal_replay(result, daily_slice=remaining)
    return result


def _daily_model(run_id: str, row_d: dict[str, Any]) -> SignalReplayDaily:
    td = date.fromisoformat(str(row_d["trade_date"])[:10])
    return SignalReplayDaily(
        run_id=run_id,
        trade_date=td,
        equity=float(row_d["equity"]),
        cash=float(row_d["cash"]),
        positions=list(row_d.get("positions") or []),
        trades=list(row_d.get("trades") or []),
        skipped_buys=list(row_d.get("skipped_buys") or []),
        skipped_unaffordable=list(row_d.get("skipped_unaffordable") or []),
        unfilled_slots=int(row_d.get("unfilled_slots") or 0),
        meta=dict(row_d.get("meta") or {}),
        raw_pool_n=int(row_d.get("raw_pool_n") or 0),
        pool=list(row_d.get("pool") or []),
    )


async def upsert_signal_replay_daily(run_id: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    factory = get_session_factory()
    async with factory() as db:
        for row_d in rows:
            await db.merge(_daily_model(run_id, row_d))
        await db.commit()


async def persist_signal_replay(
    result: dict[str, Any],
    *,
    daily_slice: list[dict[str, Any]] | None = None,
) -> str:
    run_id = str(result["id"])
    rows = daily_slice if daily_slice is not None else list(result.get("daily") or [])
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(SignalReplayRun, run_id)
        if row is None:
            db.add(
                SignalReplayRun(
                    id=run_id,
                    params=dict(result.get("params") or {}),
                    status=str(result.get("status") or "done"),
                    summary=dict(result.get("summary") or {}),
                )
            )
        else:
            row.params = dict(result.get("params") or {})
            row.status = str(result.get("status") or "done")
            row.summary = dict(result.get("summary") or {})
        for row_d in rows:
            await db.merge(_daily_model(run_id, row_d))
        await db.commit()
    return run_id


async def create_run_record(run_id: str, *, params: dict[str, Any]) -> None:
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            SignalReplayRun(
                id=run_id,
                params=params,
                status="running",
                summary={},
            )
        )
        await db.commit()


async def finish_run(run_id: str, *, status: str, summary: dict[str, Any]) -> None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(SignalReplayRun, run_id)
        if row is None:
            return
        row.status = status
        row.summary = dict(summary or {})
        await db.commit()


async def update_progress(
    run_id: str,
    *,
    done: int,
    total: int,
    current_date: date,
) -> None:
    """Lightweight in-run progress for polling UI (does not touch daily rows)."""
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(SignalReplayRun, run_id)
        if row is None or row.status != "running":
            return
        summary = dict(row.summary or {})
        summary["progress"] = {
            "done": int(done),
            "total": int(total),
            "current_date": current_date.isoformat(),
        }
        row.summary = summary
        await db.commit()


async def checkpoint_run(
    run_id: str,
    daily_batch: list[dict[str, Any]],
    *,
    done: int,
    total: int,
    current_date: date,
) -> None:
    """Incremental daily upsert + progress (single commit for polling UI)."""
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(SignalReplayRun, run_id)
        if row is None or row.status != "running":
            return
        for row_d in daily_batch:
            await db.merge(_daily_model(run_id, row_d))
        summary = dict(row.summary or {})
        summary["progress"] = {
            "done": int(done),
            "total": int(total),
            "current_date": current_date.isoformat(),
        }
        row.summary = summary
        await db.commit()


async def execute_run_background(
    run_id: str,
    *,
    start: date,
    end: date,
    top_k: int,
    max_position_pct: float,
    initial_cash: float,
    universe: str,
    exit_mode: str = "rebalance",
    hold_days_max: int = 3,
    take_profit_pct: float = 5.0,
    stop_loss_pct: float = 2.5,
    max_entries_per_day: int = 2,
    price_max: float | None = None,
) -> None:
    try:
        result = await run_signal_replay(
            start=start,
            end=end,
            top_k=top_k,
            max_position_pct=max_position_pct,
            initial_cash=initial_cash,
            universe=universe,
            exit_mode=exit_mode,
            hold_days_max=hold_days_max,
            take_profit_pct=take_profit_pct,
            stop_loss_pct=stop_loss_pct,
            max_entries_per_day=max_entries_per_day,
            price_max=price_max,
            run_id=run_id,
            persist=True,
        )
        await finish_run(run_id, status="done", summary=result.get("summary") or {})
    except Exception as exc:  # noqa: BLE001
        logger.exception("signal replay failed run_id=%s: %s", run_id, exc)
        await finish_run(run_id, status="failed", summary={"error": str(exc)})


def _run_dict(row: SignalReplayRun) -> dict[str, Any]:
    return {
        "id": row.id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "params": dict(row.params or {}),
        "status": row.status,
        "summary": dict(row.summary or {}),
    }


def _daily_dict(row: SignalReplayDaily) -> dict[str, Any]:
    return {
        "trade_date": row.trade_date.isoformat(),
        "equity": row.equity,
        "cash": row.cash,
        "positions": list(row.positions or []),
        "trades": list(row.trades or []),
        "skipped_buys": list(row.skipped_buys or []),
        "skipped_unaffordable": list(row.skipped_unaffordable or []),
        "unfilled_slots": int(row.unfilled_slots or 0),
        "meta": dict(row.meta or {}),
        "raw_pool_n": int(row.raw_pool_n or 0),
        "pool": list(row.pool or []),
    }


async def list_signal_replay_runs(
    *,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    factory = get_session_factory()
    lim = min(max(int(page_size or 20), 1), 100)
    pg = max(int(page or 1), 1)
    off = (pg - 1) * lim
    async with factory() as db:
        total = int((await db.execute(select(func.count()).select_from(SignalReplayRun))).scalar() or 0)
        rows = (
            await db.execute(
                select(SignalReplayRun)
                .order_by(SignalReplayRun.created_at.desc())
                .offset(off)
                .limit(lim)
            )
        ).scalars().all()
    return {
        "items": [_run_dict(r) for r in rows],
        "total": total,
        "page": pg,
        "page_size": lim,
    }


async def get_signal_replay_run(
    run_id: str,
    *,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any] | None:
    factory = get_session_factory()
    lim = min(max(int(page_size or 20), 1), 100)
    pg = max(int(page or 1), 1)
    off = (pg - 1) * lim
    async with factory() as db:
        run = await db.get(SignalReplayRun, run_id)
        if run is None:
            return None
        total_daily = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(SignalReplayDaily)
                    .where(SignalReplayDaily.run_id == run_id)
                )
            ).scalar()
            or 0
        )
        daily = (
            await db.execute(
                select(SignalReplayDaily)
                .where(SignalReplayDaily.run_id == run_id)
                .order_by(SignalReplayDaily.trade_date.asc())
                .offset(off)
                .limit(lim)
            )
        ).scalars().all()
    out = _run_dict(run)
    out["daily"] = [_daily_dict(d) for d in daily]
    out["daily_total"] = total_daily
    out["daily_page"] = pg
    out["daily_page_size"] = lim
    eq_series = await _equity_series(run_id)
    out["equity_series"] = eq_series.get("equity_series") or []
    out["benchmark_series"] = eq_series.get("benchmark_series") or []
    out["recent_daily"] = await _recent_daily(run_id, n=20)
    return out


async def _equity_series(run_id: str) -> dict[str, Any]:
    factory = get_session_factory()
    params: dict[str, Any] = {}
    async with factory() as db:
        run = await db.get(SignalReplayRun, run_id)
        if run:
            params = dict(run.params or {})
        rows = (
            await db.execute(
                select(SignalReplayDaily.trade_date, SignalReplayDaily.equity)
                .where(SignalReplayDaily.run_id == run_id)
                .order_by(SignalReplayDaily.trade_date.asc())
            )
        ).all()
    initial = float(params.get("initial_cash") or DEFAULT_INITIAL_CASH)
    equity_series = [{"trade_date": r[0].isoformat(), "equity": float(r[1])} for r in rows]
    bench_series: list[dict[str, Any]] = []
    if rows:
        start_d, end_d = rows[0][0], rows[-1][0]
        cal = trading_days_between(start_d, end_d)
        closes = await _load_closes({normalize_symbol(HS300_SYMBOL)}, set(cal))
        by_d = closes.get(normalize_symbol(HS300_SYMBOL)) or {}
        base = None
        for d in cal:
            px = by_d.get(d.isoformat())
            if px is None or px <= 0:
                continue
            if base is None:
                base = px
            bench_series.append(
                {"trade_date": d.isoformat(), "equity": round(initial * (px / base), 4)}
            )
    return {"equity_series": equity_series, "benchmark_series": bench_series}


async def _recent_daily(run_id: str, *, n: int = 20) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(SignalReplayDaily)
                .where(SignalReplayDaily.run_id == run_id)
                .order_by(SignalReplayDaily.trade_date.desc())
                .limit(n)
            )
        ).scalars().all()
    return [_daily_dict(r) for r in reversed(rows)]


async def delete_signal_replay_run(run_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        run = await db.get(SignalReplayRun, run_id)
        if run is None:
            return None
        await db.delete(run)
        await db.commit()
        return {"ok": True, "deleted": run_id}
