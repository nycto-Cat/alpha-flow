"""A-share trading fee assumptions + position P&L (gross / net / break-even).

Aligned with backtest_engine COST_ASSUMPTIONS:
  佣金万 2.5（最低 5 元）+ 印花税 0.05%（仅卖出）。

``cost`` on working_positions is treated as **买入价** (raw fill).
摊薄成本 embeds buy-side commission into per-share basis.
"""

from __future__ import annotations

from typing import Any

# Keep in sync with server.plugins.backtest_engine
COMMISSION_RATE = 0.00025  # 万 2.5
COMMISSION_MIN = 5.0
STAMP_TAX_SELL = 0.0005  # 0.05% sell only

FEE_LABEL_ZH = "佣金万2.5（最低5元）+ 印花税0.05%（卖出）"


def commission_for_notional(notional: float) -> float:
    """Per-side commission with floor."""
    n = abs(float(notional or 0.0))
    return max(n * COMMISSION_RATE, COMMISSION_MIN) if n > 0 else 0.0


def buy_commission(buy_price: float, quantity: float) -> float:
    return commission_for_notional(float(buy_price) * float(quantity))


def sell_fees(sell_price: float, quantity: float) -> dict[str, float]:
    """Estimated sell-side fees at ``sell_price``."""
    notional = float(sell_price) * float(quantity)
    commission = commission_for_notional(notional)
    stamp = abs(notional) * STAMP_TAX_SELL
    return {
        "commission": round(commission, 4),
        "stamp_tax": round(stamp, 4),
        "total": round(commission + stamp, 4),
        "notional": round(notional, 4),
    }


def diluted_cost(buy_price: float, quantity: float) -> float:
    """摊薄成本 = (买入金额 + 买入佣金) / 数量."""
    qty = float(quantity)
    if qty <= 0:
        return float(buy_price)
    bp = float(buy_price)
    total = bp * qty + buy_commission(bp, qty)
    return total / qty


def break_even_sell_price(buy_price: float, quantity: float) -> float:
    """最低卖出价：卖出净额覆盖买入本金+买入佣金（双边费用）。"""
    qty = float(quantity)
    bp = float(buy_price)
    if qty <= 0:
        return bp
    cost_basis = bp * qty + buy_commission(bp, qty)

    # Floor-commission solution: P*q - min - P*q*stamp = cost_basis
    p_floor = (cost_basis + COMMISSION_MIN) / (qty * (1.0 - STAMP_TAX_SELL))
    # Proportional-commission solution
    p_prop = cost_basis / (qty * (1.0 - COMMISSION_RATE - STAMP_TAX_SELL))

    if p_floor * qty * COMMISSION_RATE <= COMMISSION_MIN + 1e-12:
        return round(p_floor, 4)
    return round(p_prop, 4)


def position_metrics(
    *,
    buy_price: float,
    quantity: float,
    last: float | None = None,
) -> dict[str, Any]:
    """Cost dual-column + optional float P&L dual-column + sell estimate."""
    bp = float(buy_price)
    qty = float(quantity)
    buy_fee = buy_commission(bp, qty)
    diluted = diluted_cost(bp, qty)
    be = break_even_sell_price(bp, qty)
    # Sell estimate at current last (or at break-even if no quote)
    ref = float(last) if last is not None and last > 0 else be
    sell = sell_fees(ref, qty)

    out: dict[str, Any] = {
        "buy_price": round(bp, 4),
        "diluted_cost": round(diluted, 4),
        "buy_commission": round(buy_fee, 4),
        "break_even_sell": round(be, 4),
        "sell_estimate": {
            "at_price": round(ref, 4),
            "commission": sell["commission"],
            "stamp_tax": sell["stamp_tax"],
            "total": sell["total"],
        },
        "fee_label": FEE_LABEL_ZH,
        "gross_pnl": None,
        "net_pnl": None,
        "gross_positive_net_negative": False,
    }
    if last is not None and qty != 0:
        last_f = float(last)
        gross = (last_f - bp) * qty
        net = (last_f - diluted) * qty
        out["gross_pnl"] = round(gross, 4)
        out["net_pnl"] = round(net, 4)
        out["gross_positive_net_negative"] = bool(gross > 0 and net < 0)
        # Refresh sell estimate at last
        sell_at_last = sell_fees(last_f, qty)
        out["sell_estimate"] = {
            "at_price": round(last_f, 4),
            "commission": sell_at_last["commission"],
            "stamp_tax": sell_at_last["stamp_tax"],
            "total": sell_at_last["total"],
        }
    return out


def enrich_position_row(row: dict[str, Any], *, last: float | None = None) -> dict[str, Any]:
    """Attach fee/P&L metrics. ``row['cost']`` is buy price."""
    metrics = position_metrics(
        buy_price=float(row.get("cost") or 0),
        quantity=float(row.get("quantity") or 0),
        last=last,
    )
    return {**row, "buy_price": metrics["buy_price"], **{"pnl": metrics}}
