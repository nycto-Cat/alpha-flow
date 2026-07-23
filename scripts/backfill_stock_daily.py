#!/usr/bin/env python
"""Backfill stock_daily from multi-source A-share daily hist (EM→Sina→TX).

Usage:
  uv run --no-sync python scripts/backfill_stock_daily.py
  uv run --no-sync python scripts/backfill_stock_daily.py --months 3 --universe all
  uv run --no-sync python scripts/backfill_stock_daily.py --start 2026-04-23 --end 2026-07-22
  uv run --no-sync python scripts/backfill_stock_daily.py --universe csi300 --workers 8
  uv run --no-sync python scripts/backfill_stock_daily.py --reset-checkpoint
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
    parser = argparse.ArgumentParser(description="Backfill AlphaFlow stock_daily history")
    parser.add_argument("--months", type=int, default=3, help="回填近 N 个月（默认 3；与 --start/--end 互斥优先日期）")
    parser.add_argument("--start", default=None, help="起始日 YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="结束日 YYYY-MM-DD")
    parser.add_argument(
        "--universe",
        default="all",
        help="股票池：all（默认全 A）或 csi300（快速验证）",
    )
    parser.add_argument("--workers", type=int, default=8, help="并发线程数（默认 8）")
    parser.add_argument(
        "--progress-every",
        type=int,
        default=500,
        help="每 N 只股票写一条进度日志（默认 500）",
    )
    parser.add_argument(
        "--reset-checkpoint",
        action="store_true",
        help="忽略断点，重新回填全部股票",
    )
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="运行前执行 alembic upgrade head（写入 stock_daily.meta）",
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

    if args.migrate:
        import subprocess

        print("running alembic upgrade head …")
        rc = subprocess.call(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(_ROOT),
        )
        if rc != 0:
            print("alembic failed", file=sys.stderr)
            return rc

    from server.market.stock_daily_backfill import run_backfill

    result = run_backfill(
        months=args.months,
        start=args.start,
        end=args.end,
        universe=args.universe,
        workers=max(1, int(args.workers)),
        reset_checkpoint=bool(args.reset_checkpoint),
        progress_every=max(1, int(args.progress_every)),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
