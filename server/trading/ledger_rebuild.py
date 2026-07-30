"""Replay trade_records → cash + weighted-average positions (paper ledger)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import uuid4

from server.storage.models import TradeAccount, TradePosition, TradeRecord


def replay_records(records: list[Any], initial_cash: float) -> tuple[float, dict[str, dict[str, float]]]:
    """Rebuild cash + positions from fills (same avg-cost rules as place_order)."""
    cash = float(initial_cash)
    positions: dict[str, dict[str, float]] = {}
    for rec in records:
        side = (rec.side or "").lower()
        sym = rec.symbol
        qty = float(rec.quantity or 0)
        price = float(rec.price or 0)
        amount = float(rec.amount or 0)
        commission = float(rec.commission or 0)
        tax = float(rec.tax or 0)
        if side == "buy":
            cash -= amount + commission + tax
            pos = positions.get(sym)
            if pos is None:
                positions[sym] = {"quantity": qty, "cost": price}
            else:
                old_q = float(pos["quantity"])
                old_c = float(pos["cost"])
                new_q = old_q + qty
                pos["cost"] = ((old_q * old_c) + (qty * price)) / new_q if new_q else price
                pos["quantity"] = new_q
        elif side == "sell":
            cash += amount - commission - tax
            pos = positions.get(sym)
            if pos is None:
                continue
            new_q = float(pos["quantity"]) - qty
            if new_q <= 1e-9:
                del positions[sym]
            else:
                pos["quantity"] = new_q
    return cash, positions


async def rebuild_account_ledger(db: AsyncSession, account_id: str) -> dict[str, Any]:
    """Delete positions and replay all trade_records for account."""
    account = await db.get(TradeAccount, account_id)
    if account is None:
        raise ValueError(f"account missing: {account_id}")
    initial = float(account.initial_cash)
    await db.execute(delete(TradePosition).where(TradePosition.account_id == account_id))
    records = (
        await db.execute(
            select(TradeRecord)
            .where(TradeRecord.account_id == account_id)
            .order_by(TradeRecord.trade_time.asc(), TradeRecord.id.asc())
        )
    ).scalars().all()
    cash, positions = replay_records(list(records), initial)
    for sym, pos in sorted(positions.items()):
        db.add(
            TradePosition(
                id=uuid4().hex,
                account_id=account_id,
                symbol=sym,
                quantity=float(pos["quantity"]),
                cost=float(pos["cost"]),
                notes=None,
                meta={"rebuilt_by": "ledger_rebuild"},
            )
        )
    account.cash = round(cash, 4)
    await db.flush()
    return {
        "cash": round(cash, 4),
        "initial_cash": initial,
        "positions": {
            k: {"quantity": v["quantity"], "cost": round(v["cost"], 4)} for k, v in positions.items()
        },
        "trade_count": len(records),
    }
