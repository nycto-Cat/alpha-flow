#!/usr/bin/env python
"""Backfill business segment revenue breakdown (EM multi-source failover).

Usage:
  uv run python scripts/backfill_business_segments.py --universe csi300 --periods 4
  uv run python scripts/backfill_business_segments.py --universe all --periods 4 --reset-checkpoint -v
  uv run python scripts/backfill_business_segments.py --migrate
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
    parser = argparse.ArgumentParser(description="Backfill business_segments from free sources")
    parser.add_argument("--universe", default="csi300", help="all or csi300 (default)")
    parser.add_argument("--periods", type=int, default=4, help="最近 N 个报告期 (default 4)")
    parser.add_argument("--reset-checkpoint", action="store_true")
    parser.add_argument("--migrate", action="store_true")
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

        rc = subprocess.call([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=str(_ROOT))
        if rc != 0:
            return rc

    from server.market.business_segments import run_backfill

    result = run_backfill(
        universe=args.universe,
        periods=max(1, int(args.periods)),
        reset_checkpoint=bool(args.reset_checkpoint),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    ok = result.get("ok") and (result.get("coverage_pct") or 0) >= 50
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
