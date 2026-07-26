#!/usr/bin/env python
"""Backfill stock_daily PE/PB/market-cap from 乐咕/东财 → 百度兜底.

Usage:
  uv run --no-sync python scripts/backfill_valuation.py --start 2025-01-01
  uv run --no-sync python scripts/backfill_valuation.py --start 2025-01-01 --workers 4
  uv run --no-sync python scripts/backfill_valuation.py --start 2025-07-01 --symbols 300750
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill AlphaFlow stock_daily valuation fields")
    parser.add_argument("--start", required=True, help="起始日 YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="结束日 YYYY-MM-DD（默认今天）")
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="并发线程数（默认 2，上限 4）",
    )
    parser.add_argument(
        "--symbols",
        default=None,
        help="逗号分隔代码（如 300750,600519）；默认扫 pe IS NULL 全清单",
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=20,
        help="每 N 只股票打一条进度日志",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        from server.logging_setup import setup_logging

        setup_logging()
    except Exception:  # noqa: BLE001
        pass

    from server.market.valuation_backfill import run_valuation_backfill

    symbols = None
    if args.symbols:
        symbols = [s.strip() for s in str(args.symbols).split(",") if s.strip()]

    result = run_valuation_backfill(
        start=args.start,
        end=args.end,
        workers=max(1, min(int(args.workers), 4)),
        symbols=symbols,
        progress_every=max(1, int(args.progress_every)),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(
        "覆盖率报告: "
        f"目标={result.get('target_rows')} "
        f"乐咕/主源补齐={result.get('filled_lg')} "
        f"百度补齐={result.get('filled_baidu')} "
        f"仍缺={result.get('still_missing')}"
    )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
