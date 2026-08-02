#!/usr/bin/env python
"""One-off: migrate historical t1_prediction analysis_cards → agent_predictions.

Usage:
  uv run python scripts/backfill_agent_predictions_from_cards.py --dry-run
  uv run python scripts/backfill_agent_predictions_from_cards.py --start 2026-07-23 --end 2026-07-29
  uv run python scripts/backfill_agent_predictions_from_cards.py
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _parse_date(text: str | None) -> date | None:
    if not text:
        return None
    return date.fromisoformat(str(text)[:10])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate t1_prediction analysis_cards into agent_predictions (read-only on cards)",
    )
    parser.add_argument("--start", default=None, help="predict_date lower bound YYYY-MM-DD (inclusive)")
    parser.add_argument("--end", default=None, help="predict_date upper bound YYYY-MM-DD (inclusive)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count and report only; do not write agent_predictions",
    )
    args = parser.parse_args(argv)

    start = _parse_date(args.start)
    end = _parse_date(args.end)

    from server.research.migrate_predictions_from_cards import (
        format_stats_report,
        migrate_cards_to_agent_predictions,
    )
    from server.storage.db_sync import sync_session

    with sync_session() as db:
        stats = migrate_cards_to_agent_predictions(
            db,
            start=start,
            end=end,
            dry_run=args.dry_run,
        )
    print(format_stats_report(stats, dry_run=args.dry_run))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
