"""Paper state corrections: position cost / cash (trade records immutable)."""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm.attributes import flag_modified

from server.market.symbol_sources import normalize_symbol
from server.storage.db import get_session_factory
from server.storage.models import (
    StateCorrection,
    StockSnapshot,
    TradeAccount,
    TradeAccountDaily,
    TradePosition,
    TradeRecord,
)
from server.trading.engine import (
    OrderError,
    USER_ACCOUNT_ID,
    _resolve_account,
    account_summary,
    buy_cash_needed,
    cn_trade_date,
    sell_cash_proceeds,
    settle_daily,
)
from server.trading.fees import position_metrics

logger = logging.getLogger(__name__)

RECONCILE_TOLERANCE = 0.01


def position_cost_cash_diff(old_cost: float, new_cost: float, quantity: float) -> float:
    """Buy-side cost correction: lower cost → refund cash."""
    return round((float(old_cost) - float(new_cost)) * float(quantity), 4)


def _assert_stale(expected: float, current: float) -> None:
    if abs(float(expected) - float(current)) > 1e-6:
        raise OrderError("stale_state", "状态已变化，请刷新")


async def _position_pnl_snapshot(db, pos: TradePosition) -> dict[str, Any]:
    last = None
    snap = await db.get(StockSnapshot, pos.symbol)
    if snap is not None and snap.latest is not None:
        last = float(snap.latest)
    qty = float(pos.quantity or 0)
    cost = float(pos.cost or 0)
    metrics = position_metrics(buy_price=cost, quantity=qty, last=last)
    return {
        "symbol": pos.symbol,
        "quantity": qty,
        "cost_price": round(cost, 4),
        "cost_amount": round(cost * qty, 4),
        "last": last,
        "gross_pnl": metrics.get("gross_pnl"),
        "net_pnl": metrics.get("net_pnl"),
    }


async def _mark_equity_stale_from(db, account_id: str, from_date: date) -> int:
    rows = (
        await db.execute(
            select(TradeAccountDaily).where(
                TradeAccountDaily.account_id == account_id,
                TradeAccountDaily.trade_date >= from_date,
            )
        )
    ).scalars().all()
    n = 0
    for row in rows:
        meta = dict(row.meta or {})
        if meta.get("nav_stale"):
            continue
        meta["nav_stale"] = True
        meta["stale_reason"] = "state_correction"
        row.meta = meta
        flag_modified(row, "meta")
        n += 1
    return n


