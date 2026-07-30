"""LLM-driven aggressive exit mode for signal replay."""

from __future__ import annotations

import json
import logging
import time
from datetime import date
from typing import Any, Awaitable, Callable
from uuid import uuid4

from server.market.symbol_sources import normalize_symbol
from server.trading.engine import LOT_SIZE
from server.trading.llm_decision_parse import parse_llm_decision
from server.trading.replay_llm import persist_replay_decision
from server.trading.signal_replay import (
    SimPortfolio,
    SimPosition,
    _lot_floor,
    _sell_ret_pct,
    _sellable,
    _trading_days_held,
)

logger = logging.getLogger(__name__)

LlmExitFn = Callable[..., Awaitable[tuple[dict[str, Any], dict[str, Any]]]]


def _position_pnl_pct(entry_price: float, price: float) -> float:
    if entry_price <= 0:
        return 0.0
    return (float(price) - float(entry_price)) / float(entry_price) * 100.0


def _build_exit_input_summary(
    sym: str,
    pos: SimPosition,
    price: float,
    trade_date: date,
    calendar: list[date],
    pool_symbols: list[str],
) -> str:
    entry_price = float(pos.entry_price or pos.cost or 0.0)
    entry_d = date.fromisoformat(pos.entry_date) if pos.entry_date else trade_date
    hold_days = _trading_days_held(entry_d, trade_date, calendar)
    pnl = _position_pnl_pct(entry_price, price)
    in_pool = sym in set(pool_symbols)
    return (
        f"symbol={sym} entry={entry_price:.2f} close={price:.2f} "
        f"pnl_pct={pnl:.2f} hold_days={hold_days} in_pool={in_pool}"
    )


async def _default_llm_exit_decide(
    bundle: dict[str, Any],
    *,
    llm_model: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from server.trading.auto_trade import llm_decide

    t0 = time.perf_counter()
    try:
        decision = await llm_decide(bundle, progress={}, candidate_pool={"symbols": bundle.get("pool_symbols") or []})
        latency_ms = int((time.perf_counter() - t0) * 1000)
        meta = {"ok": True, "latency_ms": latency_ms, "llm_model": llm_model}
        return decision, meta
    except Exception as exc:  # noqa: BLE001
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return (
            {"summary": "exit LLM failed", "actions": [{"symbol": "", "side": "hold", "rationale": str(exc)}]},
            {"ok": False, "error": str(exc), "latency_ms": latency_ms, "llm_model": llm_model},
        )


async def decide_position_exit(
    *,
    sym: str,
    pos: SimPosition,
    price: float,
    trade_date: date,
    calendar: list[date],
    pool_symbols: list[str],
    llm_model: str | None,
    llm_fn: LlmExitFn | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Return (action hold|sell, rationale, meta)."""
    decide = llm_fn or _default_llm_exit_decide
    input_summary = _build_exit_input_summary(sym, pos, price, trade_date, calendar, pool_symbols)
    bundle = {
        "trade_date": trade_date.isoformat(),
        "exit_review": True,
        "position": {
            "symbol": sym,
            "quantity": pos.quantity,
            "entry_price": pos.entry_price or pos.cost,
            "close": price,
            "pnl_pct": _position_pnl_pct(float(pos.entry_price or pos.cost or 0), price),
        },
        "pool_symbols": pool_symbols,
    }
    raw, llm_meta = await decide(bundle, llm_model=llm_model)
    parsed, parse_meta = parse_llm_decision(raw)
    action = "hold"
    rationale = str(parsed.get("summary") or "")
    for act in parsed.get("actions") or []:
        if not isinstance(act, dict):
            continue
        side = str(act.get("side") or "hold").lower()
        act_sym = normalize_symbol(str(act.get("symbol") or ""))
        if act_sym and act_sym != sym:
            continue
        if side == "sell":
            action = "sell"
            rationale = str(act.get("rationale") or rationale)
            break
        if side in {"hold", "reject"}:
            action = "hold"
            rationale = str(act.get("rationale") or rationale)
    meta = {
        **llm_meta,
        **parse_meta,
        "input_summary": input_summary,
        "output_raw": json.dumps(parsed, ensure_ascii=False),
        "rationale": rationale[:8000],
        "kind": "exit",
        "symbol": sym,
        "action": action,
    }
    if not llm_meta.get("ok", True) or parse_meta.get("parse_error"):
        meta["fail_safe_hold"] = True
        return "hold", rationale or "LLM 退出决策失败，当日 hold", meta
    return action, rationale, meta


async def apply_aggressive_exits(
    portfolio: SimPortfolio,
    *,
    prices: dict[str, float],
    trade_date: date,
    calendar: list[date],
    hard_stop_pct: float,
    pool_symbols: list[str],
    llm_model: str | None = None,
    llm_fn: LlmExitFn | None = None,
    run_id: str | None = None,
    persist: bool = False,
) -> tuple[SimPortfolio, list[dict[str, Any]], float, list[dict[str, Any]], list[str]]:
    """Hard-stop first, then LLM hold/sell for remaining positions."""
    from server.trading.engine import sell_cash_proceeds

    trades: list[dict[str, Any]] = []
    exit_decisions: list[dict[str, Any]] = []
    warnings: list[str] = []
    sell_amount = 0.0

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
        pnl_pct = _position_pnl_pct(entry_price, price)
        reason: str | None = None
        rationale = ""

        if pnl_pct <= -float(hard_stop_pct):
            reason = "hard_stop"
            rationale = f"硬止损 {pnl_pct:.2f}% <= -{hard_stop_pct}%"
            exit_decisions.append(
                {
                    "symbol": sym,
                    "action": "sell",
                    "reason_code": reason,
                    "rationale": rationale,
                    "pnl_pct": round(pnl_pct, 4),
                }
            )
        else:
            action, rationale, llm_meta = await decide_position_exit(
                sym=sym,
                pos=pos,
                price=price,
                trade_date=trade_date,
                calendar=calendar,
                pool_symbols=pool_symbols,
                llm_model=llm_model,
                llm_fn=llm_fn,
            )
            exit_decisions.append(
                {
                    "symbol": sym,
                    "action": action,
                    "reason_code": "llm_sell" if action == "sell" else "llm_hold",
                    "rationale": rationale[:500],
                    "pnl_pct": round(pnl_pct, 4),
                    "llm_meta": {k: v for k, v in llm_meta.items() if k not in {"output_raw"}},
                }
            )
            if llm_meta.get("fail_safe_hold"):
                warnings.append(f"{sym}: LLM exit failed, hold")
            if action != "sell":
                continue
            reason = "llm_sell"

        proceeds = sell_cash_proceeds(price, qty)
        sell_fee = round(float(proceeds["commission"]) + float(proceeds["tax"]), 4)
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
                "ret_pct": round(_sell_ret_pct(entry_price, qty, price, sell_fee), 4),
                "hold_days": hold_days,
                "rationale": rationale[:500],
            }
        )
        if persist and run_id and reason == "llm_sell":
            await persist_replay_decision(
                run_id,
                trade_date,
                {
                    "input_summary": _build_exit_input_summary(
                        sym, pos, price, trade_date, calendar, pool_symbols
                    ),
                    "output_raw": json.dumps({"action": "sell", "rationale": rationale}, ensure_ascii=False),
                    "rationale": rationale,
                    "kind": "exit",
                    "symbol": sym,
                    "reason_code": reason,
                },
            )

    return portfolio, trades, sell_amount, exit_decisions, warnings
