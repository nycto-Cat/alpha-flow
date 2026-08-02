#!/usr/bin/env python
"""Reset polluted agent_predictions settlements (ret_t1≈0 false negatives).

Usage:
  uv run python scripts/cleanup_polluted_settlements.py --dry-run
  uv run python scripts/cleanup_polluted_settlements.py
  uv run python scripts/cleanup_polluted_settlements.py --resettle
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
    parser = argparse.ArgumentParser(description="Clean bogus zero-return prediction settlements")
    parser.add_argument("--dry-run", action="store_true", help="Report only")
    parser.add_argument("--resettle", action="store_true", help="Run settle_predictions after cleanup")
    args = parser.parse_args(argv)

    from server.research.agent_predictions import reset_polluted_settlements, settle_predictions

    async def _run() -> None:
        nonlocal report
        report = await reset_polluted_settlements(dry_run=args.dry_run)
        print("=== polluted settlement cleanup ===")
        print(f"dry_run: {report.get('dry_run')}")
        print(f"affected_rows: {report.get('affected_rows')}")
        by_day = report.get("by_predict_date") or {}
        if by_day:
            print("by_predict_date:")
            for day, cnt in by_day.items():
                print(f"  {day}: {cnt}")
        else:
            print("by_predict_date: (none)")
        sample = report.get("affected_sample") or []
        if sample:
            print("sample:")
            for label in sample[:20]:
                print(f"  {label}")
        if args.resettle and not args.dry_run:
            settle = await settle_predictions()
            print("=== resettle ===")
            print(f"settled: {settle.get('settled')}")
            print(f"deferred: {settle.get('deferred_archive_pending')}")

    report: dict = {}
    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
