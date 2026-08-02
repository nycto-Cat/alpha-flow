"""Restore builtin paper accounts from pre-pytest archives and purge pytest history.

Picks the earliest archive per account (state before first pytest wipe), filters
pytest seed symbols (688 + hex, not 688 + digits), replays ledger, deletes pytest archives.

Usage:
  uv run python scripts/restore_paper_pre_pytest.py           # dry-run
  uv run python scripts/restore_paper_pre_pytest.py --yes     # apply
"""

from __future__ import annotations

import argparse
import asyncio
import re
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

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

# Earliest archive per account (captured before first pytest reset_all batch).
RESTORE_ARCHIVE_BY_ACCOUNT: dict[str, str] = {
    "paper_user": "934d9126ffe14700b2548d5114b51ff5",
    "paper_default": "b189fe2101744ed8bb4528339eda5390",
    "paper_mechanical": "53b9b91a295f4c798c4d182bb4e9247f",
}

_HEX688 = re.compile(r"^688[0-9a-f]{3}$", re.IGNORECASE)
_DIG688 = re.compile(r"^688\d{3}$")


def is_pytest_seed_symbol(symbol: str) -> bool:
    """688 + 3 hex chars from uuid (e.g. 688f7b); keep real STAR 688001-style codes."""
    s = str(symbol or "").strip()
    return bool(_HEX688.match(s) and not _DIG688.match(s))


def _parse_date(raw: Any) -> date:
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if isinstance(raw, datetime):
        return raw.date()
    return date.fromisoformat(str(raw)[:10])


