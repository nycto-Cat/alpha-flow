"""Code-level hard gates for auto trading — never rely on prompt soft constraints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from server.market.quote_fields import calc_limit_prices, is_st_name
from server.market.symbol_sources import normalize_symbol
from server.trading.engine import LOT_SIZE

POOL_OVERRIDE_MIN_RATIONALE = 200
MIN_RATIONALE_LEN = 50


@dataclass
class ProposedOrder:
    symbol: str
    side: str  # buy | sell | hold
    quantity: float = 0.0
    quantity_pct: float | None = None
    rationale: str = ""
    price: float | None = None
    forced: bool = False
    source: str = "llm"  # llm | stop_loss | take_profit
    pool_override: bool = False
    qty_pct_clamped: bool = False
    original_quantity_pct: float | None = None


@dataclass
class GuardVerdict:
    ok: bool
    code: str = ""
    message: str = ""
    order: ProposedOrder | None = None


@dataclass
class GuardContext:
    """Snapshot of account / positions / quotes for one evaluation pass."""

    cash: float
    total_assets: float
    max_positions: int
    max_position_pct: float
    max_daily_orders: int
    today_order_count: int
    positions: dict[str, dict[str, Any]] = field(default_factory=dict)
    # symbol -> {name, last, prev_close, change_pct, volume, suspended}
    quotes: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_buys: set[str] = field(default_factory=set)
    pending_sells: set[str] = field(default_factory=set)
    orders_accepted: int = 0
    candidate_pool: set[str] = field(default_factory=set)
    pool_override_min_rationale: int = POOL_OVERRIDE_MIN_RATIONALE


def _lot_floor(shares: float) -> int:
    q = int(shares // LOT_SIZE) * LOT_SIZE
    return max(0, q)


def is_limit_up(symbol: str, quote: dict[str, Any]) -> bool:
    last = quote.get("last")
    prev = quote.get("prev_close")
    name = quote.get("name")
    if last is None:
        return False
    up, _ = calc_limit_prices(float(prev) if prev else None, symbol, name)
    if up is not None and abs(float(last) - float(up)) <= 0.011:
        return True
    chg = quote.get("change_pct")
    if chg is not None:
        pct = limit_pct_for(symbol, name)
        if float(chg) >= pct * 100 - 0.15:
            return True
    return False


def is_limit_down(symbol: str, quote: dict[str, Any]) -> bool:
    last = quote.get("last")
    prev = quote.get("prev_close")
    name = quote.get("name")
    if last is None:
        return False
    _, down = calc_limit_prices(float(prev) if prev else None, symbol, name)
    if down is not None and abs(float(last) - float(down)) <= 0.011:
        return True
    chg = quote.get("change_pct")
    if chg is not None:
        pct = limit_pct_for(symbol, name)
        if float(chg) <= -(pct * 100) + 0.15:
            return True
    return False


def limit_pct_for(symbol: str, name: str | None) -> float:
    from server.market.quote_fields import limit_pct

    return float(limit_pct(symbol, name))


def guard_order(order: ProposedOrder, ctx: GuardContext) -> GuardVerdict:
    """Validate one proposed order against hard rules. Does not mutate account."""
    side = (order.side or "").strip().lower()
    if side == "hold":
        if not (order.rationale or "").strip():
            return GuardVerdict(False, "empty_rationale", "hold 必须填写理由")
        return GuardVerdict(True, "hold", "hold", order)

    if side not in {"buy", "sell"}:
        return GuardVerdict(False, "invalid_side", f"非法方向：{order.side}")

    if not (order.rationale or "").strip() and not order.forced:
        return GuardVerdict(False, "empty_rationale", "决策 rationale 为空，拒绝执行")

    if not order.forced and side in {"buy", "sell"}:
        rationale_len = len((order.rationale or "").strip())
        if rationale_len < MIN_RATIONALE_LEN:
            return GuardVerdict(
                False,
                "rationale_too_short",
                f"理由过短（{rationale_len}字<{MIN_RATIONALE_LEN}），决策依据不足，拒绝执行",
            )

    code = normalize_symbol(order.symbol)
    if not code or len(code) != 6:
        return GuardVerdict(False, "bad_symbol", f"无效代码：{order.symbol}")

    # Candidate pool: LLM buys must be in pool unless valid pool_override
    if not order.forced and side == "buy" and ctx.candidate_pool:
        in_pool = code in ctx.candidate_pool
        if not in_pool:
            rationale = (order.rationale or "").strip()
            min_len = int(ctx.pool_override_min_rationale or POOL_OVERRIDE_MIN_RATIONALE)
            override_ok = bool(order.pool_override) and len(rationale) > min_len
            if not override_ok:
                return GuardVerdict(
                    False,
                    "outside_pool",
                    f"{code} 不在候选池；池外买入需 pool_override=true 且 rationale>{min_len}字",
                )

    q = ctx.quotes.get(code) or {}
    name = str(q.get("name") or "")
    price = float(order.price) if order.price and order.price > 0 else float(q.get("last") or 0)
    if price <= 0:
        return GuardVerdict(False, "no_price", f"{code} 无有效价格")

    if q.get("suspended"):
        return GuardVerdict(False, "suspended", f"{code} 停牌，禁止交易")

    if side == "buy" and is_st_name(name):
        return GuardVerdict(False, "st_banned", f"{code}（{name}）为 ST，禁止买入")

    if side == "buy" and is_limit_up(code, q):
        return GuardVerdict(False, "limit_up", f"{code} 涨停，禁止买入")

    if side == "sell" and is_limit_down(code, q):
        return GuardVerdict(False, "limit_down", f"{code} 跌停，禁止卖出")

    if int(ctx.max_daily_orders) > 0 and ctx.today_order_count + ctx.orders_accepted >= int(
        ctx.max_daily_orders
    ):
        return GuardVerdict(False, "daily_order_cap", f"已达日订单上限 {ctx.max_daily_orders}")

    qty = float(order.quantity or 0)
    if qty <= 0:
        return GuardVerdict(False, "zero_qty", "数量为 0")
    if int(qty) % LOT_SIZE != 0:
        return GuardVerdict(False, "lot_size", f"数量须为 {LOT_SIZE} 整数倍")

    pos = ctx.positions.get(code) or {}
    held = float(pos.get("quantity") or 0)
    sellable = float(pos.get("sellable") if pos.get("sellable") is not None else held)

    if side == "buy":
        open_syms = {s for s, p in ctx.positions.items() if float(p.get("quantity") or 0) > 0}
        open_syms |= ctx.pending_buys
        open_syms -= ctx.pending_sells
        if code not in open_syms and len(open_syms) >= int(ctx.max_positions):
            return GuardVerdict(
                False,
                "max_positions",
                f"持仓数将超过上限 {ctx.max_positions}",
            )
        notional = qty * price
        assets = max(float(ctx.total_assets), 1.0)
        existing_mv = held * price
        weight = (existing_mv + notional) / assets * 100.0
        if weight > float(ctx.max_position_pct) + 1e-6:
            return GuardVerdict(
                False,
                "max_position_pct",
                f"单票仓位将达 {weight:.1f}% > 上限 {ctx.max_position_pct}%",
            )
        from server.trading.engine import buy_cash_needed

        need = buy_cash_needed(price, qty)["total_debit"]
        if need > float(ctx.cash) + 1e-6:
            return GuardVerdict(False, "insufficient_cash", f"现金不足（需 {need:.2f}）")

    else:
        if held <= 0:
            return GuardVerdict(False, "no_position", f"{code} 无持仓")
        if qty > sellable + 1e-6:
            return GuardVerdict(
                False,
                "t1_locked",
                f"可卖 {sellable:.0f} < 请求 {qty:.0f}（T+1）",
            )

    used_override = bool(order.pool_override) and code not in ctx.candidate_pool and side == "buy"
    out = ProposedOrder(
        symbol=code,
        side=side,
        quantity=qty,
        quantity_pct=order.quantity_pct,
        rationale=order.rationale,
        price=price,
        forced=order.forced,
        source=order.source,
        pool_override=used_override,
        qty_pct_clamped=order.qty_pct_clamped,
        original_quantity_pct=order.original_quantity_pct,
    )
    return GuardVerdict(True, "ok", "通过", out)


def forced_stop_orders(
    ctx: GuardContext,
    *,
    stop_loss_pct: float,
    take_profit_pct: float | None = None,
) -> list[ProposedOrder]:
    """Generate forced sells for stop-loss / take-profit breaches."""
    out: list[ProposedOrder] = []
    for code, pos in ctx.positions.items():
        qty = float(pos.get("sellable") if pos.get("sellable") is not None else pos.get("quantity") or 0)
        qty = _lot_floor(qty)
        if qty <= 0:
            continue
        cost = float(pos.get("cost") or 0)
        last = float((ctx.quotes.get(code) or {}).get("last") or pos.get("last") or 0)
        if cost <= 0 or last <= 0:
            continue
        pnl_pct = (last - cost) / cost * 100.0
        if pnl_pct <= float(stop_loss_pct):
            out.append(
                ProposedOrder(
                    symbol=code,
                    side="sell",
                    quantity=qty,
                    rationale=f"触发止损：浮亏 {pnl_pct:.2f}% ≤ {stop_loss_pct}%",
                    price=last,
                    forced=True,
                    source="stop_loss",
                )
            )
        elif take_profit_pct is not None and pnl_pct >= float(take_profit_pct):
            out.append(
                ProposedOrder(
                    symbol=code,
                    side="sell",
                    quantity=qty,
                    rationale=f"触发止盈：浮盈 {pnl_pct:.2f}% ≥ {take_profit_pct}%",
                    price=last,
                    forced=True,
                    source="take_profit",
                )
            )
    return out


def apply_verdict_to_ctx(verdict: GuardVerdict, ctx: GuardContext) -> None:
    if not verdict.ok or verdict.order is None:
        return
    o = verdict.order
    if o.side == "hold":
        return
    ctx.orders_accepted += 1
    if o.side == "buy":
        ctx.pending_buys.add(o.symbol)
        from server.trading.engine import buy_cash_needed

        debit = buy_cash_needed(float(o.price or 0), float(o.quantity))["total_debit"]
        ctx.cash = max(0.0, ctx.cash - debit)
    elif o.side == "sell":
        ctx.pending_sells.add(o.symbol)
