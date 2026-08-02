"""Paper trading engine — place orders, T+1 sellable, settle equity."""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from server.market.symbol_sources import normalize_symbol
from server.storage.db import get_session_factory
from server.storage.models import (
    StockDaily,
    StockSnapshot,
    TradeAccount,
    TradeAccountDaily,
    TradePosition,
    TradeRecord,
)
from server.trading.fees import commission_for_notional, sell_fees

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_ACCOUNT_ID = "paper_default"
MECHANICAL_ACCOUNT_ID = "paper_mechanical"
USER_ACCOUNT_ID = "paper_user"
DEFAULT_INITIAL_CASH = 10000.0
LOT_SIZE = 100
HS300_SYMBOL = "000300"

ACCOUNT_DISPLAY_NAMES: dict[str, str] = {
    USER_ACCOUNT_ID: "我的模拟盘",
    DEFAULT_ACCOUNT_ID: "Agent 模拟盘",
    MECHANICAL_ACCOUNT_ID: "机械基准",
}


class OrderError(Exception):
    """User-facing order rejection (not executed)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, "message": self.message}


def cn_trade_date(now: datetime | None = None) -> date:
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(CN_TZ).date()


def validate_lot(quantity: float) -> None:
    qty = float(quantity)
    if qty <= 0:
        raise OrderError("invalid_qty", "数量必须大于 0")
    if abs(qty - round(qty)) > 1e-9:
        raise OrderError("invalid_qty", "数量须为整数股")
    iq = int(round(qty))
    if iq % LOT_SIZE != 0:
        raise OrderError("lot_size", f"A股买入/卖出数量须为 {LOT_SIZE} 股整数倍（当前 {iq}）")


def buy_cash_needed(price: float, quantity: float) -> dict[str, float]:
    amount = float(price) * float(quantity)
    commission = commission_for_notional(amount)
    return {
        "amount": round(amount, 4),
        "commission": round(commission, 4),
        "tax": 0.0,
        "total_debit": round(amount + commission, 4),
    }


def sell_cash_proceeds(price: float, quantity: float) -> dict[str, float]:
    fees = sell_fees(price, quantity)
    amount = float(fees["notional"])
    return {
        "amount": round(amount, 4),
        "commission": float(fees["commission"]),
        "tax": float(fees["stamp_tax"]),
        "total_credit": round(amount - fees["commission"] - fees["stamp_tax"], 4),
    }


async def ensure_default_account(db: AsyncSession | None = None) -> TradeAccount:
    if db is not None:
        return await _ensure_builtin_account(db, DEFAULT_ACCOUNT_ID, name="Agent 模拟盘")
    factory = get_session_factory()
    async with factory() as session:
        return await _ensure_builtin_account(session, DEFAULT_ACCOUNT_ID, name="Agent 模拟盘")


async def ensure_mechanical_account(db: AsyncSession | None = None) -> TradeAccount:
    if db is not None:
        return await _ensure_builtin_account(
            db, MECHANICAL_ACCOUNT_ID, name="机械基准", extra_meta={"role": "mechanical_baseline"}
        )
    factory = get_session_factory()
    async with factory() as session:
        return await _ensure_builtin_account(
            session, MECHANICAL_ACCOUNT_ID, name="机械基准", extra_meta={"role": "mechanical_baseline"}
        )


async def ensure_user_account(db: AsyncSession | None = None) -> TradeAccount:
    if db is not None:
        return await _ensure_builtin_account(db, USER_ACCOUNT_ID, name="我的模拟盘")
    factory = get_session_factory()
    async with factory() as session:
        return await _ensure_builtin_account(session, USER_ACCOUNT_ID, name="我的模拟盘")


async def _ensure_builtin_account(
    db: AsyncSession,
    account_id: str,
    *,
    name: str,
    extra_meta: dict[str, Any] | None = None,
) -> TradeAccount:
    row = await db.get(TradeAccount, account_id)
    if row is not None:
        return row
    meta: dict[str, Any] = {"name": name}
    if extra_meta:
        meta.update(extra_meta)
    # Agent account: derive cash from existing trade_positions if any
    cash = DEFAULT_INITIAL_CASH
    if account_id == DEFAULT_ACCOUNT_ID:
        pos_cost = (
            await db.execute(
                select(func.coalesce(func.sum(TradePosition.quantity * TradePosition.cost), 0.0)).where(
                    TradePosition.account_id == account_id
                )
            )
        ).scalar()
        cost_sum = float(pos_cost or 0.0)
        cash = max(0.0, DEFAULT_INITIAL_CASH - cost_sum)
        meta["seeded_from_positions"] = True
    row = TradeAccount(
        id=account_id,
        type="paper",
        cash=cash,
        initial_cash=DEFAULT_INITIAL_CASH,
        meta=meta,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _resolve_account(db: AsyncSession, account_id: str) -> TradeAccount:
    if account_id == DEFAULT_ACCOUNT_ID:
        return await _ensure_builtin_account(db, DEFAULT_ACCOUNT_ID, name="Agent 模拟盘")
    if account_id == MECHANICAL_ACCOUNT_ID:
        return await _ensure_builtin_account(
            db, MECHANICAL_ACCOUNT_ID, name="机械基准", extra_meta={"role": "mechanical_baseline"}
        )
    if account_id == USER_ACCOUNT_ID:
        return await _ensure_builtin_account(db, USER_ACCOUNT_ID, name="我的模拟盘")
    row = await db.get(TradeAccount, account_id)
    if row is None:
        raise OrderError("account_not_found", f"账户不存在：{account_id}")
    return row


async def get_or_create_account(account_id: str | None = None) -> TradeAccount:
    aid = account_id or DEFAULT_ACCOUNT_ID
    factory = get_session_factory()
    async with factory() as db:
        return await _resolve_account(db, aid)


async def latest_price(symbol: str) -> float | None:
    """Prefer stock_snapshots.latest, else latest stock_daily.close."""
    code = normalize_symbol(symbol)
    factory = get_session_factory()
    async with factory() as db:
        snap = await db.get(StockSnapshot, code)
        if snap is not None and snap.latest is not None and float(snap.latest) > 0:
            return float(snap.latest)
        row = (
            await db.execute(
                select(StockDaily)
                .where(StockDaily.symbol == code, StockDaily.close.is_not(None))
                .order_by(StockDaily.trade_date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None and row.close is not None and float(row.close) > 0:
            return float(row.close)
    return None


async def sellable_quantity(
    account_id: str,
    symbol: str,
    *,
    as_of: date | None = None,
    db: AsyncSession | None = None,
) -> float:
    """Shares eligible to sell under T+1 (exclude same-day buys)."""
    code = normalize_symbol(symbol)
    day = as_of or cn_trade_date()

    async def _run(session: AsyncSession) -> float:
        pos = (
            await session.execute(
                select(TradePosition).where(
                    TradePosition.account_id == account_id,
                    TradePosition.symbol == code,
                )
            )
        ).scalar_one_or_none()
        if pos is None or float(pos.quantity or 0) <= 0:
            return 0.0
        today_buys = (
            await session.execute(
                select(func.coalesce(func.sum(TradeRecord.quantity), 0.0)).where(
                    TradeRecord.account_id == account_id,
                    TradeRecord.symbol == code,
                    TradeRecord.side == "buy",
                    TradeRecord.trade_date == day,
                )
            )
        ).scalar()
        held = float(pos.quantity)
        locked = float(today_buys or 0.0)
        return max(0.0, held - locked)

    if db is not None:
        return await _run(db)
    factory = get_session_factory()
    async with factory() as session:
        return await _run(session)


async def place_order(
    *,
    account_id: str | None = None,
    symbol: str,
    side: str,
    quantity: float,
    price: float | None = None,
    card_id: str | None = None,
    note: str | None = None,
    trade_time: datetime | None = None,
    require_card: bool = False,
) -> dict[str, Any]:
    """Execute a paper fill. Raises OrderError on rejection."""
    aid = account_id or DEFAULT_ACCOUNT_ID
    code = normalize_symbol(symbol)
    side_n = (side or "").strip().lower()
    if side_n not in {"buy", "sell"}:
        raise OrderError("invalid_side", "方向须为 buy 或 sell")
    if require_card and not (card_id or "").strip():
        raise OrderError("missing_card", "自动交易必须关联决策卡片 card_id")
    validate_lot(quantity)
    qty = float(int(round(float(quantity))))

    fill_price = float(price) if price is not None else None
    if fill_price is None:
        fill_price = await latest_price(code)
    if fill_price is None or fill_price <= 0:
        raise OrderError("no_price", f"无法取得 {code} 最新价，请手动填写价格")

    now = trade_time or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    trade_day = cn_trade_date(now)

    factory = get_session_factory()
    async with factory() as db:
        account = await _resolve_account(db, aid)

        pos = (
            await db.execute(
                select(TradePosition).where(
                    TradePosition.account_id == aid,
                    TradePosition.symbol == code,
                )
            )
        ).scalar_one_or_none()

        if side_n == "buy":
            fees = buy_cash_needed(fill_price, qty)
            if float(account.cash) + 1e-9 < fees["total_debit"]:
                raise OrderError(
                    "insufficient_cash",
                    f"资金不足：需要 {fees['total_debit']:.2f}，可用现金 {float(account.cash):.2f}",
                )
            account.cash = float(account.cash) - fees["total_debit"]
            if pos is None:
                pos = TradePosition(
                    id=uuid4().hex,
                    account_id=aid,
                    symbol=code,
                    quantity=qty,
                    cost=fill_price,
                    notes=note,
                    meta={},
                )
                db.add(pos)
            else:
                old_q = float(pos.quantity or 0)
                old_c = float(pos.cost or 0)
                new_q = old_q + qty
                pos.cost = ((old_q * old_c) + (qty * fill_price)) / new_q if new_q else fill_price
                pos.quantity = new_q
            commission = fees["commission"]
            tax = 0.0
            amount = fees["amount"]
        else:
            held = float(pos.quantity) if pos is not None else 0.0
            if held + 1e-9 < qty:
                raise OrderError("insufficient_position", f"持仓不足：持有 {held:.0f}，卖出 {qty:.0f}")
            sellable = await sellable_quantity(aid, code, as_of=trade_day, db=db)
            if sellable + 1e-9 < qty:
                raise OrderError(
                    "t1_locked",
                    f"T+1 限制：可卖 {sellable:.0f} 股（当日买入次日可卖），请求卖出 {qty:.0f}",
                )
            fees = sell_cash_proceeds(fill_price, qty)
            account.cash = float(account.cash) + fees["total_credit"]
            assert pos is not None
            new_q = held - qty
            if new_q <= 1e-9:
                await db.delete(pos)
                pos = None
            else:
                pos.quantity = new_q
            commission = fees["commission"]
            tax = fees["tax"]
            amount = fees["amount"]

        rec = TradeRecord(
            id=uuid4().hex,
            account_id=aid,
            symbol=code,
            side=side_n,
            price=fill_price,
            quantity=qty,
            amount=amount,
            commission=commission,
            tax=tax,
            trade_time=now,
            trade_date=trade_day,
            card_id=card_id,
            note=note,
            meta={},
        )
        db.add(rec)
        await db.commit()
        await db.refresh(rec)
        await db.refresh(account)

        return {
            "ok": True,
            "order": _record_dict(rec),
            "account": {
                "id": account.id,
                "cash": round(float(account.cash), 4),
                "initial_cash": round(float(account.initial_cash), 4),
            },
            "position": (
                {
                    "symbol": pos.symbol,
                    "quantity": pos.quantity,
                    "cost": pos.cost,
                }
                if pos is not None
                else None
            ),
        }


def _record_dict(r: TradeRecord) -> dict[str, Any]:
    return {
        "id": r.id,
        "account_id": r.account_id,
        "symbol": r.symbol,
        "side": r.side,
        "price": r.price,
        "quantity": r.quantity,
        "amount": r.amount,
        "commission": r.commission,
        "tax": r.tax,
        "fee_total": round(float(r.commission or 0) + float(r.tax or 0), 4),
        "trade_time": r.trade_time.isoformat() if r.trade_time else None,
        "trade_date": r.trade_date.isoformat() if r.trade_date else None,
        "card_id": r.card_id,
        "note": r.note,
    }


async def account_summary(account_id: str | None = None) -> dict[str, Any]:
    """Cash + marked-to-market positions → total assets / cumulative P&L."""
    aid = account_id or DEFAULT_ACCOUNT_ID
    factory = get_session_factory()
    async with factory() as db:
        account = await _resolve_account(db, aid)
        positions = (
            await db.execute(
                select(TradePosition)
                .where(TradePosition.account_id == aid)
                .order_by(TradePosition.symbol)
            )
        ).scalars().all()
        mv = 0.0
        details: list[dict[str, Any]] = []
        for p in positions:
            last = None
            snap = await db.get(StockSnapshot, p.symbol)
            if snap is not None and snap.latest is not None:
                last = float(snap.latest)
            if last is None:
                last = float(p.cost or 0)
            row_mv = last * float(p.quantity or 0)
            mv += row_mv
            details.append(
                {
                    "symbol": p.symbol,
                    "quantity": p.quantity,
                    "cost": p.cost,
                    "last": last,
                    "market_value": round(row_mv, 4),
                }
            )
        cash = float(account.cash)
        total = cash + mv
        initial = float(account.initial_cash)
        cum_pnl = total - initial
        cum_ret = (cum_pnl / initial) if initial else 0.0
        name = None
        meta = account.meta if isinstance(account.meta, dict) else {}
        if isinstance(account.meta, dict):
            name = account.meta.get("name")
        return {
            "id": account.id,
            "type": account.type,
            "name": name or ACCOUNT_DISPLAY_NAMES.get(account.id),
            "cash": round(cash, 4),
            "initial_cash": round(initial, 4),
            "market_value": round(mv, 4),
            "total_assets": round(total, 4),
            "cumulative_pnl": round(cum_pnl, 4),
            "cumulative_return": round(cum_ret, 6),
            "generation": int(meta.get("generation") or 1),
            "last_reset_at": meta.get("last_reset_at"),
            "last_reset_reason": meta.get("last_reset_reason"),
            "positions": details,
            "as_of": datetime.now(timezone.utc).isoformat(),
        }


async def list_accounts() -> list[dict[str, Any]]:
    """Builtin paper accounts: user / agent / mechanical."""
    await ensure_user_account()
    await ensure_default_account()
    await ensure_mechanical_account()
    out: list[dict[str, Any]] = []
    for aid in (USER_ACCOUNT_ID, DEFAULT_ACCOUNT_ID, MECHANICAL_ACCOUNT_ID):
        summary = await account_summary(aid)
        summary["name"] = summary.get("name") or ACCOUNT_DISPLAY_NAMES.get(aid) or aid
        out.append(summary)
    return out


async def list_orders(
    *,
    account_id: str | None = None,
    symbol: str | None = None,
    days: int = 90,
    limit: int = 200,
) -> list[dict[str, Any]]:
    aid = account_id or DEFAULT_ACCOUNT_ID
    cutoff = cn_trade_date()
    from datetime import timedelta

    start = cutoff - timedelta(days=max(1, int(days)))
    factory = get_session_factory()
    async with factory() as db:
        await _resolve_account(db, aid)
        q = select(TradeRecord).where(
            TradeRecord.account_id == aid,
            TradeRecord.trade_date >= start,
        )
        if symbol:
            q = q.where(TradeRecord.symbol == normalize_symbol(symbol))
        q = q.order_by(TradeRecord.trade_time.desc()).limit(min(500, max(1, limit)))
        rows = (await db.execute(q)).scalars().all()
        return [_record_dict(r) for r in rows]


async def list_positions_paper(account_id: str | None = None) -> list[dict[str, Any]]:
    from server.trading.fees import enrich_position_row

    aid = account_id or DEFAULT_ACCOUNT_ID
    day = cn_trade_date()
    factory = get_session_factory()
    async with factory() as db:
        await _resolve_account(db, aid)
        rows = (
            await db.execute(
                select(TradePosition)
                .where(TradePosition.account_id == aid)
                .order_by(TradePosition.symbol)
            )
        ).scalars().all()
        out: list[dict[str, Any]] = []
        for r in rows:
            sellable = await sellable_quantity(aid, r.symbol, as_of=day, db=db)
            last = None
            name = None
            snap = await db.get(StockSnapshot, r.symbol)
            if snap is not None:
                if snap.latest is not None:
                    last = float(snap.latest)
                name = snap.name or None
            base = {
                "id": r.id,
                "symbol": r.symbol,
                "name": name,
                "quantity": r.quantity,
                "cost": r.cost,
                "sellable": sellable,
                "notes": r.notes,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            enriched = enrich_position_row(base, last=last)
            enriched["last"] = last
            out.append(enriched)
        return out


async def settle_daily(
    *,
    account_id: str | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Mark-to-market with stock_daily closes; upsert trade_account_daily."""
    aid = account_id or DEFAULT_ACCOUNT_ID
    day = as_of or cn_trade_date()
    factory = get_session_factory()
    async with factory() as db:
        account = await _resolve_account(db, aid)
        positions = (
            await db.execute(select(TradePosition).where(TradePosition.account_id == aid))
        ).scalars().all()
        mv = 0.0
        priced: list[dict[str, Any]] = []
        for p in positions:
            close_row = (
                await db.execute(
                    select(StockDaily)
                    .where(
                        StockDaily.symbol == p.symbol,
                        StockDaily.trade_date <= day,
                        StockDaily.close.is_not(None),
                    )
                    .order_by(StockDaily.trade_date.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            px = float(close_row.close) if close_row and close_row.close is not None else float(p.cost or 0)
            row_mv = px * float(p.quantity or 0)
            mv += row_mv
            priced.append({"symbol": p.symbol, "qty": p.quantity, "close": px, "mv": row_mv})

        cash = float(account.cash)
        total = cash + mv
        initial = float(account.initial_cash)
        cum_ret = ((total - initial) / initial) if initial else 0.0

        prev = (
            await db.execute(
                select(TradeAccountDaily)
                .where(TradeAccountDaily.account_id == aid, TradeAccountDaily.trade_date < day)
                .order_by(TradeAccountDaily.trade_date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        prev_total = float(prev.total_assets) if prev else initial
        daily_pnl = total - prev_total

        # HS300
        hs300_close = None
        hs300_ret = None
        hs = (
            await db.execute(
                select(StockDaily)
                .where(StockDaily.symbol == HS300_SYMBOL, StockDaily.trade_date <= day)
                .order_by(StockDaily.trade_date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if hs and hs.close is not None:
            hs300_close = float(hs.close)
            # baseline: first snapshot's hs300 or earliest available after account create
            first_snap = (
                await db.execute(
                    select(TradeAccountDaily)
                    .where(
                        TradeAccountDaily.account_id == aid,
                        TradeAccountDaily.hs300_close.is_not(None),
                    )
                    .order_by(TradeAccountDaily.trade_date.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            base = float(first_snap.hs300_close) if first_snap and first_snap.hs300_close else hs300_close
            if base and base > 0:
                hs300_ret = (hs300_close / base) - 1.0

        existing = await db.get(TradeAccountDaily, {"account_id": aid, "trade_date": day})
        if existing is None:
            existing = TradeAccountDaily(account_id=aid, trade_date=day)
            db.add(existing)
        existing.cash = round(cash, 4)
        existing.market_value = round(mv, 4)
        existing.total_assets = round(total, 4)
        existing.daily_pnl = round(daily_pnl, 4)
        existing.cumulative_return = round(cum_ret, 6)
        existing.hs300_close = hs300_close
        existing.hs300_return = round(hs300_ret, 6) if hs300_ret is not None else None
        existing.meta = {"positions": priced}
        await db.commit()

        return {
            "ok": True,
            "account_id": aid,
            "trade_date": day.isoformat(),
            "cash": existing.cash,
            "market_value": existing.market_value,
            "total_assets": existing.total_assets,
            "daily_pnl": existing.daily_pnl,
            "cumulative_return": existing.cumulative_return,
            "hs300_close": existing.hs300_close,
            "hs300_return": existing.hs300_return,
        }


async def equity_curve(
    *,
    account_id: str | None = None,
    days: int = 120,
) -> list[dict[str, Any]]:
    from datetime import timedelta

    aid = account_id or DEFAULT_ACCOUNT_ID
    start = cn_trade_date() - timedelta(days=max(1, int(days)))
    factory = get_session_factory()
    async with factory() as db:
        await _resolve_account(db, aid)
        rows = (
            await db.execute(
                select(TradeAccountDaily)
                .where(
                    TradeAccountDaily.account_id == aid,
                    TradeAccountDaily.trade_date >= start,
                )
                .order_by(TradeAccountDaily.trade_date.asc())
            )
        ).scalars().all()
        return [
            {
                "trade_date": r.trade_date.isoformat(),
                "cash": r.cash,
                "market_value": r.market_value,
                "total_assets": r.total_assets,
                "daily_pnl": r.daily_pnl,
                "cumulative_return": r.cumulative_return,
                "hs300_return": r.hs300_return,
            }
            for r in rows
        ]


async def equity_compare(*, days: int = 120) -> dict[str, Any]:
    """User / Agent / mechanical cumulative returns + Agent alpha vs mechanical."""
    await ensure_user_account()
    await ensure_mechanical_account()
    agent = await equity_curve(account_id=DEFAULT_ACCOUNT_ID, days=days)
    mech = await equity_curve(account_id=MECHANICAL_ACCOUNT_ID, days=days)
    user = await equity_curve(account_id=USER_ACCOUNT_ID, days=days)
    agent_sum = await account_summary(DEFAULT_ACCOUNT_ID)
    mech_sum = await account_summary(MECHANICAL_ACCOUNT_ID)
    user_sum = await account_summary(USER_ACCOUNT_ID)
    a_ret = float(agent_sum.get("cumulative_return") or 0)
    m_ret = float(mech_sum.get("cumulative_return") or 0)
    u_ret = float(user_sum.get("cumulative_return") or 0)
    return {
        "agent": agent,
        "mechanical": mech,
        "user": user,
        "agent_account_id": DEFAULT_ACCOUNT_ID,
        "mechanical_account_id": MECHANICAL_ACCOUNT_ID,
        "user_account_id": USER_ACCOUNT_ID,
        "accounts": [
            {
                "id": USER_ACCOUNT_ID,
                "name": ACCOUNT_DISPLAY_NAMES[USER_ACCOUNT_ID],
                "items": user,
            },
            {
                "id": DEFAULT_ACCOUNT_ID,
                "name": ACCOUNT_DISPLAY_NAMES[DEFAULT_ACCOUNT_ID],
                "items": agent,
            },
            {
                "id": MECHANICAL_ACCOUNT_ID,
                "name": ACCOUNT_DISPLAY_NAMES[MECHANICAL_ACCOUNT_ID],
                "items": mech,
            },
        ],
        "latest": {
            "agent_return": a_ret,
            "mechanical_return": m_ret,
            "user_return": u_ret,
            "agent_alpha": round(a_ret - m_ret, 6),
            "agent_assets": agent_sum.get("total_assets"),
            "mechanical_assets": mech_sum.get("total_assets"),
            "user_assets": user_sum.get("total_assets"),
        },
    }


async def settle_all_paper(*, as_of: date | None = None) -> dict[str, Any]:
    """Settle Agent + mechanical + user accounts."""
    await ensure_user_account()
    await ensure_mechanical_account()
    agent = await settle_daily(account_id=DEFAULT_ACCOUNT_ID, as_of=as_of)
    mech = await settle_daily(account_id=MECHANICAL_ACCOUNT_ID, as_of=as_of)
    user = await settle_daily(account_id=USER_ACCOUNT_ID, as_of=as_of)
    return {"ok": True, "agent": agent, "mechanical": mech, "user": user}


def _mechanical_day_summary(notes: list[str]) -> str:
    kinds: set[str] = set()
    for n in notes:
        raw = (n or "").lower()
        if raw.startswith("mechanical:exit"):
            kinds.add("exit")
        elif raw.startswith("mechanical:trim"):
            kinds.add("trim")
        elif raw.startswith("mechanical:topk") or raw.startswith("mechanical:"):
            kinds.add("topk")
    labels = []
    if "topk" in kinds:
        labels.append("等权 Top-K 再平衡")
    if "trim" in kinds:
        labels.append("超仓修剪")
    if "exit" in kinds:
        labels.append("退出")
    return " / ".join(labels) if labels else "机械再平衡"


async def list_decisions(*, account_id: str | None = None, days: int = 60) -> list[dict[str, Any]]:
    """Unified decision log for user / agent / mechanical accounts."""
    from datetime import timedelta

    from server.storage.models import AutoTradeLog

    aid = account_id or DEFAULT_ACCOUNT_ID
    day_span = max(1, min(365, int(days)))
    start = cn_trade_date() - timedelta(days=day_span)

    if aid == DEFAULT_ACCOUNT_ID:
        factory = get_session_factory()
        async with factory() as db:
            rows = (
                await db.execute(
                    select(AutoTradeLog)
                    .where(
                        AutoTradeLog.account_id == DEFAULT_ACCOUNT_ID,
                        AutoTradeLog.trade_date >= start,
                    )
                    .order_by(AutoTradeLog.trade_date.desc(), AutoTradeLog.created_at.desc())
                    .limit(200)
                )
            ).scalars().all()
            # fallback: logs without account filter historically
            if not rows:
                rows = (
                    await db.execute(
                        select(AutoTradeLog)
                        .where(AutoTradeLog.trade_date >= start)
                        .order_by(AutoTradeLog.trade_date.desc(), AutoTradeLog.created_at.desc())
                        .limit(200)
                    )
                ).scalars().all()
        items: list[dict[str, Any]] = []
        for r in rows:
            decision = r.decision if isinstance(r.decision, dict) else {}
            actions: list[dict[str, Any]] = []
            for e in r.executed or []:
                if not isinstance(e, dict):
                    continue
                actions.append(
                    {
                        "side": e.get("side"),
                        "symbol": e.get("symbol"),
                        "quantity": e.get("quantity"),
                        "price": e.get("price"),
                        "rationale": e.get("rationale") or "",
                        "note": e.get("note"),
                        "status": "executed",
                    }
                )
            for b in r.blocked or []:
                if not isinstance(b, dict):
                    continue
                actions.append(
                    {
                        "side": b.get("side"),
                        "symbol": b.get("symbol"),
                        "quantity": b.get("quantity"),
                        "price": None,
                        "rationale": b.get("rationale") or "",
                        "note": None,
                        "status": "blocked",
                        "block_code": b.get("code"),
                        "block_reason": b.get("reason"),
                    }
                )
            for h in r.holds or []:
                if not isinstance(h, dict):
                    continue
                actions.append(
                    {
                        "side": "hold",
                        "symbol": "",
                        "quantity": None,
                        "price": None,
                        "rationale": h.get("rationale") or "观望",
                        "note": None,
                        "status": "hold",
                    }
                )
            if not actions:
                for a in decision.get("actions") or []:
                    if not isinstance(a, dict):
                        continue
                    actions.append(
                        {
                            "side": a.get("side"),
                            "symbol": a.get("symbol"),
                            "quantity": a.get("quantity_pct"),
                            "price": None,
                            "rationale": a.get("rationale") or "",
                            "note": None,
                        }
                    )
            meta = r.meta if isinstance(r.meta, dict) else {}
            expert_meta = meta.get("expert_consult") if isinstance(meta.get("expert_consult"), dict) else {}
            risk_review = meta.get("risk_review") if isinstance(meta.get("risk_review"), dict) else {}
            if not risk_review and isinstance(decision.get("risk_review"), dict):
                risk_review = decision.get("risk_review")
            items.append(
                {
                    "date": r.trade_date.isoformat(),
                    "summary": decision.get("summary") or "自动交易决策",
                    "actions": actions,
                    "risk_review": risk_review,
                    "expert_summaries": expert_meta.get("summaries") if expert_meta else {},
                }
            )
        return items

    # user / mechanical: group trade_records by trade_date
    records = await list_orders(account_id=aid, days=day_span, limit=500)
    if aid == MECHANICAL_ACCOUNT_ID:
        records = [r for r in records if str(r.get("note") or "").startswith("mechanical:")]
    by_day: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        d = str(r.get("trade_date") or "")[:10]
        if not d:
            continue
        by_day.setdefault(d, []).append(r)

    out: list[dict[str, Any]] = []
    for d in sorted(by_day.keys(), reverse=True):
        day_recs = by_day[d]
        actions = []
        for r in day_recs:
            note = r.get("note")
            if aid == USER_ACCOUNT_ID:
                rationale = (note or "").strip() or "（未填理由）"
            else:
                rationale = note or ""
            actions.append(
                {
                    "side": r.get("side"),
                    "symbol": r.get("symbol"),
                    "quantity": r.get("quantity"),
                    "price": r.get("price"),
                    "rationale": rationale,
                    "note": note,
                }
            )
        if aid == MECHANICAL_ACCOUNT_ID:
            summary = _mechanical_day_summary([str(a.get("note") or "") for a in actions])
        else:
            summary = f"手工交易 {len(actions)} 笔"
        out.append({"date": d, "summary": summary, "actions": actions})
    return out


async def search_symbols(q: str, *, limit: int = 12) -> list[dict[str, Any]]:
    """Lightweight code/name search from snapshots + instrument registry."""
    from server.market import instrument_registry as ireg

    term = (q or "").strip()
    if not term:
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    digits = "".join(c for c in term if c.isdigit())
    factory = get_session_factory()
    async with factory() as db:
        if digits:
            rows = (
                await db.execute(
                    select(StockSnapshot)
                    .where(StockSnapshot.symbol.like(f"{digits}%"))
                    .order_by(StockSnapshot.symbol)
                    .limit(limit)
                )
            ).scalars().all()
            for r in rows:
                seen.add(r.symbol)
                out.append(
                    {
                        "symbol": r.symbol,
                        "name": r.name,
                        "last": r.latest,
                    }
                )
        if len(out) < limit and not term.isdigit():
            like = f"%{term}%"
            rows = (
                await db.execute(
                    select(StockSnapshot)
                    .where(StockSnapshot.name.ilike(like))
                    .order_by(StockSnapshot.symbol)
                    .limit(limit - len(out))
                )
            ).scalars().all()
            for r in rows:
                if r.symbol in seen:
                    continue
                seen.add(r.symbol)
                out.append({"symbol": r.symbol, "name": r.name, "last": r.latest})
    # registry fallback
    if len(out) < limit:
        ireg.ensure_bootstrap()
        with ireg._LOCK:  # noqa: SLF001
            stocks = dict(ireg._STATE.get("stocks") or {})
        for code, meta in stocks.items():
            if code in seen:
                continue
            name = str((meta or {}).get("name") or "")
            if digits and code.startswith(digits):
                out.append({"symbol": code, "name": name, "last": None})
                seen.add(code)
            elif term in name:
                out.append({"symbol": code, "name": name, "last": None})
                seen.add(code)
            if len(out) >= limit:
                break
    return out[:limit]
