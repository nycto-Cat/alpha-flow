"""Migrate manual paper trades from paper_default → paper_user and rebuild ledgers.

Usage:
  uv run python scripts/migrate_paper_user.py          # dry-run + confirm
  uv run python scripts/migrate_paper_user.py --yes    # apply without prompt
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, or_, select, update

from server.storage.db import get_session_factory
from server.storage.models import TradeAccount, TradeAccountDaily, TradePosition, TradeRecord
from server.trading import engine as te

MIGRATION_DATE = date.today().isoformat()


def _replay_records(records: list[TradeRecord], initial_cash: float) -> tuple[float, dict[str, dict[str, float]]]:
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

        # Preview rebuild after hypothetical move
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
        preview_user.sort(key=lambda r: (r.trade_time, r.id))
        a_cash, a_pos = _replay_records(preview_agent, float(default.initial_cash))
        u_cash, u_pos = _replay_records(preview_user, float(user.initial_cash))
        print(
            f"重建预览 paper_default: cash={a_cash:.2f} positions={len(a_pos)} trades={len(preview_agent)}"
        )
        print(
            f"重建预览 paper_user:    cash={u_cash:.2f} positions={len(u_pos)} trades={len(preview_user)}"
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
