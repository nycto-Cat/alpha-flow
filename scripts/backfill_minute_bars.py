#!/usr/bin/env python
"""Backfill stock_minute_bars from Tonghuashun (historical 30/60m).

Startup reconciliation mode:
  expected = trade_calendar × universe
  missing  = expected − existing (symbol, trade_date) coverage
  fill missing via THS year-segmented fetch (idempotent upsert)

Usage:
  uv run python scripts/backfill_minute_bars.py --period 30 --start 2025-04-25
  uv run python scripts/backfill_minute_bars.py --period 30 --start 2025-04-25 --end 2026-07-24
  uv run python scripts/backfill_minute_bars.py --period 30 --symbol 300750 --start 2025-04-25
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

logger = logging.getLogger("backfill_minute_bars")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backfill stock_minute_bars via THS")
    p.add_argument("--period", default="30", choices=("30", "60"), help="K 线周期")
    p.add_argument(
        "--start",
        default=None,
        help="起始日 YYYY-MM-DD（默认=今天往前约 3 个月）",
    )
    p.add_argument("--end", default=None, help="结束日 YYYY-MM-DD（默认=今天）")
    p.add_argument("--symbol", default=None, help="单票验证（六位代码）")
    p.add_argument("--limit", type=int, default=None, help="最多处理 N 只股票")
    p.add_argument("--rate", type=float, default=0.3, help="每票限速秒数（默认 0.3）")
    p.add_argument("--skip-done", action="store_true", default=True, help="跳过进度表 done（默认）")
    p.add_argument("--no-skip-done", action="store_false", dest="skip_done")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def _default_start() -> date:
    return date.today() - timedelta(days=95)


async def run_backfill(
    *,
    period: str,
    start: date,
    end: date,
    symbol: str | None = None,
    limit: int | None = None,
    rate_s: float = 0.3,
    skip_done: bool = True,
) -> dict[str, Any]:
    from server.market.minute_bars import (
        SOURCE_THS,
        bars_to_rows,
        existing_symbol_dates,
        fetch_minute_bars_ths,
        list_universe_symbols,
        load_done_symbols,
        record_source_fail,
        record_source_ok,
        set_backfill_progress,
        upsert_minute_bars,
    )
    from server.market.stock_daily_backfill import trade_dates_sina
    from server.market.symbol_sources import normalize_symbol as _ns

    trade_dates = trade_dates_sina(start, end)
    if not trade_dates:
        raise SystemExit(f"no trade dates in [{start}, {end}]")

    if symbol:
        symbols = [_ns(symbol)]
    else:
        symbols = await list_universe_symbols()
    if limit is not None:
        symbols = symbols[: max(0, int(limit))]

    existing = await existing_symbol_dates(period, start, end)
    expected: set[tuple[str, date]] = {(s, d) for s in symbols for d in trade_dates}
    missing = expected - existing

    missing_by_symbol: dict[str, list[date]] = {}
    for s, d in missing:
        missing_by_symbol.setdefault(s, []).append(d)
    for s in missing_by_symbol:
        missing_by_symbol[s].sort()

    done_syms = await load_done_symbols(period) if skip_done else set()
    todo = [s for s in symbols if s in missing_by_symbol and s not in done_syms]
    logger.info(
        "reconcile period=%s window=%s→%s symbols=%d trade_days=%d "
        "expected=%d existing=%d missing=%d todo_symbols=%d",
        period,
        start,
        end,
        len(symbols),
        len(trade_dates),
        len(expected),
        len(existing),
        len(missing),
        len(todo),
    )

    ok = 0
    fail = 0
    written = 0
    ths_ok = 0
    ths_fail = 0
    t0 = time.time()

    for i, sym in enumerate(todo, 1):
        miss_days = missing_by_symbol.get(sym) or []
        if not miss_days:
            continue
        try:
            bars = await asyncio.to_thread(
                fetch_minute_bars_ths,
                sym,
                period,
                start,
                end,
                rate_s=rate_s,
            )
            # Only upsert days that were missing (still idempotent for extras)
            miss_set = set(miss_days)
            bars = [b for b in bars if b[0].date() in miss_set]
            rows = bars_to_rows(sym, period, bars, source=SOURCE_THS)
            n = await upsert_minute_bars(rows)
            written += n
            ok += 1
            ths_ok += 1
            await set_backfill_progress(
                sym,
                period,
                status="done",
                detail={
                    "written": n,
                    "missing_days": len(miss_days),
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                },
            )
        except Exception as exc:  # noqa: BLE001
            fail += 1
            ths_fail += 1
            logger.warning("backfill fail %s: %s", sym, exc)
            await set_backfill_progress(
                sym,
                period,
                status="failed",
                detail={"error": str(exc)[:500], "missing_days": len(miss_days)},
            )
        # Extra inter-symbol pacing (year loop already rates inside THS)
        time.sleep(max(0.0, float(rate_s)))
        if i % 50 == 0 or i == len(todo):
            elapsed = time.time() - t0
            logger.info(
                "progress %d/%d ok=%d fail=%d written=%d elapsed=%.0fs",
                i,
                len(todo),
                ok,
                fail,
                written,
                elapsed,
            )

    if ths_fail == 0 and ths_ok > 0:
        await record_source_ok(SOURCE_THS, note=f"backfill ok={ths_ok}")
    elif ths_fail:
        await record_source_fail(SOURCE_THS, error=f"backfill fail={ths_fail}/{len(todo)}")

    # Coverage report after fill
    existing2 = await existing_symbol_dates(period, start, end)
    missing2 = expected - existing2
    report = {
        "period": period,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "universe": len(symbols),
        "trade_days": len(trade_dates),
        "expected_pairs": len(expected),
        "existing_before": len(existing),
        "missing_before": len(missing),
        "todo_symbols": len(todo),
        "ok": ok,
        "fail": fail,
        "written": written,
        "existing_after": len(existing2),
        "missing_after": len(missing2),
        "coverage_after": round(len(existing2) / len(expected), 4) if expected else 1.0,
        "elapsed_s": round(time.time() - t0, 1),
    }
    return report


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    start = date.fromisoformat(args.start) if args.start else _default_start()
    end = date.fromisoformat(args.end) if args.end else date.today()
    if end < start:
        print("end < start", file=sys.stderr)
        return 2

    report = asyncio.run(
        run_backfill(
            period=str(args.period),
            start=start,
            end=end,
            symbol=args.symbol,
            limit=args.limit,
            rate_s=float(args.rate),
            skip_done=bool(args.skip_done),
        )
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(
        f"覆盖报告: {report['existing_after']}/{report['expected_pairs']} "
        f"= {report['coverage_after']:.1%}  "
        f"missing_after={report['missing_after']} written={report['written']}"
    )
    return 0 if report.get("fail", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