def _parse_dt(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    text = str(raw or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _replay_records(records: list[Any], initial_cash: float) -> tuple[float, dict[str, dict[str, float]]]:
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


def _filter_trades(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in trades if not is_pytest_seed_symbol(str(t.get("symbol") or ""))]


def _filter_positions(positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [p for p in positions if not is_pytest_seed_symbol(str(p.get("symbol") or ""))]


async def _pick_earliest_archive_id(db, account_id: str) -> str | None:
    row = (
        await db.execute(
            select(PaperResetArchive)
            .where(PaperResetArchive.account_id == account_id)
            .order_by(PaperResetArchive.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return row.id if row else None


async def _plan_restore(db) -> dict[str, Any]:
    plans: list[dict[str, Any]] = []
    pytest_archives: list[str] = []
    all_archives = (await db.execute(select(PaperResetArchive))).scalars().all()
    for ar in all_archives:
        if str(ar.reason or "").startswith("pytest"):
            pytest_archives.append(ar.id)

    for aid in BUILTIN_PAPER_ACCOUNTS:
        archive_id = RESTORE_ARCHIVE_BY_ACCOUNT.get(aid) or await _pick_earliest_archive_id(db, aid)
        if not archive_id:
            plans.append({"account_id": aid, "error": "no archive"})
            continue
        ar = await db.get(PaperResetArchive, archive_id)
        if ar is None:
            plans.append({"account_id": aid, "error": f"archive missing {archive_id}"})
            continue
        snap = dict(ar.snapshot or {})
        trades = _filter_trades(list(snap.get("trades") or []))
        positions_snap = _filter_positions(list(snap.get("positions") or []))
        replay_rows = [
            SimpleNamespace(
                side=t.get("side"),
                symbol=t.get("symbol"),
                quantity=t.get("quantity"),
                price=t.get("price"),
                amount=t.get("amount"),
                commission=t.get("commission"),
                tax=t.get("tax"),
            )
            for t in sorted(trades, key=lambda x: (str(x.get("trade_time") or ""), str(x.get("id") or "")))
        ]
        initial = float(ar.initial_cash)
        cash, replay_pos = _replay_records(replay_rows, initial)
        plans.append(
            {
                "account_id": aid,
                "archive_id": archive_id,
                "generation": int(ar.generation),
                "initial_cash": initial,
                "cash": round(cash, 4),
                "trade_count": len(trades),
                "position_count": len(positions_snap),
                "positions_snap": positions_snap,
                "positions": replay_pos,
                "trades": trades,
                "equity_curve": list(snap.get("equity_curve") or []),
                "state_corrections": list(snap.get("state_corrections") or []),
                "price_corrections": list(snap.get("price_corrections") or []),
                "auto_trade_logs": list(snap.get("auto_trade_logs") or []),
                "working_positions": _filter_positions(list(snap.get("working_positions") or [])),
            }
        )
    return {"plans": plans, "pytest_archive_ids": pytest_archives}


async def _clear_account_active(db, account_id: str) -> None:
    await db.execute(delete(TradePriceCorrection).where(TradePriceCorrection.account_id == account_id))
    await db.execute(delete(TradeRecord).where(TradeRecord.account_id == account_id))
    await db.execute(delete(StateCorrection).where(StateCorrection.account_id == account_id))
    await db.execute(delete(TradeAccountDaily).where(TradeAccountDaily.account_id == account_id))
    await db.execute(delete(AutoTradeLog).where(AutoTradeLog.account_id == account_id))
    await db.execute(delete(TradePosition).where(TradePosition.account_id == account_id))


async def _apply_restore(db, plan: dict[str, Any]) -> None:
    aid = plan["account_id"]
    acc = await db.get(TradeAccount, aid)
    if acc is None:
        raise RuntimeError(f"missing account {aid}")

    await _clear_account_active(db, aid)

    acc.cash = float(plan["cash"])
    acc.initial_cash = float(plan["initial_cash"])
    meta = dict(acc.meta or {})
    meta["generation"] = int(plan["generation"])
    meta.pop("last_reset_at", None)
    meta.pop("last_reset_reason", None)
    meta["restored_from_archive"] = plan["archive_id"]
    meta["restored_at"] = datetime.now(timezone.utc).isoformat()
    acc.meta = meta

    trade_ids = {str(t.get("id")) for t in plan["trades"] if t.get("id")}

    for p in plan.get("positions_snap") or []:
        db.add(
            TradePosition(
                id=uuid4().hex,
                account_id=aid,
                symbol=str(p["symbol"]),
                quantity=float(p["quantity"]),
                cost=float(p["cost"]),
                notes=p.get("notes"),
                meta={"restored_from_archive": plan["archive_id"]},
            )
        )

    for t in plan["trades"]:
        db.add(
            TradeRecord(
                id=str(t.get("id") or uuid4().hex),
                account_id=aid,
                symbol=str(t["symbol"]),
                side=str(t["side"]),
                price=float(t["price"]),
                quantity=float(t["quantity"]),
                amount=float(t["amount"]),
                commission=float(t.get("commission") or 0),
                tax=float(t.get("tax") or 0),
                trade_time=_parse_dt(t.get("trade_time")),
                trade_date=_parse_date(t.get("trade_date")),
                card_id=t.get("card_id"),
                note=t.get("note"),
                meta=dict(t.get("meta") or {}),
            )
        )

    await db.flush()

    for d in plan["equity_curve"]:
        db.add(
            TradeAccountDaily(
                account_id=aid,
                trade_date=_parse_date(d.get("trade_date")),
                cash=float(d["cash"]),
                market_value=float(d.get("market_value") or 0),
                total_assets=float(d["total_assets"]),
                daily_pnl=float(d.get("daily_pnl") or 0),
                cumulative_return=float(d.get("cumulative_return") or 0),
                hs300_close=d.get("hs300_close"),
                hs300_return=d.get("hs300_return"),
                meta=dict(d.get("meta") or {}),
            )
        )

    for s in plan["state_corrections"]:
        db.add(
            StateCorrection(
                id=str(s.get("id") or uuid4().hex),
                account_id=aid,
                type=str(s["type"]),
                symbol=s.get("symbol"),
                old_value=float(s["old_value"]),
                new_value=float(s["new_value"]),
                diff=float(s["diff"]),
                reason=str(s.get("reason") or ""),
                operator=str(s.get("operator") or "local"),
                meta=dict(s.get("meta") or {}),
                created_at=_parse_dt(s.get("created_at")) if s.get("created_at") else datetime.now(timezone.utc),
            )
        )

    for c in plan["price_corrections"]:
        if str(c.get("trade_id") or "") not in trade_ids:
            continue
        db.add(
            TradePriceCorrection(
                id=str(c.get("id") or uuid4().hex),
                trade_id=str(c["trade_id"]),
                account_id=aid,
                symbol=str(c["symbol"]),
                side=str(c["side"]),
                quantity=float(c["quantity"]),
                old_price=float(c["old_price"]),
                new_price=float(c["new_price"]),
                cash_diff=float(c["cash_diff"]),
                reason=str(c.get("reason") or ""),
                operator=str(c.get("operator") or "local"),
                idempotency_key=c.get("idempotency_key"),
                meta=dict(c.get("meta") or {}),
                created_at=_parse_dt(c.get("created_at")) if c.get("created_at") else datetime.now(timezone.utc),
            )
        )

    for l in plan["auto_trade_logs"]:
        db.add(
            AutoTradeLog(
                id=str(l.get("id") or uuid4().hex),
                account_id=aid,
                trade_date=_parse_date(l.get("trade_date")),
                decision=dict(l.get("decision") or {}),
                executed=list(l.get("executed") or []),
                blocked=list(l.get("blocked") or []),
                holds=list(l.get("holds") or []),
                progress=dict(l.get("progress") or {}),
                meta=dict(l.get("meta") or {}),
                created_at=_parse_dt(l.get("created_at")) if l.get("created_at") else datetime.now(timezone.utc),
            )
        )

    if aid == "paper_default":
        await db.execute(delete(WorkingPosition))
        for w in plan.get("working_positions") or []:
            db.add(
                WorkingPosition(
                    id=str(w.get("id") or uuid4().hex),
                    symbol=str(w["symbol"]),
                    quantity=float(w["quantity"]),
                    cost=float(w["cost"]),
                    notes=w.get("notes"),
                    meta=dict(w.get("meta") or {}),
                )
            )


async def restore(*, yes: bool = False) -> int:
    factory = get_session_factory()
    async with factory() as db:
        preview = await _plan_restore(db)
        print(f"将删除 pytest 归档: {len(preview['pytest_archive_ids'])} 条")
        for p in preview["plans"]:
            if p.get("error"):
                print(f"  {p['account_id']}: ERROR {p['error']}")
                continue
            print(
                f"  {p['account_id']}: gen→{p['generation']} cash={p['cash']:.2f} "
                f"trades={p['trade_count']} positions={p['position_count']} "
                f"archive={p['archive_id'][:8]}…"
            )
        if not yes:
            ans = input("确认恢复并清除 pytest 历史归档？[y/N] ").strip().lower()
            if ans not in {"y", "yes"}:
                print("已取消")
                return 1

        for p in preview["plans"]:
            if p.get("error"):
                raise RuntimeError(p["error"])
            await _apply_restore(db, p)

        if preview["pytest_archive_ids"]:
            await db.execute(
                delete(PaperResetArchive).where(PaperResetArchive.id.in_(preview["pytest_archive_ids"]))
            )

        await db.commit()
        print("恢复完成。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Restore paper trading pre-pytest state")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation")
    args = parser.parse_args(argv)
    return asyncio.run(restore(yes=args.yes))


if __name__ == "__main__":
    raise SystemExit(main())
