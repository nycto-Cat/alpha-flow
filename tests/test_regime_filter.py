"""Tests for market regime filter."""

from __future__ import annotations

import unittest
from datetime import date

from server.trading.regime_filter import (
    count_regime_blocked_entries,
    evaluate_regime_filter,
)


class TestRegimeFilter(unittest.TestCase):
    def test_none_never_blocks(self) -> None:
        blocked, warn, meta = evaluate_regime_filter("none", date(2026, 7, 28), {})
        self.assertFalse(blocked)
        self.assertIsNone(warn)
        self.assertFalse(meta.get("regime_blocked"))

    def test_ma20_blocks_when_below_ma(self) -> None:
        closes: dict[str, float] = {}
        for i in range(25):
            d = date(2026, 6, 1 + i)
            if d.weekday() < 5:
                closes[d.isoformat()] = 100.0 + i * 0.1
        # Latest prior close below average of last 20
        closes["2026-07-27"] = 90.0
        blocked, _, meta = evaluate_regime_filter("ma20", date(2026, 7, 28), closes)
        self.assertTrue(blocked)
        self.assertTrue(meta.get("regime_blocked"))

    def test_missing_index_blocks(self) -> None:
        blocked, warn, _ = evaluate_regime_filter("ma20", date(2026, 7, 28), {})
        self.assertTrue(blocked)
        self.assertIn("missing", (warn or "").lower())

    def test_count_blocked_entries(self) -> None:
        n = count_regime_blocked_entries(
            ["600519", "000001"],
            set(),
            max_entries_per_day=2,
            blocked=True,
        )
        self.assertEqual(n, 2)


if __name__ == "__main__":
    unittest.main()
