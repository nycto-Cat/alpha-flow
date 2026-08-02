"""Archive-and-reset paper trading accounts (generation snapshots)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from server.storage.db import get_session_factory
from server.storage.models import (
    AutoTradeLog,
    PaperResetArchive,
    StateCorrection,
    StockSnapshot,
    TradeAccount,
    TradeAccountDaily,
    TradePosition,
    TradePriceCorrection,
    TradeRecord,
    WorkingPosition,
)
from server.trading.engine import (
    DEFAULT_ACCOUNT_ID,
    MECHANICAL_ACCOUNT_ID,
    USER_ACCOUNT_ID,
    _resolve_account,
)

BUILTIN_PAPER_ACCOUNTS = (USER_ACCOUNT_ID, DEFAULT_ACCOUNT_ID, MECHANICAL_ACCOUNT_ID)

SINGLE_RESET_WARNING = (
    "单独重置会使 Agent vs 机械基准对比失去同代基准；推荐使用「三账户同时重置」。"
)


class PaperResetError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, "message": self.message}


def _validate_builtin(account_id: str) -> None:
    if account_id not in BUILTIN_PAPER_ACCOUNTS:
        raise PaperResetError("invalid_account", f"仅支持内建模拟盘账户：{', '.join(BUILTIN_PAPER_ACCOUNTS)}")


def _iso(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return v


def _position_row(p: TradePosition) -> dict[str, Any]:
    return {
        "symbol": p.symbol,
        "quantity": p.quantity,
        "cost": p.cost,
        "notes": p.notes,
    }


def _trade_row(t: TradeRecord) -> dict[str, Any]:
    return {
        "id": t.id,
        "symbol": t.symbol,
        "side": t.side,
        "price": t.price,
        "quantity": t.quantity,
        "amount": t.amount,
        "commission": t.commission,
        "tax": t.tax,
        "trade_time": _iso(t.trade_time),
        "trade_date": _iso(t.trade_date),
        "card_id": t.card_id,
        "note": t.note,
        "meta": t.meta or {},
    }


def _equity_row(d: TradeAccountDaily) -> dict[str, Any]:
    return {
        "trade_date": _iso(d.trade_date),
        "cash": d.cash,
        "market_value": d.market_value,
        "total_assets": d.total_assets,
        "daily_pnl": d.daily_pnl,
        "cumulative_return": d.cumulative_return,
        "hs300_close": d.hs300_close,
        "hs300_return": d.hs300_return,
        "meta": d.meta or {},
    }


def _state_correction_row(s: StateCorrection) -> dict[str, Any]:
    return {
        "id": s.id,
        "type": s.type,
        "symbol": s.symbol,
        "old_value": s.old_value,
        "new_value": s.new_value,
        "diff": s.diff,
        "reason": s.reason,
        "operator": s.operator,
        "meta": s.meta or {},
        "created_at": _iso(s.created_at),
    }


def _price_correction_row(c: TradePriceCorrection) -> dict[str, Any]:
    return {
        "id": c.id,
        "trade_id": c.trade_id,
        "symbol": c.symbol,
        "side": c.side,
        "quantity": c.quantity,
        "old_price": c.old_price,
        "new_price": c.new_price,
        "cash_diff": c.cash_diff,
        "reason": c.reason,
        "operator": c.operator,
        "meta": c.meta or {},
        "created_at": _iso(c.created_at),
    }


def _auto_log_row(l: AutoTradeLog) -> dict[str, Any]:
    return {
        "id": l.id,
        "trade_date": _iso(l.trade_date),
        "decision": l.decision or {},
        "executed": l.executed or [],
        "blocked": l.blocked or [],
        "holds": l.holds or [],
        "progress": l.progress or {},
        "meta": l.meta or {},
        "created_at": _iso(l.created_at),
    }


def _working_position_row(w: WorkingPosition) -> dict[str, Any]:
    return {
        "id": w.id,
        "symbol": w.symbol,
        "quantity": w.quantity,
        "cost": w.cost,
        "notes": w.notes,
        "meta": w.meta or {},
        "updated_at": _iso(w.updated_at),
    }


async def _mark_to_market_total(db: AsyncSession, account: TradeAccount, account_id: str) -> float:
    positions = (
        await db.execute(select(TradePosition).where(TradePosition.account_id == account_id))
    ).scalars().all()
    mv = 0.0
    for p in positions:
        last = None
        snap = await db.get(StockSnapshot, p.symbol)
        if snap is not None and snap.latest is not None:
            last = float(snap.latest)
        if last is None:
            last = float(p.cost or 0)
        mv += last * float(p.quantity or 0)
    return float(account.cash) + mv


async def _build_snapshot(db: AsyncSession, account_id: str) -> dict[str, Any]:
    positions = (
        await db.execute(
            select(TradePosition)
            .where(TradePosition.account_id == account_id)
            .order_by(TradePosition.symbol)
        )
    ).scalars().all()
    trades = (
        await db.execute(
            select(TradeRecord)
            .where(TradeRecord.account_id == account_id)
            .order_by(TradeRecord.trade_time.asc())
        )
    ).scalars().all()
    equity_curve = (
        await db.execute(
            select(TradeAccountDaily)
            .where(TradeAccountDaily.account_id == account_id)
            .order_by(TradeAccountDaily.trade_date.asc())
        )
    ).scalars().all()
    state_corrections = (
        await db.execute(
            select(StateCorrection)
            .where(StateCorrection.account_id == account_id)
            .order_by(StateCorrection.created_at.asc())
        )
    ).scalars().all()
    price_corrections = (
        await db.execute(
            select(TradePriceCorrection)
            .where(TradePriceCorrection.account_id == account_id)
            .order_by(TradePriceCorrection.created_at.asc())
        )
    ).scalars().all()
    auto_trade_logs = (
        await db.execute(
            select(AutoTradeLog)
            .where(AutoTradeLog.account_id == account_id)
            .order_by(AutoTradeLog.trade_date.asc(), AutoTradeLog.created_at.asc())
        )
    ).scalars().all()

    snapshot: dict[str, Any] = {
        "positions": [_position_row(p) for p in positions],
        "trades": [_trade_row(t) for t in trades],
        "equity_curve": [_equity_row(d) for d in equity_curve],
        "state_corrections": [_state_correction_row(s) for s in state_corrections],
        "price_corrections": [_price_correction_row(c) for c in price_corrections],
        "auto_trade_logs": [_auto_log_row(l) for l in auto_trade_logs],
    }
    if account_id == DEFAULT_ACCOUNT_ID:
        working = (
            await db.execute(select(WorkingPosition).order_by(WorkingPosition.symbol))
        ).scalars().all()
        snapshot["working_positions"] = [_working_position_row(w) for w in working]
    return snapshot


async def _reset_paper_account_in_tx(
    db: AsyncSession,
    account_id: str,
    *,
    initial_cash: float | None,
    reason: str,
    operator: str = "local",
) -> dict[str, Any]:
    _validate_builtin(account_id)
    reason_s = (reason or "").strip()
    if not reason_s:
        raise PaperResetError("reason_required", "重置原因必填")

    account = await _resolve_account(db, account_id)
    meta = dict(account.meta or {})
    generation = int(meta.get("generation") or 1)
    snapshot = await _build_snapshot(db, account_id)
    trades_count = len(snapshot.get("trades") or [])
    final_cash = float(account.cash)
    final_total_assets = await _mark_to_market_total(db, account, account_id)
    new_initial = float(initial_cash) if initial_cash is not None else float(account.initial_cash)

    archive_id = uuid4().hex
    db.add(
        PaperResetArchive(
            id=archive_id,
            account_id=account_id,
            generation=generation,
            reason=reason_s,
            operator=operator,
            initial_cash=float(account.initial_cash),
            final_cash=final_cash,
            final_total_assets=round(final_total_assets, 4),
            trades_count=trades_count,
            snapshot=snapshot,
        )
    )

    await db.execute(delete(TradePriceCorrection).where(TradePriceCorrection.account_id == account_id))
    await db.execute(delete(TradeRecord).where(TradeRecord.account_id == account_id))
    await db.execute(delete(StateCorrection).where(StateCorrection.account_id == account_id))
    await db.execute(delete(TradeAccountDaily).where(TradeAccountDaily.account_id == account_id))
    await db.execute(delete(AutoTradeLog).where(AutoTradeLog.account_id == account_id))
    await db.execute(delete(TradePosition).where(TradePosition.account_id == account_id))
    if account_id == DEFAULT_ACCOUNT_ID:
        await db.execute(delete(WorkingPosition))

    now_iso = datetime.now(timezone.utc).isoformat()
    meta.update(
        {
            "generation": generation + 1,
            "last_reset_at": now_iso,
            "last_reset_reason": reason_s,
        }
    )
    account.cash = new_initial
    account.initial_cash = new_initial
    account.meta = meta

    return {
        "ok": True,
        "account_id": account_id,
        "generation": generation + 1,
        "archived_id": archive_id,
        "archived_generation": generation,
        "trades_archived": trades_count,
    }


async def reset_paper_account(
    account_id: str,
    *,
    initial_cash: float | None = None,
    reason: str,
    operator: str = "local",
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        result = await _reset_paper_account_in_tx(
            db,
            account_id,
            initial_cash=initial_cash,
            reason=reason,
            operator=operator,
        )
        await db.commit()
    out = dict(result)
    out["warning"] = SINGLE_RESET_WARNING
    return out


async def reset_all_paper(
    *,
    initial_cash: float | None = None,
    reason: str,
    operator: str = "local",
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        results: list[dict[str, Any]] = []
        for account_id in BUILTIN_PAPER_ACCOUNTS:
            results.append(
                await _reset_paper_account_in_tx(
                    db,
                    account_id,
                    initial_cash=initial_cash,
                    reason=reason,
                    operator=operator,
                )
            )
        await db.commit()
    return {"ok": True, "accounts": results, "count": len(results)}


async def list_paper_archives(account_id: str) -> list[dict[str, Any]]:
    _validate_builtin(account_id)
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(PaperResetArchive)
                .where(PaperResetArchive.account_id == account_id)
                .order_by(PaperResetArchive.generation.desc(), PaperResetArchive.created_at.desc())
            )
        ).scalars().all()
    return [
        {
            "id": r.id,
            "account_id": r.account_id,
            "generation": r.generation,
            "reason": r.reason,
            "operator": r.operator,
            "initial_cash": r.initial_cash,
            "final_cash": r.final_cash,
            "final_total_assets": r.final_total_assets,
            "trades_count": r.trades_count,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


async def get_paper_archive(account_id: str, archive_id: str) -> dict[str, Any]:
    _validate_builtin(account_id)
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(
                select(PaperResetArchive).where(
                    PaperResetArchive.id == archive_id,
                    PaperResetArchive.account_id == account_id,
                )
            )
        ).scalar_one_or_none()
    if row is None:
        raise PaperResetError("archive_not_found", "归档记录不存在")
    snap = row.snapshot or {}
    return {
        "id": row.id,
        "account_id": row.account_id,
        "generation": row.generation,
        "reason": row.reason,
        "operator": row.operator,
        "initial_cash": row.initial_cash,
        "final_cash": row.final_cash,
        "final_total_assets": row.final_total_assets,
        "trades_count": row.trades_count,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "snapshot": snap,
        "snapshot_counts": {
            "positions": len(snap.get("positions") or []),
            "trades": len(snap.get("trades") or []),
            "equity_curve": len(snap.get("equity_curve") or []),
            "state_corrections": len(snap.get("state_corrections") or []),
            "price_corrections": len(snap.get("price_corrections") or []),
            "auto_trade_logs": len(snap.get("auto_trade_logs") or []),
            "working_positions": len(snap.get("working_positions") or []),
        },
    }