async def correct_position_cost(
    account_id: str,
    symbol: str,
    *,
    new_cost_price: float,
    reason: str,
    expected_cost_price: float,
    operator: str = "local",
) -> dict[str, Any]:
    reason = (reason or "").strip()
    if not reason:
        raise OrderError("missing_reason", "修正必须填写理由")
    code = normalize_symbol(symbol)
    np = float(new_cost_price)
    if np <= 0:
        raise OrderError("invalid_price", "新成本价必须大于 0")

    factory = get_session_factory()
    async with factory() as db:
        await _resolve_account(db, account_id)
        account = await db.get(TradeAccount, account_id)
        if account is None:
            raise OrderError("account_missing", f"账户不存在: {account_id}")

        pos = (
            await db.execute(
                select(TradePosition).where(
                    TradePosition.account_id == account_id,
                    TradePosition.symbol == code,
                )
            )
        ).scalar_one_or_none()
        if pos is None or float(pos.quantity or 0) <= 0:
            raise OrderError("no_position", f"无持仓: {code}")

        old_cost = float(pos.cost or 0)
        _assert_stale(expected_cost_price, old_cost)
        if abs(old_cost - np) < 1e-9:
            raise OrderError("no_change", "新成本价与当前相同，无需修正")

        qty = float(pos.quantity)
        diff = position_cost_cash_diff(old_cost, np, qty)
        cash_before = round(float(account.cash), 4)
        pos_before = await _position_pnl_snapshot(db, pos)

        pos.cost = round(np, 4)
        account.cash = round(cash_before + diff, 4)
        if float(account.cash) < -1e-6:
            raise OrderError(
                "insufficient_cash",
                f"修正后现金为负（{float(account.cash):.2f}），无法完成：成本上调过多",
            )

        pos_after = await _position_pnl_snapshot(db, pos)
        cash_after = round(float(account.cash), 4)

        correction_id = uuid4().hex
        response = {
            "ok": True,
            "correction_id": correction_id,
            "type": "position_cost",
            "account_id": account_id,
            "symbol": code,
            "before": {
                "cost_price": round(old_cost, 4),
                "cost_amount": round(old_cost * qty, 4),
                "cash": cash_before,
                "position": pos_before,
            },
            "after": {
                "cost_price": round(np, 4),
                "cost_amount": round(np * qty, 4),
                "cash": cash_after,
                "position": pos_after,
            },
            "cash_diff": diff,
        }

        stale_n = await _mark_equity_stale_from(db, account_id, cn_trade_date())
        response["equity_snapshots_marked_stale"] = stale_n

        db.add(
            StateCorrection(
                id=correction_id,
                account_id=account_id,
                type="position_cost",
                symbol=code,
                old_value=round(old_cost, 4),
                new_value=round(np, 4),
                diff=diff,
                reason=reason[:2000],
                operator=operator or "local",
                meta={"response": response, "quantity": qty},
                created_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()

    await settle_daily(account_id=account_id, as_of=cn_trade_date())
    summary = await account_summary(account_id)
    response["account"] = {
        "cash": summary["cash"],
        "total_assets": summary["total_assets"],
        "cumulative_pnl": summary["cumulative_pnl"],
        "cumulative_return": summary["cumulative_return"],
    }
    response["settle"] = {"as_of": cn_trade_date().isoformat(), "refreshed": True}
    logger.info("position cost corrected %s %s %s→%s diff=%s", account_id, code, old_cost, np, diff)
    return response


async def correct_cash(
    account_id: str,
    *,
    new_cash: float,
    reason: str,
    expected_cash: float,
    operator: str = "local",
) -> dict[str, Any]:
    reason = (reason or "").strip()
    if not reason:
        raise OrderError("missing_reason", "修正必须填写理由")
    nc = float(new_cash)
    if nc < 0:
        raise OrderError("invalid_cash", "现金不能为负")

    factory = get_session_factory()
    async with factory() as db:
        await _resolve_account(db, account_id)
        account = await db.get(TradeAccount, account_id)
        if account is None:
            raise OrderError("account_missing", f"账户不存在: {account_id}")

        old_cash = round(float(account.cash), 4)
        _assert_stale(expected_cash, old_cash)
        if abs(old_cash - nc) < 1e-9:
            raise OrderError("no_change", "新现金与当前相同，无需修正")

        diff = round(nc - old_cash, 4)
        summary_before = await account_summary(account_id)
        account.cash = round(nc, 4)

        correction_id = uuid4().hex
        response = {
            "ok": True,
            "correction_id": correction_id,
            "type": "cash",
            "account_id": account_id,
            "before": {
                "cash": old_cash,
                "total_assets": summary_before["total_assets"],
                "cumulative_pnl": summary_before["cumulative_pnl"],
                "cumulative_return": summary_before["cumulative_return"],
            },
            "after": {},
            "cash_diff": diff,
        }

        stale_n = await _mark_equity_stale_from(db, account_id, cn_trade_date())
        response["equity_snapshots_marked_stale"] = stale_n

        db.add(
            StateCorrection(
                id=correction_id,
                account_id=account_id,
                type="cash",
                symbol=None,
                old_value=old_cash,
                new_value=round(nc, 4),
                diff=diff,
                reason=reason[:2000],
                operator=operator or "local",
                meta={"response": response},
                created_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()

    await settle_daily(account_id=account_id, as_of=cn_trade_date())
    summary_after = await account_summary(account_id)
    response["after"] = {
        "cash": summary_after["cash"],
        "total_assets": summary_after["total_assets"],
        "cumulative_pnl": summary_after["cumulative_pnl"],
        "cumulative_return": summary_after["cumulative_return"],
    }
    response["settle"] = {"as_of": cn_trade_date().isoformat(), "refreshed": True}
    logger.info("cash corrected %s %s→%s diff=%s", account_id, old_cash, nc, diff)
    return response


async def trade_cash_flow_total(db, account_id: str) -> float:
    rows = (
        await db.execute(
            select(TradeRecord).where(TradeRecord.account_id == account_id).order_by(TradeRecord.trade_time)
        )
    ).scalars().all()
    total = 0.0
    for r in rows:
        side = (r.side or "").lower()
        qty = float(r.quantity or 0)
        price = float(r.price or 0)
        if side == "buy":
            total -= float(buy_cash_needed(price, qty)["total_debit"])
        elif side == "sell":
            total += float(sell_cash_proceeds(price, qty)["total_credit"])
    return round(total, 4)


async def reconcile_account_cash(account_id: str | None = None) -> dict[str, Any]:
    """Verify: cash ≈ initial + Σ(trade flows) + Σ(correction diffs)."""
    aid = account_id or USER_ACCOUNT_ID
    factory = get_session_factory()
    async with factory() as db:
        account = await db.get(TradeAccount, aid)
        if account is None:
            raise OrderError("account_missing", f"账户不存在: {aid}")
        initial = round(float(account.initial_cash), 4)
        trade_flow = await trade_cash_flow_total(db, aid)
        corr_sum = float(
            (
                await db.execute(
                    select(func.coalesce(func.sum(StateCorrection.diff), 0.0)).where(
                        StateCorrection.account_id == aid
                    )
                )
            ).scalar_one()
            or 0.0
        )
        expected = round(initial + trade_flow + corr_sum, 4)
        actual = round(float(account.cash), 4)
        delta = round(actual - expected, 4)
        ok = abs(delta) <= RECONCILE_TOLERANCE
        level = "ok" if ok else "warning"
        return {
            "account_id": aid,
            "ok": ok,
            "level": level,
            "initial_cash": initial,
            "trade_cash_flow": trade_flow,
            "correction_diff_sum": round(corr_sum, 4),
            "expected_cash": expected,
            "actual_cash": actual,
            "delta": delta,
            "tolerance": RECONCILE_TOLERANCE,
            "message": None if ok else f"现金对账偏差 {delta:.4f} 超过阈值 {RECONCILE_TOLERANCE}",
        }


async def list_state_corrections(
    *,
    account_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    factory = get_session_factory()
    lim = max(1, min(int(limit), 300))
    off = max(0, int(offset))
    async with factory() as db:
        q = select(StateCorrection).order_by(StateCorrection.created_at.desc())
        if account_id:
            q = q.where(StateCorrection.account_id == account_id)
        rows = (await db.execute(q.offset(off).limit(lim))).scalars().all()
    items = [
        {
            "id": r.id,
            "account_id": r.account_id,
            "type": r.type,
            "symbol": r.symbol,
            "old_value": r.old_value,
            "new_value": r.new_value,
            "diff": r.diff,
            "reason": r.reason,
            "operator": r.operator,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
    return {"items": items, "count": len(items), "offset": off, "limit": lim}
