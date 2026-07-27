"""Migrate manual paper trades from paper_default → paper_user and rebuild ledgers.

Also imports legacy working_positions into paper_user as buy fills (commission/tax = 0).

Usage:
  uv run python scripts/migrate_paper_user.py          # dry-run + confirm
  uv run python scripts/migrate_paper_user.py --yes    # apply without prompt
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm.attributes import flag_modified

from server.storage.db import get_session_factory
from server.storage.models import (
    TradeAccount,
    TradeAccountDaily,
    TradePosition,
    TradeRecord,
    WorkingPosition,
)
from server.trading import engine as te

MIGRATION_DATE = date.today().isoformat()
LEGACY_NOTE_PREFIX = "legacy_working_position：旧持仓账本导入（未含费用）"


def _replay_records(records: list[Any], initial_cash: float) -> tuple[float, dict[str, dict[str, float]]]:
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


async def _load_manual_ids(db) -> list[str]:
    rows = (
        await db.execute(
            select(TradeRecord).where(
                TradeRecord.account_id == te.DEFAULT_ACCOUNT_ID,
                TradeRecord.card_id.is_(None),
                or_(TradeRecord.note.is_(None), ~TradeRecord.note.like("auto_trade:%")),
            )
        )
    ).scalars().all()
    return [r.id for r in rows]


def _as_aware(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _legacy_note(old_notes: str | None) -> str:
    notes = (old_notes or "").strip()
    if notes:
        return f"{LEGACY_NOTE_PREFIX}；{notes}"
    return LEGACY_NOTE_PREFIX


async def _paper_user_symbols(db, *, extra_symbols: set[str] | None = None) -> set[str]:
    rows = (
        await db.execute(
            select(TradeRecord.symbol).where(TradeRecord.account_id == te.USER_ACCOUNT_ID).distinct()
        )
    ).all()
    out = {str(r[0]) for r in rows if r[0]}
    if extra_symbols:
        out |= extra_symbols
    return out


async def _plan_working_import(
    db, *, occupied_symbols: set[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Plan legacy working_positions → paper_user buy fills. Returns (plans, skip_msgs)."""
    rows = (await db.execute(select(WorkingPosition))).scalars().all()
    plans: list[dict[str, Any]] = []
    skips: list[str] = []
    for row in rows:
        qty = float(row.quantity or 0)
        if qty <= 0:
            skips.append(f"跳过 qty<=0: id={row.id} symbol={row.symbol} qty={qty}")
            continue
        meta = dict(row.meta or {})
        if meta.get("migrated_to_paper") is True:
            skips.append(f"跳过已迁移: id={row.id} symbol={row.symbol}")
            continue
        sym = str(row.symbol or "").strip()
        if not sym:
            skips.append(f"跳过无 symbol: id={row.id}")
            continue
        if sym in occupied_symbols:
            msg = (
                f"警告：跳过旧账本导入（paper_user 已有同 symbol 成交，防双算）: "
                f"id={row.id} symbol={sym} qty={qty} cost={row.cost}"
            )
            skips.append(msg)
            print(msg)
            continue
        cost = float(row.cost or 0)
        amount = cost * qty
        trade_time = _as_aware(row.updated_at)
        trade_day = te.cn_trade_date(trade_time)
        plans.append(
            {
                "source": row,
                "symbol": sym,
                "quantity": qty,
                "cost": cost,
                "amount": amount,
                "trade_time": trade_time,
                "trade_date": trade_day,
                "note": _legacy_note(row.notes),
            }
        )
        occupied_symbols.add(sym)
    return plans, skips


async def _apply_working_import(db, plans: list[dict[str, Any]]) -> int:
    imported = 0
    for p in plans:
        row: WorkingPosition = p["source"]
        db.add(
            TradeRecord(
                id=uuid4().hex,
                account_id=te.USER_ACCOUNT_ID,
                symbol=p["symbol"],
                side="buy",
                price=p["cost"],
                quantity=p["quantity"],
                amount=p["amount"],
                commission=0.0,
                tax=0.0,
                trade_time=p["trade_time"],
                trade_date=p["trade_date"],
                card_id=None,
                note=p["note"],
                meta={
                    "imported_from": "working_positions",
                    "source_row_id": row.id,
                },
            )
        )
        meta = dict(row.meta or {})
        meta["migrated_to_paper"] = True
        meta["migration_date"] = MIGRATION_DATE
        row.meta = meta
        flag_modified(row, "meta")
        imported += 1
    if plans:
        await db.flush()
    return imported


