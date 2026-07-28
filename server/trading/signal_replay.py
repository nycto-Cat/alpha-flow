"""Signal-layer historical replay: as-of candidate pool + equal-weight mechanical sim (no LLM)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select

from server.market.capital_flow import rank_flow
from server.market.symbol_sources import normalize_symbol
from server.research.composite import rank_by_composite
from server.research.flow_divergence import scan_flow_divergence
from server.research.prediction_replay import trading_days_between
from server.storage.db import get_session_factory
from server.storage.models import SignalReplayDaily, SignalReplayRun, StockDaily
from server.trading.candidate_pool import build_candidate_pool
from server.trading.engine import (
    HS300_SYMBOL,
    LOT_SIZE,
    buy_cash_needed,
    sell_cash_proceeds,
)

logger = logging.getLogger(__name__)

MAX_RANGE_DAYS = 365 * 3
FLOW_WINDOW_DAYS = 5
COMPOSITE_TOP_N = 20
FLOW_TOP_N = 20


@dataclass
class SimPosition:
    quantity: int = 0
    cost: float = 0.0
    buys_on_date: dict[str, int] = field(default_factory=dict)


@dataclass
class SimPortfolio:
    cash: float
    positions: dict[str, SimPosition] = field(default_factory=dict)


def _lot_floor(shares: float) -> int:
    return max(0, int(shares // LOT_SIZE) * LOT_SIZE)


def _flow_window_start(calendar: list[date], t: date, n: int = FLOW_WINDOW_DAYS) -> date:
    eligible = [d for d in calendar if d <= t]
    if not eligible:
        return t
    idx = max(0, len(eligible) - n)
    return eligible[idx]


async def build_market_bundle_asof(
    t: date,
    *,
    universe: str,
    calendar: list[date],
) -> dict[str, Any]:
    """Point-in-time bundle for candidate pool (PIT flow/divergence/composite)."""
    t_str = t.isoformat()
    composite = rank_by_composite(
        date_s=t_str,
        as_of=t,
        top_n=COMPOSITE_TOP_N,
        universe=universe,
    )
    ws = _flow_window_start(calendar, t, FLOW_WINDOW_DAYS)
    flow = await rank_flow(
        scope="stock",
        start=ws.isoformat(),
        end=t.isoformat(),
        top_n=FLOW_TOP_N,
    )
    div = await scan_flow_divergence(trade_date=t, days=FLOW_WINDOW_DAYS, top_n=FLOW_TOP_N)
    return {
        "rank_by_composite": {"data": composite},
        "capital_flow_rank": {"data": flow},
        "flow_divergence": {"data": div},
    }


async def _load_closes(symbols: set[str], dates: set[date]) -> dict[str, dict[str, float]]:
    if not symbols or not dates:
        return {}
    factory = get_session_factory()
    out: dict[str, dict[str, float]] = {}
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockDaily.symbol, StockDaily.trade_date, StockDaily.close).where(
                    StockDaily.symbol.in_(sorted(symbols)),
                    StockDaily.trade_date.in_(sorted(dates)),
                    StockDaily.close.isnot(None),
                )
            )
        ).all()
    for sym, td, close in rows:
        code = normalize_symbol(sym)
        if close is None:
            continue
        out.setdefault(code, {})[td.isoformat()] = float(close)
    return out


def _resolve_close(
    sym: str,
    t: date,
    cache: dict[str, dict[str, float]],
    last_close: dict[str, float],
) -> float | None:
    px = (cache.get(sym) or {}).get(t.isoformat())
    if px is not None and px > 0:
        last_close[sym] = px
        return px
    return last_close.get(sym)


def _portfolio_equity(
    portfolio: SimPortfolio,
    prices: dict[str, float],
    last_close: dict[str, float],
) -> float:
    mv = 0.0
    for sym, pos in portfolio.positions.items():
        if pos.quantity <= 0:
            continue
        px = prices.get(sym)
        if px is None or px <= 0:
            px = last_close.get(sym) or 0.0
        mv += pos.quantity * px
    return portfolio.cash + mv


def _sellable(pos: SimPosition, t: date) -> int:
    bought = pos.buys_on_date.get(t.isoformat(), 0)
    return max(0, pos.quantity - bought)


def simulate_rebalance(
    portfolio: SimPortfolio,
    *,
    targets: list[str],
    prices: dict[str, float],
    trade_date: date,
    top_k: int,
    max_position_pct: float,
) -> tuple[SimPortfolio, list[dict[str, Any]], float]:
    """Mechanical equal-weight rebalance at trade_date close prices."""
    trades: list[dict[str, Any]] = []
    sell_amount = 0.0
    k = max(1, int(top_k))
    target_list = [normalize_symbol(s) for s in targets[:k] if s]
    target_set = set(target_list)

    equity = _portfolio_equity(portfolio, prices, {})
    if equity <= 0:
        return portfolio, trades, sell_amount

    weight = min(1.0 / k, float(max_position_pct) / 100.0)
    target_mv = equity * weight

    # 1) Exit non-targets
    for sym, pos in list(portfolio.positions.items()):
        if sym in target_set or pos.quantity <= 0:
            continue
        qty = _lot_floor(_sellable(pos, trade_date))
        if qty <= 0:
            continue
        price = prices.get(sym)
        if price is None or price <= 0:
            continue
        proceeds = sell_cash_proceeds(price, qty)
        portfolio.cash += float(proceeds["total_credit"])
        sell_amount += float(proceeds["amount"])
        pos.quantity -= qty
        if pos.quantity <= 0:
            portfolio.positions.pop(sym, None)
        trades.append(
            {
                "side": "sell",
                "symbol": sym,
                "quantity": qty,
                "price": price,
                "amount": proceeds["amount"],
                "fee": round(float(proceeds["commission"]) + float(proceeds["tax"]), 4),
            }
        )

    equity = _portfolio_equity(portfolio, prices, {})
    target_mv = equity * weight

    # 2) Buy / top-up targets
    for sym in target_list:
        price = prices.get(sym)
        if price is None or price <= 0:
            continue
        pos = portfolio.positions.setdefault(sym, SimPosition())
        held = pos.quantity
        current_mv = held * price
        need_mv = target_mv - current_mv
        if need_mv < price * LOT_SIZE:
            continue
        budget = min(need_mv, portfolio.cash * 0.98)
        qty = _lot_floor(budget / price)
        if qty <= 0:
            continue
        need = buy_cash_needed(price, qty)
        if need["total_debit"] > portfolio.cash + 1e-6:
            qty = _lot_floor(portfolio.cash * 0.98 / (price * (1 + 0.00025)))
            if qty <= 0:
                continue
            need = buy_cash_needed(price, qty)
            if need["total_debit"] > portfolio.cash + 1e-6:
                continue
        portfolio.cash -= float(need["total_debit"])
        prev_qty = pos.quantity
        pos.quantity += qty
        if prev_qty + qty > 0:
            pos.cost = (pos.cost * prev_qty + price * qty) / (prev_qty + qty)
        day_key = trade_date.isoformat()
        pos.buys_on_date[day_key] = pos.buys_on_date.get(day_key, 0) + qty
        trades.append(
            {
                "side": "buy",
                "symbol": sym,
                "quantity": qty,
                "price": price,
                "amount": need["amount"],
                "fee": need["commission"],
            }
        )

    # 3) Trim overweight
    equity = _portfolio_equity(portfolio, prices, {})
    target_mv = equity * weight
    for sym in target_list:
        pos = portfolio.positions.get(sym)
        if not pos or pos.quantity <= 0:
            continue
        price = prices.get(sym)
        if price is None or price <= 0:
            continue
        current_mv = pos.quantity * price
        excess = current_mv - target_mv
        if excess < price * LOT_SIZE:
            continue
        qty = _lot_floor(min(_sellable(pos, trade_date), excess / price))
        if qty <= 0:
            continue
        proceeds = sell_cash_proceeds(price, qty)
        portfolio.cash += float(proceeds["total_credit"])
        sell_amount += float(proceeds["amount"])
        pos.quantity -= qty
        trades.append(
            {
                "side": "sell",
                "symbol": sym,
                "quantity": qty,
                "price": price,
                "amount": proceeds["amount"],
                "fee": round(float(proceeds["commission"]) + float(proceeds["tax"]), 4),
                "source": "trim",
            }
        )
        if pos.quantity <= 0:
            portfolio.positions.pop(sym, None)

    return portfolio, trades, sell_amount


def summarize_replay(
    daily: list[dict[str, Any]],
    *,
    initial_cash: float,
    bench_daily: list[dict[str, Any]],
) -> dict[str, Any]:
    if not daily:
        return {
            "annual_return": 0.0,
            "sharpe": 0.0,
            "max_drawdown": 0.0,
            "cumulative_return": 0.0,
            "win_rate": 0.0,
            "turnover": 0.0,
            "excess_cumulative": 0.0,
            "bench_cumulative_return": 0.0,
            "n_days": 0,
        }

    equities = [float(d["equity"]) for d in daily]
    rets: list[float] = []
    for i in range(1, len(equities)):
        prev, cur = equities[i - 1], equities[i]
        rets.append((cur - prev) / prev if prev > 0 else 0.0)

    bench_eq = [float(b["equity"]) for b in bench_daily] if bench_daily else []
    bench_rets: list[float] = []
    for i in range(1, len(bench_eq)):
        prev, cur = bench_eq[i - 1], bench_eq[i]
        bench_rets.append((cur - prev) / prev if prev > 0 else 0.0)

    n = len(rets)
    mean = sum(rets) / n if n else 0.0
    var = sum((r - mean) ** 2 for r in rets) / n if n else 0.0
    std = math.sqrt(var)
    sharpe = (mean / std * math.sqrt(252)) if std > 1e-12 else 0.0

    peak = equities[0]
    max_dd = 0.0
    for eq in equities:
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak)

    total_ret = equities[-1] / initial_cash - 1.0 if initial_cash > 0 else 0.0
    years = n / 252.0 if n else 0.0
    annual = ((1.0 + total_ret) ** (1.0 / years) - 1.0) if years > 0 and total_ret > -1 else total_ret

    bench_total = bench_eq[-1] / bench_eq[0] - 1.0 if len(bench_eq) >= 2 and bench_eq[0] > 0 else 0.0
    excess_cum = total_ret - bench_total
    win_rate = sum(1 for r in rets if r > 0) / n if n else 0.0

    sell_total = sum(float(d.get("sell_amount") or 0) for d in daily)
    avg_eq = sum(equities) / len(equities) if equities else 1.0
    turnover = sell_total / avg_eq if avg_eq > 0 else 0.0

    return {
        "annual_return": round(float(annual), 6),
        "sharpe": round(float(sharpe), 6),
        "max_drawdown": round(float(max_dd), 6),
        "cumulative_return": round(float(total_ret), 6),
        "win_rate": round(float(win_rate), 6),
        "turnover": round(float(turnover), 6),
        "excess_cumulative": round(float(excess_cum), 6),
        "bench_cumulative_return": round(float(bench_total), 6),
        "n_days": len(daily),
    }


async def run_signal_replay(
    *,
    start: date,
    end: date,
    top_k: int = 4,
    max_position_pct: float = 40.0,
    initial_cash: float = 10000.0,
    universe: str = "CSI300",
    run_id: str | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    if end < start:
        raise ValueError("end before start")
    if (end - start).days > MAX_RANGE_DAYS:
        raise ValueError(f"range exceeds {MAX_RANGE_DAYS} days")

    calendar = trading_days_between(start, end)
    if not calendar:
        raise ValueError("no trading days in range")

    portfolio = SimPortfolio(cash=float(initial_cash))
    last_close: dict[str, float] = {}
    close_cache: dict[str, dict[str, float]] = {}
    daily_rows: list[dict[str, Any]] = []
    bench_rows: list[dict[str, Any]] = []

    bench_symbol = normalize_symbol(HS300_SYMBOL)
    bench_base: float | None = None

    for t in calendar:
        needed = {bench_symbol} | set(portfolio.positions.keys())
        bundle = await build_market_bundle_asof(t, universe=universe, calendar=calendar)
        pool = build_candidate_pool(bundle)
        pool_symbols = [normalize_symbol(s) for s in (pool.get("symbols") or [])]
        needed |= set(pool_symbols[: max(1, int(top_k))])

        day_closes = await _load_closes(needed, {t})
        for sym, by_d in day_closes.items():
            close_cache.setdefault(sym, {}).update(by_d)

        prices: dict[str, float] = {}
        for sym in needed:
            px = _resolve_close(sym, t, close_cache, last_close)
            if px is not None and px > 0:
                prices[sym] = px

        targets = pool_symbols
        portfolio, trades, sell_amount = simulate_rebalance(
            portfolio,
            targets=targets,
            prices=prices,
            trade_date=t,
            top_k=top_k,
            max_position_pct=max_position_pct,
        )

        equity = _portfolio_equity(portfolio, prices, last_close)
        positions_out = []
        for sym, pos in portfolio.positions.items():
            if pos.quantity <= 0:
                continue
            close_px = _resolve_close(sym, t, close_cache, last_close)
            positions_out.append(
                {
                    "symbol": sym,
                    "quantity": pos.quantity,
                    "cost": round(pos.cost, 4),
                    "close": close_px,
                }
            )

        daily_rows.append(
            {
                "trade_date": t.isoformat(),
                "equity": round(equity, 4),
                "cash": round(portfolio.cash, 4),
                "positions": positions_out,
                "trades": trades,
                "pool": pool_symbols,
                "sell_amount": round(sell_amount, 4),
            }
        )

        bpx = prices.get(bench_symbol) or _resolve_close(bench_symbol, t, close_cache, last_close)
        if bpx is not None and bpx > 0:
            if bench_base is None:
                bench_base = bpx
            bench_eq = initial_cash * (bpx / bench_base) if bench_base else initial_cash
            bench_rows.append({"trade_date": t.isoformat(), "equity": round(bench_eq, 4), "close": bpx})

    summary = summarize_replay(daily_rows, initial_cash=initial_cash, bench_daily=bench_rows)
    rid = run_id or uuid4().hex
    result = {
        "id": rid,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "params": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "top_k": int(top_k),
            "max_position_pct": float(max_position_pct),
            "initial_cash": float(initial_cash),
            "universe": universe,
        },
        "status": "done",
        "summary": summary,
        "daily": daily_rows,
        "benchmark": bench_rows,
        "n_daily": len(daily_rows),
    }
    if persist:
        await persist_signal_replay(result)
    return result


async def persist_signal_replay(result: dict[str, Any]) -> str:
    run_id = str(result["id"])
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(SignalReplayRun, run_id)
        if row is None:
            db.add(
                SignalReplayRun(
                    id=run_id,
                    params=dict(result.get("params") or {}),
                    status=str(result.get("status") or "done"),
                    summary=dict(result.get("summary") or {}),
                )
            )
        else:
            row.params = dict(result.get("params") or {})
            row.status = str(result.get("status") or "done")
            row.summary = dict(result.get("summary") or {})
        await db.execute(delete(SignalReplayDaily).where(SignalReplayDaily.run_id == run_id))
        for row_d in result.get("daily") or []:
            td = date.fromisoformat(str(row_d["trade_date"])[:10])
            db.add(
                SignalReplayDaily(
                    run_id=run_id,
                    trade_date=td,
                    equity=float(row_d["equity"]),
                    cash=float(row_d["cash"]),
                    positions=list(row_d.get("positions") or []),
                    trades=list(row_d.get("trades") or []),
                    pool=list(row_d.get("pool") or []),
                )
            )
        await db.commit()
    return run_id


async def create_run_record(run_id: str, *, params: dict[str, Any]) -> None:
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            SignalReplayRun(
                id=run_id,
                params=params,
                status="running",
                summary={},
            )
        )
        await db.commit()


async def finish_run(run_id: str, *, status: str, summary: dict[str, Any]) -> None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(SignalReplayRun, run_id)
        if row is None:
            return
        row.status = status
        row.summary = dict(summary or {})
        await db.commit()


async def execute_run_background(
    run_id: str,
    *,
    start: date,
    end: date,
    top_k: int,
    max_position_pct: float,
    initial_cash: float,
    universe: str,
) -> None:
    try:
        result = await run_signal_replay(
            start=start,
            end=end,
            top_k=top_k,
            max_position_pct=max_position_pct,
            initial_cash=initial_cash,
            universe=universe,
            run_id=run_id,
            persist=True,
        )
        await finish_run(run_id, status="done", summary=result.get("summary") or {})
    except Exception as exc:  # noqa: BLE001
        logger.exception("signal replay failed run_id=%s: %s", run_id, exc)
        await finish_run(run_id, status="failed", summary={"error": str(exc)})


def _run_dict(row: SignalReplayRun) -> dict[str, Any]:
    return {
        "id": row.id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "params": dict(row.params or {}),
        "status": row.status,
        "summary": dict(row.summary or {}),
    }


def _daily_dict(row: SignalReplayDaily) -> dict[str, Any]:
    return {
        "trade_date": row.trade_date.isoformat(),
        "equity": row.equity,
        "cash": row.cash,
        "positions": list(row.positions or []),
        "trades": list(row.trades or []),
        "pool": list(row.pool or []),
    }


async def list_signal_replay_runs(
    *,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    factory = get_session_factory()
    lim = min(max(int(page_size or 20), 1), 50)
    pg = max(int(page or 1), 1)
    off = (pg - 1) * lim
    async with factory() as db:
        total = int((await db.execute(select(func.count()).select_from(SignalReplayRun))).scalar() or 0)
        rows = (
            await db.execute(
                select(SignalReplayRun)
                .order_by(SignalReplayRun.created_at.desc())
                .offset(off)
                .limit(lim)
            )
        ).scalars().all()
    return {
        "items": [_run_dict(r) for r in rows],
        "total": total,
        "page": pg,
        "page_size": lim,
    }


async def get_signal_replay_run(
    run_id: str,
    *,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any] | None:
    factory = get_session_factory()
    lim = min(max(int(page_size or 20), 1), 50)
    pg = max(int(page or 1), 1)
    off = (pg - 1) * lim
    async with factory() as db:
        run = await db.get(SignalReplayRun, run_id)
        if run is None:
            return None
        total_daily = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(SignalReplayDaily)
                    .where(SignalReplayDaily.run_id == run_id)
                )
            ).scalar()
            or 0
        )
        daily = (
            await db.execute(
                select(SignalReplayDaily)
                .where(SignalReplayDaily.run_id == run_id)
                .order_by(SignalReplayDaily.trade_date.asc())
                .offset(off)
                .limit(lim)
            )
        ).scalars().all()
    out = _run_dict(run)
    out["daily"] = [_daily_dict(d) for d in daily]
    out["daily_total"] = total_daily
    out["daily_page"] = pg
    out["daily_page_size"] = lim
    eq_series = await _equity_series(run_id)
    out["equity_series"] = eq_series.get("equity_series") or []
    out["benchmark_series"] = eq_series.get("benchmark_series") or []
    out["recent_daily"] = await _recent_daily(run_id, n=20)
    return out


async def _equity_series(run_id: str) -> dict[str, Any]:
    factory = get_session_factory()
    params: dict[str, Any] = {}
    async with factory() as db:
        run = await db.get(SignalReplayRun, run_id)
        if run:
            params = dict(run.params or {})
        rows = (
            await db.execute(
                select(SignalReplayDaily.trade_date, SignalReplayDaily.equity)
                .where(SignalReplayDaily.run_id == run_id)
                .order_by(SignalReplayDaily.trade_date.asc())
            )
        ).all()
    initial = float(params.get("initial_cash") or 10000.0)
    equity_series = [{"trade_date": r[0].isoformat(), "equity": float(r[1])} for r in rows]
    bench_series: list[dict[str, Any]] = []
    if rows:
        start_d, end_d = rows[0][0], rows[-1][0]
        cal = trading_days_between(start_d, end_d)
        closes = await _load_closes({normalize_symbol(HS300_SYMBOL)}, set(cal))
        by_d = closes.get(normalize_symbol(HS300_SYMBOL)) or {}
        base = None
        for d in cal:
            px = by_d.get(d.isoformat())
            if px is None or px <= 0:
                continue
            if base is None:
                base = px
            bench_series.append(
                {"trade_date": d.isoformat(), "equity": round(initial * (px / base), 4)}
            )
    return {"equity_series": equity_series, "benchmark_series": bench_series}


async def _recent_daily(run_id: str, *, n: int = 20) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(SignalReplayDaily)
                .where(SignalReplayDaily.run_id == run_id)
                .order_by(SignalReplayDaily.trade_date.desc())
                .limit(n)
            )
        ).scalars().all()
    return [_daily_dict(r) for r in reversed(rows)]


async def delete_signal_replay_run(run_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        run = await db.get(SignalReplayRun, run_id)
        if run is None:
            return None
        await db.delete(run)
        await db.commit()
        return {"ok": True, "deleted": run_id}
