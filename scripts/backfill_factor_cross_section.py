#!/usr/bin/env python
"""Backfill precomputed factor cross-sections for signal replay / composite scoring.

Usage:
  uv run python scripts/backfill_factor_cross_section.py --start 2026-04-01 --end 2026-07-29 --universe csi300
  uv run python scripts/backfill_factor_cross_section.py --start 2026-07-23 --end 2026-07-29 --universe csi300 -v
  uv run python scripts/backfill_factor_cross_section.py --factors all --reset-checkpoint
  uv run python scripts/backfill_factor_cross_section.py --migrate
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _parse_date(s: str) -> date:
    return date.fromisoformat(s[:10])


def _default_end() -> date:
    return datetime.now(timezone.utc).date()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill factor cross-section values (PIT-safe)")
    parser.add_argument("--start", default=None, help="起始日 YYYY-MM-DD（默认 end-90 天）")
    parser.add_argument("--end", default=None, help="结束日 YYYY-MM-DD（默认今天）")
    parser.add_argument(
        "--universe",
        default="csi300",
        help="股票池：csi300（默认）",
    )
    parser.add_argument(
        "--factors",
        default="all",
        help="all 或逗号分隔 factor id 列表",
    )
    parser.add_argument(
        "--reset-checkpoint",
        action="store_true",
        help="忽略断点，重新回填全部日期",
    )
    parser.add_argument(
        "--purge-thin",
        action="store_true",
        help="回填前删除截面标的数≤9 的缓存（Qlib stub 污染）",
    )
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="运行前执行 alembic upgrade head",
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

    end_d = _parse_date(args.end) if args.end else _default_end()
    start_d = _parse_date(args.start) if args.start else (end_d - timedelta(days=90))
    if start_d > end_d:
        print("start must be <= end", file=sys.stderr)
        return 1

    factor_ids: list[str] | None = None
    if args.factors and args.factors.lower() != "all":
        factor_ids = [x.strip() for x in args.factors.split(",") if x.strip()]

    from server.research.factor_cross_section import purge_thin_cross_sections_sync, run_backfill

    if args.purge_thin:
        purge = purge_thin_cross_sections_sync(start=start_d, end=end_d, universe=args.universe)
        print(json.dumps({"purge": purge}, ensure_ascii=False, indent=2, default=str))

    result = run_backfill(
        start=start_d,
        end=end_d,
        universe=args.universe,
        factor_ids=factor_ids,
        reset_checkpoint=bool(args.reset_checkpoint),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
