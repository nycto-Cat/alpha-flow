"""Archive coverage checks for agent_predictions settlement."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import func, select

from server.storage.models import StockDaily

ARCHIVE_COVERAGE_THRESHOLD = 0.80
_UNIVERSE_EXPECTED: dict[str, int] = {
    "csi300": 300,
    "CSI300": 300,
}


def expected_universe_size(universe: str = "CSI300") -> int:
    return _UNIVERSE_EXPECTED.get(universe) or _UNIVERSE_EXPECTED.get(universe.lower()) or 300


async def stock_daily_coverage(
    db: Any,
    trade_date: date,
    *,
    universe: str = "CSI300",
) -> dict[str, Any]:
    """Count A-share rows with close on ``trade_date`` vs expected universe size."""
    expected = expected_universe_size(universe)
    actual = int(
        (
            await db.execute(
                select(func.count(func.distinct(StockDaily.symbol)))
                .select_from(StockDaily)
                .where(
                    StockDaily.trade_date == trade_date,
                    StockDaily.close.is_not(None),
                    StockDaily.symbol.notin_(("000300", "399300", "SH000300")),
                )
            )
        ).scalar_one()
        or 0
    )
    ratio = (actual / expected) if expected > 0 else 0.0
    ok = ratio >= ARCHIVE_COVERAGE_THRESHOLD
    return {
        "trade_date": trade_date.isoformat(),
        "universe": universe,
        "expected": expected,
        "actual": actual,
        "ratio": round(ratio, 4),
        "ok": ok,
        "threshold": ARCHIVE_COVERAGE_THRESHOLD,
    }
