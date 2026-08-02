"""Snapshot / restore builtin paper-trading DB state for integration tests."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select

from server.storage.db import get_session_factory
from server.storage.models import (
    AutoTradeLog,
    PaperResetArchive,
    StateCorrection,
    TradeAccount,
    TradeAccountDaily,
    TradePosition,
    TradePriceCorrection,
    TradeRecord,
    WorkingPosition,
)
from server.trading.paper_reset import BUILTIN_PAPER_ACCOUNTS


def _acc_dict(row: TradeAccount) -> dict[str, Any]:
    return {
        "id": row.id,
        "type": row.type,
        "cash": float(row.cash),
        "initial_cash": float(row.initial_cash),
        "meta": dict(row.meta or {}),
    }


def _pos_dict(row: TradePosition) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "symbol": row.symbol,
        "quantity": float(row.quantity),
        "cost": float(row.cost),
        "notes": row.notes,
        "meta": dict(row.meta or {}),
    }


def _trade_dict(row: TradeRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "symbol": row.symbol,
        "side": row.side,
        "price": float(row.price),
        "quantity": float(row.quantity),
        "amount": float(row.amount),
        "commission": float(row.commission),
        "tax": float(row.tax),
        "trade_time": row.trade_time,
        "trade_date": row.trade_date,
        "card_id": row.card_id,
        "note": row.note,
        "meta": dict(row.meta or {}),
    }


def _daily_dict(row: TradeAccountDaily) -> dict[str, Any]:
    return {
        "account_id": row.account_id,
        "trade_date": row.trade_date,
        "cash": float(row.cash),
        "market_value": float(row.market_value),
        "total_assets": float(row.total_assets),
        "daily_pnl": float(row.daily_pnl),
        "cumulative_return": float(row.cumulative_return),
        "hs300_close": row.hs300_close,
        "hs300_return": row.hs300_return,
        "meta": dict(row.meta or {}),
    }


def _state_corr_dict(row: StateCorrection) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "type": row.type,
        "symbol": row.symbol,
        "old_value": float(row.old_value),
        "new_value": float(row.new_value),
        "diff": float(row.diff),
        "reason": row.reason,
        "operator": row.operator,
        "meta": dict(row.meta or {}),
        "created_at": row.created_at,
    }


def _price_corr_dict(row: TradePriceCorrection) -> dict[str, Any]:
    return {
        "id": row.id,
        "trade_id": row.trade_id,
        "account_id": row.account_id,
        "symbol": row.symbol,
        "side": row.side,
        "quantity": float(row.quantity),
        "old_price": float(row.old_price),
        "new_price": float(row.new_price),
        "cash_diff": float(row.cash_diff),
        "reason": row.reason,
        "operator": row.operator,
        "idempotency_key": row.idempotency_key,
        "meta": dict(row.meta or {}),
        "created_at": row.created_at,
    }


def _auto_log_dict(row: AutoTradeLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "trade_date": row.trade_date,
        "decision": dict(row.decision or {}),
        "executed": list(row.executed or []),
        "blocked": list(row.blocked or []),
        "holds": list(row.holds or []),
        "progress": dict(row.progress or {}),
        "meta": dict(row.meta or {}),
        "created_at": row.created_at,
    }


def _working_dict(row: WorkingPosition) -> dict[str, Any]:
    return {
        "id": row.id,
        "symbol": row.symbol,
        "quantity": float(row.quantity),
        "cost": float(row.cost),
        "notes": row.notes,
        "meta": dict(row.meta or {}),
    }


async def snapshot_builtin_paper_state() -> dict[str, Any]:
    """Capture builtin paper accounts + archives + working positions."""
    factory = get_session_factory()
    async with factory() as db:
        accounts: dict[str, dict[str, Any] | None] = {}
        positions: list[dict[str, Any]] = []
        trades: list[dict[str, Any]] = []
        dailies: list[dict[str, Any]] = []
        state_corrections: list[dict[str, Any]] = []
        price_corrections: list[dict[str, Any]] = []
        auto_logs: list[dict[str, Any]] = []
        archive_ids: set[str] = set()

        for aid in BUILTIN_PAPER_ACCOUNTS:
            acc = await db.get(TradeAccount, aid)
            accounts[aid] = _acc_dict(acc) if acc else None

            positions.extend(
                _pos_dict(p)
                for p in (
                    await db.execute(select(TradePosition).where(TradePosition.account_id == aid))
                ).scalars().all()
            )
            trades.extend(
                _trade_dict(t)
                for t in (
                    await db.execute(select(TradeRecord).where(TradeRecord.account_id == aid))
                ).scalars().all()
            )
            dailies.extend(
                _daily_dict(d)
                for d in (
                    await db.execute(select(TradeAccountDaily).where(TradeAccountDaily.account_id == aid))
                ).scalars().all()
            )
            state_corrections.extend(
                _state_corr_dict(s)
                for s in (
                    await db.execute(select(StateCorrection).where(StateCorrection.account_id == aid))
                ).scalars().all()
            )
            price_corrections.extend(
                _price_corr_dict(c)
                for c in (
                    await db.execute(select(TradePriceCorrection).where(TradePriceCorrection.account_id == aid))
                ).scalars().all()
            )
            auto_logs.extend(
                _auto_log_dict(l)
                for l in (
                    await db.execute(select(AutoTradeLog).where(AutoTradeLog.account_id == aid))
                ).scalars().all()
            )
            for ar in (
                await db.execute(select(PaperResetArchive).where(PaperResetArchive.account_id == aid))
            ).scalars().all():
                archive_ids.add(ar.id)

        working = [_working_dict(w) for w in (await db.execute(select(WorkingPosition))).scalars().all()]

    return {
        "accounts": accounts,
        "positions": positions,
        "trades": trades,
        "dailies": dailies,
        "state_corrections": state_corrections,
        "price_corrections": price_corrections,
        "auto_logs": auto_logs,
        "working_positions": working,
        "archive_ids": archive_ids,
    }


async def restore_builtin_paper_state(snapshot: dict[str, Any]) -> None:
    """Restore pre-test paper state; remove pytest archives and re-seed rows."""
    factory = get_session_factory()
    archive_ids: set[str] = set(snapshot.get("archive_ids") or [])
    async with factory() as db:
        for aid in BUILTIN_PAPER_ACCOUNTS:
            ar_q = select(PaperResetArchive).where(PaperResetArchive.account_id == aid)
            if archive_ids:
                ar_q = ar_q.where(PaperResetArchive.id.not_in(archive_ids))
            for ar in (await db.execute(ar_q)).scalars().all():
                await db.delete(ar)

            await db.execute(delete(TradePriceCorrection).where(TradePriceCorrection.account_id == aid))
            await db.execute(delete(TradeRecord).where(TradeRecord.account_id == aid))
            await db.execute(delete(StateCorrection).where(StateCorrection.account_id == aid))
            await db.execute(delete(TradeAccountDaily).where(TradeAccountDaily.account_id == aid))
            await db.execute(delete(AutoTradeLog).where(AutoTradeLog.account_id == aid))
            await db.execute(delete(TradePosition).where(TradePosition.account_id == aid))

        await db.execute(delete(WorkingPosition))

        for aid, acc_data in (snapshot.get("accounts") or {}).items():
            if not acc_data:
                continue
            acc = await db.get(TradeAccount, aid)
            if acc is None:
                db.add(
                    TradeAccount(
                        id=acc_data["id"],
                        type=acc_data["type"],
                        cash=acc_data["cash"],
                        initial_cash=acc_data["initial_cash"],
                        meta=acc_data["meta"],
                    )
                )
            else:
                acc.cash = acc_data["cash"]
                acc.initial_cash = acc_data["initial_cash"]
                acc.meta = acc_data["meta"]

        for p in snapshot.get("positions") or []:
            db.add(TradePosition(**p))
        for t in snapshot.get("trades") or []:
            db.add(TradeRecord(**t))
        for d in snapshot.get("dailies") or []:
            db.add(TradeAccountDaily(**d))
        for s in snapshot.get("state_corrections") or []:
            db.add(StateCorrection(**s))
        for c in snapshot.get("price_corrections") or []:
            db.add(TradePriceCorrection(**c))
        for l in snapshot.get("auto_logs") or []:
            db.add(AutoTradeLog(**l))
        for w in snapshot.get("working_positions") or []:
            db.add(WorkingPosition(**w))

        await db.commit()
