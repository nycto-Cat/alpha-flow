#!/usr/bin/env python
"""One-off: sanitize agent_predictions top_factors JSONB with NaN literals.

Does NOT modify score / direction / rationale (historical facts).
Reports score=NaN row distribution for human review.

Usage:
  uv run python scripts/cleanup_agent_predictions_nan.py --dry-run
  uv run python scripts/cleanup_agent_predictions_nan.py
"""

from __future__ import annotations

import argparse
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _is_finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _has_nan_literal(obj: Any) -> bool:
    """Detect NaN in parsed JSON (float('nan') or string 'NaN')."""
    if isinstance(obj, float):
        return math.isnan(obj)
    if isinstance(obj, dict):
        return any(_has_nan_literal(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_nan_literal(v) for v in obj)
    if isinstance(obj, str) and obj.lower() == "nan":
        return True
    return False


def _sanitize_top_factors(stored: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], bool]:
    out: list[dict[str, Any]] = []
    changed = False
    for item in stored or []:
        value = item.get("value")
        contrib = item.get("contribution")
        if not _is_finite(value) or not _is_finite(contrib):
            changed = True
            continue
        out.append(
            {
                "name": str(item.get("name") or ""),
                "value": float(value),
                "contribution": float(contrib),
            }
        )
    if len(out) != len(stored or []):
        changed = True
    return out, changed


def _score_is_nan(score: Any) -> bool:
    if score is None:
        return False
    try:
        return math.isnan(float(score))
    except (TypeError, ValueError):
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Clean NaN entries from agent_predictions.top_factors")
    parser.add_argument("--dry-run", action="store_true", help="Report only; do not write")
    args = parser.parse_args(argv)

    from sqlalchemy import select

    from server.research.agent_predictions import sanitize_top_factors
    from server.storage.db_sync import sync_session
    from server.storage.models import AgentPrediction

    top_nan_rows = 0
    top_updated = 0
    score_nan_by_date: Counter[str] = Counter()

    with sync_session() as db:
        rows = db.execute(select(AgentPrediction).order_by(AgentPrediction.predict_date)).scalars().all()
        for row in rows:
            raw = list(row.top_factors or [])
            if _has_nan_literal(raw):
                top_nan_rows += 1
            cleaned = sanitize_top_factors(raw)
            if cleaned != raw:
                top_updated += 1
                if not args.dry_run:
                    row.top_factors = cleaned

            if _score_is_nan(row.score):
                score_nan_by_date[row.predict_date.isoformat()] += 1

        if not args.dry_run:
            db.commit()

    print("=== agent_predictions NaN cleanup ===")
    print(f"dry_run: {args.dry_run}")
    print(f"rows_scanned: {len(rows)}")
    print(f"top_factors_with_nan_literal: {top_nan_rows}")
    print(f"top_factors_rows_updated: {top_updated}")
    print(f"score_nan_rows: {sum(score_nan_by_date.values())}")
    if score_nan_by_date:
        print("score_nan_by_predict_date:")
        for day, cnt in sorted(score_nan_by_date.items()):
            print(f"  {day}: {cnt}")
    else:
        print("score_nan_by_predict_date: (none)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