async def _rebuild_account(db, account_id: str) -> dict[str, Any]:
    if account_id == te.DEFAULT_ACCOUNT_ID:
        account = await te.ensure_default_account(db)
    elif account_id == te.USER_ACCOUNT_ID:
        account = await te.ensure_user_account(db)
    else:
        account = await db.get(TradeAccount, account_id)
        if account is None:
            raise RuntimeError(f"account missing: {account_id}")
    initial = float(account.initial_cash)
    await db.execute(delete(TradePosition).where(TradePosition.account_id == account_id))
    records = (
        await db.execute(
            select(TradeRecord)
            .where(TradeRecord.account_id == account_id)
            .order_by(TradeRecord.trade_time.asc(), TradeRecord.id.asc())
        )
    ).scalars().all()
    cash, positions = _replay_records(list(records), initial)
    for sym, pos in sorted(positions.items()):
        db.add(
            TradePosition(
                id=uuid4().hex,
                account_id=account_id,
                symbol=sym,
                quantity=float(pos["quantity"]),
                cost=float(pos["cost"]),
                notes=None,
                meta={"rebuilt_by": "migrate_paper_user"},
            )
        )
    account.cash = round(cash, 4)
    await db.flush()
    return {
        "account_id": account_id,
        "name": (account.meta or {}).get("name") or te.ACCOUNT_DISPLAY_NAMES.get(account_id),
        "cash": round(cash, 4),
        "initial_cash": initial,
        "positions": {k: {"quantity": v["quantity"], "cost": round(v["cost"], 4)} for k, v in positions.items()},
        "trade_count": len(records),
    }


