"""Mechanical baseline: Top-K equal-weight rebalance, no LLM."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from server.market.symbol_sources import normalize_symbol
from server.trading import engine as te
from server.trading.engine import LOT_SIZE, MECHANICAL_ACCOUNT_ID, cn_trade_date

logger = logging.getLogger(__name__)


def _lot_floor(shares: float) -> int:
    return max(0, int(shares // LOT_SIZE) * LOT_SIZE)


async def run_mechanical_rebalance(
    *,
    candidate_pool: dict[str, Any],
    top_k: int = 4,
    max_position_pct: float = 40.0,
    quotes: dict[str, dict[str, Any]] | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """
    Equal-weight Top-K from candidate_pool into paper_mechanical.
    Sells names outside target; buys/trims toward 1/K of equity (capped by max_position_pct).
    """
    day = as_of or cn_trade_date()
    await te.ensure_mechanical_account()
    k = max(1, int(top_k))
    items = list(candidate_pool.get("items") or [])[:k]
    targets = [normalize_symbol(str(x["symbol"])) for x in items if x.get("symbol")]
    target_set = set(targets)

    account = await te.account_summary(MECHANICAL_ACCOUNT_ID)
    positions = await te.list_positions_paper(MECHANICAL_ACCOUNT_ID)
    pos_map = {normalize_symbol(p["symbol"]): p for p in positions}
    equity = float(account.get("total_assets") or 0)
    if equity <= 0:
        return {"ok": False, "reason": "zero_equity", "executed": [], "blocked": []}

    weight = min(1.0 / k, float(max_position_pct) / 100.0)
    target_mv = equity * weight
    quotes = quotes or {}

    executed: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []

    # 1) Sell positions not in target (full sellable)
    for code, pos in list(pos_map.items()):
        if code in target_set:
            continue
        sellable = float(pos.get("sellable") if pos.get("sellable") is not None else pos.get("quantity") or 0)
        qty = _lot_floor(sellable)
        if qty <= 0:
            continue
        price = float((quotes.get(code) or {}).get("last") or pos.get("last") or 0)
        if price <= 0:
            blocked.append({"symbol": code, "side": "sell", "code": "no_price", "reason": "无价格"})
            continue
        try:
            r = await te.place_order(
                account_id=MECHANICAL_ACCOUNT_ID,
                symbol=code,
                side="sell",
                quantity=qty,
                price=price,
                note=f"mechanical:exit:{day.isoformat()}",
                require_card=False,
            )
            executed.append(
                {
                    "symbol": code,
                    "side": "sell",
                    "quantity": qty,
                    "price": price,
                    "order_id": (r.get("order") or {}).get("id"),
                    "source": "mechanical",
                }
            )
        except te.OrderError as exc:
            blocked.append({"symbol": code, "side": "sell", "code": exc.code, "reason": exc.message})

    # Refresh after sells
    account = await te.account_summary(MECHANICAL_ACCOUNT_ID)
    positions = await te.list_positions_paper(MECHANICAL_ACCOUNT_ID)
    pos_map = {normalize_symbol(p["symbol"]): p for p in positions}
    equity = float(account.get("total_assets") or 0)
    cash = float(account.get("cash") or 0)
    target_mv = equity * weight

    # 2) Buy / top-up targets toward equal weight
    for code in targets:
        price = float((quotes.get(code) or {}).get("last") or 0)
        if price <= 0:
            # try position last
            price = float((pos_map.get(code) or {}).get("last") or 0)
        if price <= 0:
            blocked.append({"symbol": code, "side": "buy", "code": "no_price", "reason": "无价格"})
            continue
        held_qty = float((pos_map.get(code) or {}).get("quantity") or 0)
        current_mv = held_qty * price
        need_mv = target_mv - current_mv
        if need_mv < price * LOT_SIZE:
            continue  # already near target or can't buy 1 lot
        # affordability
        budget = min(need_mv, cash * 0.98)
        qty = _lot_floor(budget / price)
        if qty <= 0:
            continue
        try:
            r = await te.place_order(
                account_id=MECHANICAL_ACCOUNT_ID,
                symbol=code,
                side="buy",
                quantity=qty,
                price=price,
                note=f"mechanical:topk:{day.isoformat()}",
                require_card=False,
            )
            debit = float((r.get("order") or {}).get("amount") or 0) + float(
                (r.get("order") or {}).get("commission") or 0
            )
            cash = max(0.0, cash - debit)
            executed.append(
                {
                    "symbol": code,
                    "side": "buy",
                    "quantity": qty,
                    "price": price,
                    "order_id": (r.get("order") or {}).get("id"),
                    "source": "mechanical",
                }
            )
            # update local map
            pos_map[code] = {
                **(pos_map.get(code) or {}),
                "quantity": held_qty + qty,
                "last": price,
            }
        except te.OrderError as exc:
            blocked.append({"symbol": code, "side": "buy", "code": exc.code, "reason": exc.message})

    # Trim overweight (sell excess) — optional soft trim
    for code in targets:
        pos = pos_map.get(code) or {}
        price = float((quotes.get(code) or {}).get("last") or pos.get("last") or 0)
        if price <= 0:
            continue
        held = float(pos.get("quantity") or 0)
        current_mv = held * price
        excess = current_mv - target_mv
        if excess < price * LOT_SIZE:
            continue
        sellable = float(pos.get("sellable") if pos.get("sellable") is not None else held)
        qty = _lot_floor(min(sellable, excess / price))
        if qty <= 0:
            continue
        try:
            r = await te.place_order(
                account_id=MECHANICAL_ACCOUNT_ID,
                symbol=code,
                side="sell",
                quantity=qty,
                price=price,
                note=f"mechanical:trim:{day.isoformat()}",
                require_card=False,
            )
            executed.append(
                {
                    "symbol": code,
                    "side": "sell",
                    "quantity": qty,
                    "price": price,
                    "order_id": (r.get("order") or {}).get("id"),
                    "source": "mechanical_trim",
                }
            )
        except te.OrderError as exc:
            blocked.append({"symbol": code, "side": "sell", "code": exc.code, "reason": exc.message})

    return {
        "ok": True,
        "account_id": MECHANICAL_ACCOUNT_ID,
        "trade_date": day.isoformat(),
        "targets": targets,
        "top_k": k,
        "executed": executed,
        "blocked": blocked,
    }
