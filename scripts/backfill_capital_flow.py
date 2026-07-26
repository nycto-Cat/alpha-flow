#!/usr/bin/env python
"""Backfill capital_flows from stock_daily (estimate only — real fund-flow is not rewritable).

Usage:
  uv run python scripts/backfill_capital_flow.py --start 2025-07-25
  uv run python scripts/backfill_capital_flow.py --start 2025-07-25 --end 2026-07-24
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections import deque
from datetime import date
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

logger = logging.getLogger("backfill_capital_flow")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backfill capital_flows from stock_daily estimates")
    p.add_argument("--start", required=True, help="起始日 YYYY-MM-DD")
    p.add_argument("--end", default=None, help="结束日 YYYY-MM-DD（默认=stock_daily 最大交易日）")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


async def _resolve_end(end: str | None) -> date:
    from sqlalchemy import func, select

    from server.market.capital_flow import parse_iso_date
    from server.storage.db import get_session_factory
    from server.storage.models import StockDaily

    if end:
        d = parse_iso_date(end, field="end")
        if d is None:
            raise SystemExit("invalid --end")
        return d
    factory = get_session_factory()
    async with factory() as db:
        d = (await db.execute(select(func.max(StockDaily.trade_date)))).scalar_one_or_none()
    if d is None:
        raise SystemExit("stock_daily empty — cannot resolve --end")
    return d


async def _trade_dates(start: date, end: date) -> list[date]:
    from sqlalchemy import select

    from server.storage.db import get_session_factory
    from server.storage.models import StockDaily

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockDaily.trade_date)
                .where(StockDaily.trade_date >= start, StockDaily.trade_date <= end)
                .distinct()
                .order_by(StockDaily.trade_date.asc())
            )
        ).all()
    return [r[0] for r in rows]


async def _load_universe_day(trade_date: date) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from server.storage.db import get_session_factory
    from server.storage.models import StockDaily

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(
                    StockDaily.symbol,
                    StockDaily.change_pct,
                    StockDaily.turnover,
                    StockDaily.industry,
                    StockDaily.name,
                ).where(StockDaily.trade_date == trade_date)
            )
        ).all()
    return [
        {
            "symbol": r.symbol,
            "change_pct": r.change_pct,
            "turnover": r.turnover,
            "industry": r.industry or "",
            "name": r.name or "",
        }
        for r in rows
    ]


def _estimate_stock_rows(
    universe: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Build estimate-only stock payloads; skip rows with missing turnover."""
    from server.market.capital_flow import (
        METHOD_EST,
        SCOPE_STOCK,
        SOURCE_BACKFILL,
        estimate_net_inflow,
    )
    from server.market.symbol_sources import normalize_symbol

    out: list[dict[str, Any]] = []
    skipped = 0
    for u in universe:
        if u.get("turnover") is None:
            skipped += 1
            continue
        sym = normalize_symbol(u["symbol"])
        if not sym:
            skipped += 1
            continue
        est = estimate_net_inflow(u.get("change_pct"), u.get("turnover"))
        amount = float(u["turnover"])
        out.append(
            {
                "scope": SCOPE_STOCK,
                "scope_key": sym,
                "net_inflow": est,
                "main_net_inflow": None,
                "est_net_inflow": est,
                "gross_inflow": None,
                "gross_outflow": None,
                "amount": amount,
                "method": METHOD_EST,
                "source": SOURCE_BACKFILL,
                "meta": {
                    "name": u.get("name") or "",
                    "industry": u.get("industry") or "",
                    "estimate": True,
                    "backfill": True,
                },
            }
        )
    return out, skipped


async def _replace_day_aggregates(trade_date: date, payloads: list[dict[str, Any]]) -> int:
    from sqlalchemy import delete

    from server.market.capital_flow import (
        SCOPE_BOARD,
        SCOPE_EXTERNAL,
        SCOPE_INDUSTRY,
        SCOPE_MARKET,
        upsert_capital_rows,
    )
    from server.storage.db import get_session_factory
    from server.storage.models import CapitalFlow

    factory = get_session_factory()
    async with factory() as db:
        await db.execute(
            delete(CapitalFlow).where(
                CapitalFlow.trade_date == trade_date,
                CapitalFlow.scope.in_([SCOPE_INDUSTRY, SCOPE_BOARD, SCOPE_MARKET, SCOPE_EXTERNAL]),
            )
        )
        await db.commit()
    return await upsert_capital_rows(trade_date, payloads)