async def migrate(*, yes: bool = False) -> int:
    factory = get_session_factory()
    async with factory() as db:
        default = await te.ensure_default_account(db)
        # user account with same initial_cash as paper_default
        user = await db.get(TradeAccount, te.USER_ACCOUNT_ID)
        if user is None:
            user = TradeAccount(
                id=te.USER_ACCOUNT_ID,
                type="paper",
                cash=float(default.initial_cash),
                initial_cash=float(default.initial_cash),
                meta={"name": "我的模拟盘"},
            )
            db.add(user)
            await db.flush()
        else:
            # keep initial_cash aligned once if still virgin empty
            pass

        manual_ids = await _load_manual_ids(db)
        print(f"将划转的手工成交数: {len(manual_ids)}")
        if manual_ids:
            sample = (
                await db.execute(select(TradeRecord).where(TradeRecord.id.in_(manual_ids[:5])))
            ).scalars().all()
            for r in sample:
                print(
                    f"  sample {r.trade_date} {r.side} {r.symbol} ×{r.quantity} @{r.price} "
                    f"note={r.note!r} card_id={r.card_id}"
                )

        # Symbols that will occupy paper_user after manual move (for dedupe preview)
        move_rows = []
        if manual_ids:
            move_rows = (
                await db.execute(select(TradeRecord).where(TradeRecord.id.in_(manual_ids)))
            ).scalars().all()
        move_symbols = {str(r.symbol) for r in move_rows if r.symbol}
        occupied = await _paper_user_symbols(db, extra_symbols=move_symbols)
        legacy_plans, legacy_skips = await _plan_working_import(db, occupied_symbols=set(occupied))
        print(f"旧账本 working_positions 待导入: {len(legacy_plans)}")
        for p in legacy_plans:
            print(
                f"  导入计划 {p['symbol']} ×{p['quantity']} @{p['cost']:.4f} "
                f"金额={p['amount']:.2f} date={p['trade_date']}"
            )
        if legacy_skips:
            print(f"旧账本跳过 {len(legacy_skips)} 行:")
            for msg in legacy_skips:
                print(f"  {msg}")

        # Preview rebuild after hypothetical move + legacy import
        agent_recs = (
            await db.execute(
                select(TradeRecord)
                .where(TradeRecord.account_id == te.DEFAULT_ACCOUNT_ID)
                .order_by(TradeRecord.trade_time.asc())
            )
        ).scalars().all()
        user_recs = (
            await db.execute(
                select(TradeRecord)
                .where(TradeRecord.account_id == te.USER_ACCOUNT_ID)
                .order_by(TradeRecord.trade_time.asc())
            )
        ).scalars().all()
        move_set = set(manual_ids)
        preview_agent = [r for r in agent_recs if r.id not in move_set]
        preview_user = list(user_recs) + [r for r in agent_recs if r.id in move_set]
        # Synthetic fill objects for legacy preview (only fields used by replay)
        for p in legacy_plans:
            preview_user.append(
                SimpleNamespace(
                    id="preview",
                    side="buy",
                    symbol=p["symbol"],
                    quantity=p["quantity"],
                    price=p["cost"],
                    amount=p["amount"],
                    commission=0.0,
                    tax=0.0,
                    trade_time=p["trade_time"],
                )
            )
        preview_user.sort(key=lambda r: (r.trade_time, getattr(r, "id", "")))
        a_cash, a_pos = _replay_records(preview_agent, float(default.initial_cash))
        u_cash, u_pos = _replay_records(preview_user, float(user.initial_cash))
        print(
            f"重建预览 paper_default: cash={a_cash:.2f} positions={len(a_pos)} trades={len(preview_agent)}"
        )
        print(
            f"重建预览 paper_user:    cash={u_cash:.2f} positions={len(u_pos)} "
            f"trades={len(preview_user)} (含旧账本导入 {len(legacy_plans)})"
        )

        if not yes:
            ans = input("确认执行迁移？[y/N] ").strip().lower()
            if ans not in {"y", "yes"}:
                print("已取消")
                return 1

        moved = 0
        if manual_ids:
            result = await db.execute(
                update(TradeRecord)
                .where(TradeRecord.id.in_(manual_ids))
                .values(account_id=te.USER_ACCOUNT_ID)
            )
            moved = result.rowcount or 0
            print(f"已划转 {moved} 条成交 → paper_user")
        else:
            print("无待划转手工成交（幂等跳过划账）")

        # Import legacy working_positions after manual move, before rebuild
        occupied_after = await _paper_user_symbols(db)
        legacy_plans_apply, legacy_skips_apply = await _plan_working_import(
            db, occupied_symbols=set(occupied_after)
        )
        for msg in legacy_skips_apply:
            if msg.startswith("警告："):
                print(msg)
        imported = await _apply_working_import(db, legacy_plans_apply)
        print(f"旧账本已导入 {imported} 条买入成交 → paper_user")

        agent_summary = await _rebuild_account(db, te.DEFAULT_ACCOUNT_ID)
        user_summary = await _rebuild_account(db, te.USER_ACCOUNT_ID)

        # Mark mixed historical daily snapshots on paper_default
        dailies = (
            await db.execute(
                select(TradeAccountDaily).where(
                    TradeAccountDaily.account_id == te.DEFAULT_ACCOUNT_ID,
                    TradeAccountDaily.trade_date < date.today(),
                )
            )
        ).scalars().all()
        marked = 0
        for row in dailies:
            meta = dict(row.meta or {})
            if meta.get("mixed_before_migration"):
                continue
            meta["mixed_before_migration"] = True
            meta["migration_date"] = MIGRATION_DATE
            row.meta = meta
            marked += 1

        await db.commit()
        print(f"已标记混合快照行: {marked}")
        print("重建结果:")
        for s in (agent_summary, user_summary):
            print(
                f"  {s['account_id']} ({s['name']}): cash={s['cash']:.2f} "
                f"trades={s['trade_count']} positions={s['positions']}"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate manual paper trades to paper_user")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    args = parser.parse_args(argv)
    return asyncio.run(migrate(yes=args.yes))


if __name__ == "__main__":
    raise SystemExit(main())
