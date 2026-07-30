"""Atomic paper trade price correction + audit log."""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from server.storage.db import get_session_factory
from server.storage.models import TradeAccount, TradeAccountDaily, TradePosition, TradePriceCorrection, TradeRecord
from server.trading.engine import OrderError, buy_cash_needed, cn_trade_date, sell_cash_proceeds, settle_daily
from server.trading.ledger_rebuild import rebuild_account_ledger

logger = logging.getLogger(__name__)


def _price_cash_diff(side: str, old_price: float, new_price: float, quantity: float) -> float:
    """Nominal price-only diff (buy: positive → refund)."""
    diff = (float(old_price) - float(new_price)) * float(quantity)
    if (side or "").lower() == "sell":
        diff = -diff
    return round(diff, 4)


def _apply_fees_to_record(rec: TradeRecord, new_price: float) -> None:
    side = (rec.side or "").lower()
    qty = float(rec.quantity)
    if side == "buy":
        fees = buy_cash_needed(new_price, qty)
        rec.price = round(float(new_price), 4)
        rec.amount = fees["amount"]
        rec.commission = fees["commission"]
        rec.tax = 0.0
    elif side == "sell":
        fees = sell_cash_proceeds(new_price, qty)
        rec.price = round(float(new_price), 4)
        rec.amount = fees["amount"]
        rec.commission = fees["commission"]
        rec.tax = fees["tax"]
    else:
        raise OrderError("invalid_side", f"未知方向: {rec.side}")


async def _position_snapshot(db, account_id: str, symbol: str) -> dict[str, Any] | None:
    row = (
        await db.execute(
            select(TradePosition).where(
                TradePosition.account_id == account_id,
                TradePosition.symbol == symbol,
            )
        )
    ).scalar_one_or_none()
    if row is None or float(row.quantity or 0) <= 0:
        return None
    return {
        "symbol": row.symbol,
        "quantity": float(row.quantity),
        "cost": round(float(row.cost or 0), 4),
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
        meta["stale_reason"] = "trade_price_correction"
        row.meta = meta
        flag_modified(row, "meta")
        n += 1
    return n


async def correct_trade_price(
    trade_id: str,
    *,
    new_price: float,
    reason: str,
    operator: str = "local",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Correct one fill price atomically: record + cash + positions + audit."""
    reason = (reason or "").strip()
    if not reason:
        raise OrderError("missing_reason", "修正必须填写理由")
    np = float(new_price)
    if np <= 0:
        raise OrderError("invalid_price", "新价格必须大于 0")

    factory = get_session_factory()
    async with factory() as db:
        if idempotency_key:
            prior = (
                await db.execute(
                    select(TradePriceCorrection).where(
                        TradePriceCorrection.idempotency_key == idempotency_key
                    )
                )
            ).scalar_one_or_none()
            if prior is not None:
                meta = dict(prior.meta or {})
                if meta.get("response"):
                    out = dict(meta["response"])
                    out["idempotent"] = True
                    return out

        rec = await db.get(TradeRecord, trade_id)
        if rec is None:
            raise OrderError("not_found", f"成交记录不存在: {trade_id}")

        old_price = float(rec.price)
        if abs(old_price - np) < 1e-9:
            raise OrderError("no_change", "新价格与旧价格相同，无需修正")

        account_id = rec.account_id
        symbol = rec.symbol
        side = (rec.side or "").lower()
        qty = float(rec.quantity)

        account = await db.get(TradeAccount, account_id)
        if account is None:
            raise OrderError("account_missing", f"账户不存在: {account_id}")

        cash_before = round(float(account.cash), 4)
        pos_before = await _position_snapshot(db, account_id, symbol)
        still_held = pos_before is not None
        closed_position = not still_held

        _apply_fees_to_record(rec, np)
        meta_rec = dict(rec.meta or {})
        meta_rec["price_corrected"] = True
        meta_rec["original_price"] = meta_rec.get("original_price", old_price)
        rec.meta = meta_rec
        flag_modified(rec, "meta")

        rebuilt = await rebuild_account_ledger(db, account_id)
        cash_after = round(float(rebuilt["cash"]), 4)
        if cash_after < -1e-6:
            raise OrderError(
                "insufficient_cash",
                f"修正后现金为负（{cash_after:.2f}），无法完成：可能改价过高或历史成交已消耗资金",
            )

        pos_after = await _position_snapshot(db, account_id, symbol)
        nominal_diff = _price_cash_diff(side, old_price, np, qty)
        actual_cash_diff = round(cash_after - cash_before, 4)

        correction_id = uuid4().hex
        response = {
            "ok": True,
            "correction_id": correction_id,
            "trade_id": trade_id,
            "account_id": account_id,
            "symbol": symbol,
            "side": side,
            "quantity": qty,
            "before": {
                "price": round(old_price, 4),
                "amount": round(old_price * qty, 4),
                "cash": cash_before,
                "position": pos_before,
            },
            "after": {
                "price": round(np, 4),
                "amount": round(float(rec.amount), 4),
                "commission": round(float(rec.commission), 4),
                "tax": round(float(rec.tax), 4),
                "cash": cash_after,
                "position": pos_after,
            },
            "cash_diff_nominal": nominal_diff,
            "cash_diff_actual": actual_cash_diff,
            "closed_position": closed_position,
            "warnings": [],
        }
        if closed_position:
            response["warnings"].append(
                "该标的当前无持仓（已平仓或已卖光）；修正将改写历史盈亏与净值曲线统计"
            )

        stale_n = await _mark_equity_stale_from(db, account_id, rec.trade_date)
        response["equity_snapshots_marked_stale"] = stale_n

        db.add(
            TradePriceCorrection(
                id=correction_id,
                trade_id=trade_id,
                account_id=account_id,
                symbol=symbol,
                side=side,
                quantity=qty,
                old_price=round(old_price, 4),
                new_price=round(np, 4),
                cash_diff=actual_cash_diff,
                reason=reason[:2000],
                operator=operator or "local",
                idempotency_key=idempotency_key,
                meta={"response": response, "nominal_cash_diff": nominal_diff},
                created_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()

    await settle_daily(account_id=account_id, as_of=cn_trade_date())
    response["settle"] = {"as_of": cn_trade_date().isoformat(), "refreshed": True}
    logger.info(
        "trade price corrected %s %s %s→%s cash_diff=%s",
        trade_id,
        symbol,
        old_price,
        np,
        actual_cash_diff,
    )
    return response


async def list_price_corrections(*, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    factory = get_session_factory()
    lim = max(1, min(int(limit), 300))
    off = max(0, int(offset))
    async with factory() as db:
        rows = (
            await db.execute(
                select(TradePriceCorrection)
                .order_by(TradePriceCorrection.created_at.desc())
                .offset(off)
                .limit(lim)
            )
        ).scalars().all()
    items = [
        {
            "id": r.id,
            "trade_id": r.trade_id,
            "account_id": r.account_id,
            "symbol": r.symbol,
            "side": r.side,
            "quantity": r.quantity,
            "old_price": r.old_price,
            "new_price": r.new_price,
            "cash_diff": r.cash_diff,
            "reason": r.reason,
            "operator": r.operator,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
    return {"items": items, "count": len(items), "offset": off, "limit": lim}
