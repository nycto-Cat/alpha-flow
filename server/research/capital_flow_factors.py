"""Capital-flow alt-factor compute (PG capital_flows, scope=stock).

Pure window math lives here for unit tests; loaders soft-fail to {}.
Source annotation: capital_flows.pg (coexists with sina.money_flow).
"""

from __future__ import annotations

import logging
import math
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select

from server.market.capital_flow import SCOPE_STOCK
from server.market.symbol_sources import normalize_symbol
from server.storage.db import get_session_factory
from server.storage.models import CapitalFlow, StockDaily

logger = logging.getLogger(__name__)

SOURCE = "capital_flows.pg"


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = 0.0
    dx2 = 0.0
    dy2 = 0.0
    for x, y in zip(xs, ys):
        dx = x - mx
        dy = y - my
        num += dx * dy
        dx2 += dx * dx
        dy2 += dy * dy
    den = math.sqrt(dx2 * dy2)
    if den < 1e-12:
        return None
    return num / den


def _aligned_dates(
    *series: dict[str, float | None],
) -> list[str]:
    keys = set(series[0].keys())
    for s in series[1:]:
        keys &= set(s.keys())
    return sorted(keys)


def resolve_flow_nets(
    *,
    main: dict[str, float | None],
    est: dict[str, float | None],
    net: dict[str, float],
    dates: list[str],
) -> list[float]:
    """Prefer main when all non-null on dates; else est/net fallback."""
    if dates and all(main.get(d) is not None for d in dates):
        return [float(main[d]) for d in dates]  # type: ignore[arg-type]
    out: list[float] = []
    for d in dates:
        e = est.get(d)
        if e is not None:
            out.append(float(e))
        else:
            out.append(float(net[d]))
    return out


def compute_flow_price_corr(
    change_pct: dict[str, float],
    main: dict[str, float | None],
    est: dict[str, float | None],
    net: dict[str, float],
    *,
    window: int,
) -> dict[str, float]:
    """Pearson(change_pct, net_inflow): more negative ⇒ more divergence; large positive ⇒ aligned."""
    dates = _aligned_dates(change_pct, net)
    if len(dates) < window:
        return {}
    out: dict[str, float] = {}
    for i in range(window - 1, len(dates)):
        seg = dates[i + 1 - window : i + 1]
        xs = [float(change_pct[d]) for d in seg]
        ys = resolve_flow_nets(main=main, est=est, net=net, dates=seg)
        corr = pearson(xs, ys)
        if corr is None:
            continue
        # 价涨资出 → corr<0 → 因子为负；背离加剧更负；正值大=价资同向健康
        out[seg[-1]] = float(corr)
    return out


def compute_net_inflow_ratio(
    net: dict[str, float],
    amount: dict[str, float],
    *,
    window: int,
) -> dict[str, float]:
    """sum(net_inflow) / sum(amount) over rolling window."""
    dates = _aligned_dates(net, amount)
    if len(dates) < window:
        return {}
    out: dict[str, float] = {}
    for i in range(window - 1, len(dates)):
        seg = dates[i + 1 - window : i + 1]
        net_sum = sum(float(net[d]) for d in seg)
        amt_sum = sum(float(amount[d]) for d in seg)
        if amt_sum <= 1e-9:
            continue
        out[seg[-1]] = net_sum / amt_sum
    return out


def compute_inflow_streak(
    net: dict[str, float],
    amount: dict[str, float],
    *,
    window: int,
) -> dict[str, float]:
    """Consecutive end-of-window inflow days × mean(net/amount) on those days."""
    dates = _aligned_dates(net, amount)
    if len(dates) < 1:
        return {}
    out: dict[str, float] = {}
    for i, d in enumerate(dates):
        lo = max(0, i + 1 - window)
        seg = dates[lo : i + 1]
        streak_days: list[str] = []
        for sd in reversed(seg):
            if float(net[sd]) > 0:
                streak_days.append(sd)
            else:
                break
        if not streak_days:
            out[d] = 0.0
            continue
        ratios = []
        for sd in streak_days:
            a = float(amount[sd])
            if a <= 1e-9:
                continue
            ratios.append(float(net[sd]) / a)
        if not ratios:
            out[d] = 0.0
            continue
        out[d] = float(len(streak_days)) * (sum(ratios) / len(ratios))
    return out