async def _day_has_real(trade_date: date) -> bool:
    from sqlalchemy import func, select

    from server.market.capital_flow import METHOD_EM, METHOD_THS, SCOPE_STOCK
    from server.storage.db import get_session_factory
    from server.storage.models import CapitalFlow

    factory = get_session_factory()
    async with factory() as db:
        n = (
            await db.execute(
                select(func.count())
                .select_from(CapitalFlow)
                .where(
                    CapitalFlow.trade_date == trade_date,
                    CapitalFlow.scope == SCOPE_STOCK,
                    CapitalFlow.method.in_([METHOD_THS, METHOD_EM]),
                )
            )
        ).scalar_one()
    return int(n or 0) > 0


async def _market_amount_on(trade_date: date) -> float | None:
    from sqlalchemy import select

    from server.market.capital_flow import MARKET_KEY, SCOPE_MARKET
    from server.storage.db import get_session_factory
    from server.storage.models import CapitalFlow

    factory = get_session_factory()
    async with factory() as db:
        return (
            await db.execute(
                select(CapitalFlow.amount).where(
                    CapitalFlow.trade_date == trade_date,
                    CapitalFlow.scope == SCOPE_MARKET,
                    CapitalFlow.scope_key == MARKET_KEY,
                )
            )
        ).scalar_one_or_none()


async def run_backfill(*, start: date, end: date) -> dict[str, Any]:
    from server.market.capital_flow import (
        SCOPE_INDUSTRY,
        SCOPE_MARKET,
        SCOPE_STOCK,
        aggregate_day_from_stocks,
        compute_amount_ma5,
        upsert_capital_rows,
    )

    dates = await _trade_dates(start, end)
    if not dates:
        return {
            "ok": False,
            "error": f"no stock_daily trade dates in {start}..{end}",
            "start": start.isoformat(),
            "end": end.isoformat(),
        }

    prior_amounts: deque[float | None] = deque(maxlen=5)
    stock_rows_total = 0
    industry_rows_total = 0
    market_rows_total = 0
    skipped_turnover = 0
    skipped_real_days = 0
    days_done = 0

    for td in dates:
        if await _day_has_real(td):
            skipped_real_days += 1
            prior_amounts.append(await _market_amount_on(td))
            logger.info("skip %s — already has real fund-flow rows", td)
            continue

        universe = await _load_universe_day(td)
        stock_rows, skipped = _estimate_stock_rows(universe)
        skipped_turnover += skipped
        if not stock_rows:
            logger.warning("skip empty day %s (universe=%d skipped=%d)", td, len(universe), skipped)
            continue

        await upsert_capital_rows(td, stock_rows)
        ma5 = compute_amount_ma5(list(prior_amounts))
        agg = await aggregate_day_from_stocks(stock_rows, td, amount_ma5=ma5)
        await _replace_day_aggregates(td, agg["agg_payloads"])

        market_row = agg["market_row"]
        prior_amounts.append(market_row.get("amount"))

        stock_rows_total += len(stock_rows)
        industry_rows_total += len(agg["industry_rows"])
        market_rows_total += 1
        days_done += 1
        if days_done % 20 == 0 or days_done == len(dates):
            logger.info(
                "capital_flow backfill progress %d/%d date=%s stocks=%d",
                days_done,
                len(dates),
                td,
                len(stock_rows),
            )

    report = {
        "ok": True,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "trade_days": len(dates),
        "days_written": days_done,
        "stock_rows": stock_rows_total,
        "industry_rows": industry_rows_total,
        "market_rows": market_rows_total,
        "skipped_turnover_stocks": skipped_turnover,
        "skipped_real_days": skipped_real_days,
        "scope_stock": SCOPE_STOCK,
        "scope_industry": SCOPE_INDUSTRY,
        "scope_market": SCOPE_MARKET,
        "method": "estimate",
        "source": "backfill.stock_daily",
        "note": "历史行 method 恒为 estimate；真实资金流无法回溯",
    }
    return report


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        from server.logging_setup import setup_logging

        setup_logging()
    except Exception:  # noqa: BLE001
        pass

    from server.market.capital_flow import parse_iso_date

    start = parse_iso_date(args.start, field="start")
    if start is None:
        print("invalid --start", file=sys.stderr)
        return 2

    async def _run() -> dict[str, Any]:
        end = await _resolve_end(args.end)
        if end < start:
            raise SystemExit("--end must be >= --start")
        return await run_backfill(start=start, end=end)

    report = asyncio.run(_run())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    # Coverage report (human)
    if report.get("ok"):
        print(
            f"\n覆盖率报告: 窗口交易日={report['trade_days']} "
            f"写入日={report['days_written']} "
            f"stock行={report['stock_rows']} "
            f"industry行={report['industry_rows']} "
            f"market行={report['market_rows']} "
            f"跳过(turnover缺失)={report['skipped_turnover_stocks']}",
            flush=True,
        )
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
