#!/usr/bin/env python
"""One-off: fill price_at_predict for agent_predictions rows missing baseline.

Uses PIT price_at_predict_pit as-of predict_date. Unfixable rows get
meta.settle_blocked = "no_baseline_data".

Usage:
  uv run python scripts/backfill_agent_prediction_baselines.py --dry-run
  uv run python scripts/backfill_agent_prediction_baselines.py
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill price_at_predict for agent_predictions using PIT snapshot",
    )
    parser.add_argument("--dry-run", action="store_true", help="Count only; do not write")
    args = parser.parse_args(argv)

    from server.research.agent_predictions import backfill_missing_baselines

    result = asyncio.run(backfill_missing_baselines(dry_run=args.dry_run))
    print("=== agent_predictions baseline backfill ===")
    print(f"dry_run: {result.get('dry_run')}")
    print(f"scanned: {result.get('scanned')}")
    print(f"filled: {result.get('filled')}")
    print(f"blocked: {result.get('blocked')}")
    blocked = result.get("blocked_rows") or []
    if blocked:
        print("blocked_rows (first 50):")
        for label in blocked:
            print(f"  {label}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