def compute_main_net_ratio(
    main: dict[str, float | None],
    amount: dict[str, float],
    *,
    window: int,
) -> dict[str, float]:
    """Rolling mean of main_net_inflow/amount; skip windows with any missing main."""
    # Only dates with real main + amount
    dates = sorted(
        d for d, m in main.items() if m is not None and amount.get(d) is not None and float(amount[d]) > 1e-9
    )
    if len(dates) < window:
        return {}
    out: dict[str, float] = {}
    # Require consecutive calendar positions in the real-main series of length window
    for i in range(window - 1, len(dates)):
        seg = dates[i + 1 - window : i + 1]
        # Ensure no gaps vs full amount calendar? Strict: use only contiguous real-main dates.
        ratios = [float(main[d]) / float(amount[d]) for d in seg]  # type: ignore[arg-type]
        out[seg[-1]] = sum(ratios) / window
    return out


def _bare(symbol: str) -> str:
    return normalize_symbol(symbol)


async def load_stock_flow_series(
    symbol: str,
    start: date,
    end: date,
) -> dict[str, Any]:
    """Load capital_flows(stock) + change_pct. Empty dicts when sparse."""
    bare = _bare(symbol)
    factory = get_session_factory()
    async with factory() as db:
        flow_rows = (
            await db.execute(
                select(CapitalFlow)
                .where(
                    CapitalFlow.scope == SCOPE_STOCK,
                    CapitalFlow.scope_key == bare,
                    CapitalFlow.trade_date >= start,
                    CapitalFlow.trade_date <= end,
                )
                .order_by(CapitalFlow.trade_date.asc())
            )
        ).scalars().all()
        daily_rows = (
            await db.execute(
                select(StockDaily.trade_date, StockDaily.change_pct, StockDaily.close)
                .where(
                    StockDaily.symbol == bare,
                    StockDaily.trade_date >= start,
                    StockDaily.trade_date <= end,
                )
                .order_by(StockDaily.trade_date.asc())
            )
        ).all()

    if not flow_rows:
        return {
            "net": {},
            "main": {},
            "est": {},
            "amount": {},
            "change_pct": {},
        }

    net: dict[str, float] = {}
    main: dict[str, float | None] = {}
    est: dict[str, float | None] = {}
    amount: dict[str, float] = {}
    for r in flow_rows:
        d = r.trade_date.isoformat()
        net[d] = float(r.net_inflow)
        main[d] = float(r.main_net_inflow) if r.main_net_inflow is not None else None
        est[d] = float(r.est_net_inflow) if r.est_net_inflow is not None else None
        if r.amount is not None and float(r.amount) > 0:
            amount[d] = float(r.amount)

    change_pct: dict[str, float] = {}
    closes: dict[str, float] = {}
    for td, chg, close in daily_rows:
        d = td.isoformat()
        if chg is not None and chg == chg:
            change_pct[d] = float(chg)
        if close is not None and float(close) > 0:
            closes[d] = float(close)
    # Fill missing change_pct from close-to-close when needed
    c_dates = sorted(closes.keys())
    for i in range(1, len(c_dates)):
        d = c_dates[i]
        if d in change_pct:
            continue
        prev = closes[c_dates[i - 1]]
        if prev > 0:
            change_pct[d] = (closes[d] / prev - 1.0) * 100.0

    return {
        "net": net,
        "main": main,
        "est": est,
        "amount": amount,
        "change_pct": change_pct,
    }


async def factor_series_for_family(
    family: str,
    window: int,
    symbol: str,
    start: date,
    end: date,
) -> dict[str, float]:
    """Compute one capital-flow family series; {} if window data insufficient."""
    pad = timedelta(days=window + 15)
    data = await load_stock_flow_series(symbol, start - pad, end)
    net = data["net"]
    if len(net) < window:
        return {}

    if family == "flow_price_corr":
        series = compute_flow_price_corr(
            data["change_pct"], data["main"], data["est"], net, window=window
        )
    elif family == "net_inflow_ratio":
        if len(data["amount"]) < window:
            return {}
        series = compute_net_inflow_ratio(net, data["amount"], window=window)
    elif family == "inflow_streak":
        if len(data["amount"]) < 1:
            return {}
        series = compute_inflow_streak(net, data["amount"], window=window)
    elif family == "main_net_ratio":
        real_n = sum(1 for v in data["main"].values() if v is not None)
        if real_n < window:
            return {}
        series = compute_main_net_ratio(data["main"], data["amount"], window=window)
    else:
        return {}

    return {d: v for d, v in series.items() if start.isoformat() <= d <= end.isoformat()}
