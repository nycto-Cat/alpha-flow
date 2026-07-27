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


def _series_from_loaded(
    family: str,
    window: int,
    data: dict[str, Any],
    *,
    start: date,
    end: date,
) -> dict[str, float]:
    net = data.get("net") or {}
    if family == "flow_price_corr":
        series = compute_flow_price_corr(
            data.get("change_pct") or {},
            data.get("main") or {},
            data.get("est") or {},
            net,
            window=window,
        )
    elif family == "net_inflow_ratio":
        series = compute_net_inflow_ratio(net, data.get("amount") or {}, window=window)
    elif family == "inflow_streak":
        series = compute_inflow_streak(net, data.get("amount") or {}, window=window)
    elif family == "main_net_ratio":
        series = compute_main_net_ratio(data.get("main") or {}, data.get("amount") or {}, window=window)
    else:
        return {}
    return {d: v for d, v in series.items() if start.isoformat() <= d <= end.isoformat()}


def bulk_load_stock_flow_universe(
    symbols: list[str],
    start: date,
    end: date,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Bulk PG load for many stocks. Returns (by_symbol series, meta with estimate_share).

    Sync path for walk-forward replay (avoids per-symbol round-trips).
    """
    from server.storage.db_sync import sync_session

    bares = sorted({_bare(s) for s in symbols if _bare(s)})
    if not bares:
        return {}, {"estimate_share": None, "n_flow_rows": 0, "n_estimate_rows": 0}

    pad_start = start - timedelta(days=40)
    by_sym: dict[str, dict[str, Any]] = {
        b: {"net": {}, "main": {}, "est": {}, "amount": {}, "change_pct": {}, "methods": {}}
        for b in bares
    }
    n_est = 0
    n_flow = 0
    with sync_session() as db:
        flow_rows = (
            db.execute(
                select(CapitalFlow).where(
                    CapitalFlow.scope == SCOPE_STOCK,
                    CapitalFlow.scope_key.in_(bares),
                    CapitalFlow.trade_date >= pad_start,
                    CapitalFlow.trade_date <= end,
                )
            )
        ).scalars().all()
        for r in flow_rows:
            bare = str(r.scope_key)
            bucket = by_sym.get(bare)
            if not bucket:
                continue
            d = r.trade_date.isoformat()
            bucket["net"][d] = float(r.net_inflow)
            bucket["main"][d] = float(r.main_net_inflow) if r.main_net_inflow is not None else None
            bucket["est"][d] = float(r.est_net_inflow) if r.est_net_inflow is not None else None
            if r.amount is not None and float(r.amount) > 0:
                bucket["amount"][d] = float(r.amount)
            method = str(r.method or "")
            bucket["methods"][d] = method
            n_flow += 1
            if "estimate" in method.lower() or method.lower().startswith("est"):
                n_est += 1

        daily_rows = (
            db.execute(
                select(
                    StockDaily.symbol,
                    StockDaily.trade_date,
                    StockDaily.change_pct,
                    StockDaily.close,
                ).where(
                    StockDaily.symbol.in_(bares),
                    StockDaily.trade_date >= pad_start,
                    StockDaily.trade_date <= end,
                )
            )
        ).all()
        closes_by: dict[str, dict[str, float]] = {b: {} for b in bares}
        for sym, td, chg, close in daily_rows:
            bare = str(sym)
            bucket = by_sym.get(bare)
            if not bucket:
                continue
            d = td.isoformat()
            if chg is not None and chg == chg:
                bucket["change_pct"][d] = float(chg)
            if close is not None and float(close) > 0:
                closes_by.setdefault(bare, {})[d] = float(close)

    for bare, closes in closes_by.items():
        bucket = by_sym[bare]
        c_dates = sorted(closes.keys())
        for i in range(1, len(c_dates)):
            d = c_dates[i]
            if d in bucket["change_pct"]:
                continue
            prev = closes[c_dates[i - 1]]
            if prev > 0:
                bucket["change_pct"][d] = (closes[d] / prev - 1.0) * 100.0

    meta = {
        "n_flow_rows": n_flow,
        "n_estimate_rows": n_est,
        "estimate_share": (round(n_est / n_flow, 4) if n_flow else None),
        "n_symbols": len(bares),
    }
    return by_sym, meta


def compute_cf_panels_for_specs(
    specs: list[dict[str, Any]],
    *,
    start: date,
    end: date,
    universe: str = "CSI300",
    max_instruments: int = 320,
) -> tuple[dict[str, dict[str, dict[str, float]]], dict[str, Any]]:
    """specs: [{id, family, window}]. Returns fid→{date→{sym→val}}, meta."""
    from server.core.tools import run_tool
    from server.research.composite import _to_a_code

    uni = (universe or "CSI300").lower()
    try:
        tr = run_tool("list_instruments", {"market": uni})
        raw = list((tr.data or {}).get("instruments") or [])[:max_instruments]
    except Exception:  # noqa: BLE001
        raw = []
    symbols = [_to_a_code(str(x)) for x in raw]
    symbols = [s for s in symbols if s]
    if not symbols:
        # Fallback: symbols present in capital_flows for range
        from server.storage.db_sync import sync_session

        with sync_session() as db:
            rows = (
                db.execute(
                    select(CapitalFlow.scope_key)
                    .where(
                        CapitalFlow.scope == SCOPE_STOCK,
                        CapitalFlow.trade_date >= start - timedelta(days=5),
                        CapitalFlow.trade_date <= end,
                    )
                    .distinct()
                    .limit(max_instruments)
                )
            ).all()
            symbols = [str(r[0]) for r in rows if r and r[0]]

    by_sym, load_meta = bulk_load_stock_flow_universe(symbols, start, end)
    out: dict[str, dict[str, dict[str, float]]] = {}
    for spec in specs:
        fid = str(spec["id"])
        fam = str(spec["family"])
        window = int(spec["window"])
        by_date: dict[str, dict[str, float]] = {}
        for bare, data in by_sym.items():
            series = _series_from_loaded(fam, window, data, start=start, end=end)
            for d, val in series.items():
                by_date.setdefault(d, {})[bare] = float(val)
        out[fid] = by_date
        logger.info(
            "cf panel %s fam=%s win=%s dates=%s",
            fid[:8],
            fam,
            window,
            len(by_date),
        )
    meta = {
        **load_meta,
        "cf_factor_ids": [str(s["id"]) for s in specs],
        "cf_families": sorted({str(s["family"]) for s in specs}),
    }
    return out, meta
