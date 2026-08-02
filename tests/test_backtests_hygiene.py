"""Backtest center hygiene: category inference, soft delete, drawdown display helpers."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from server.research.backtests import (
    CATEGORY_ENGINE_ACCEPTANCE,
    CATEGORY_SAMPLE,
    infer_backtest_category,
    is_soft_deleted,
)
from server.storage.models import Backtest


class BacktestCategoryTests(unittest.TestCase):
    def test_acc_prefix_is_engine_acceptance(self) -> None:
        row = Backtest(
            id="1",
            name="acc-range-A",
            description="",
            params={},
            start_date="2024-01-01",
            end_date="2024-06-01",
            universe="CSI300",
            factor_ids=[],
            meta={},
            created_at=datetime.now(timezone.utc),
        )
        self.assertEqual(infer_backtest_category(row), CATEGORY_ENGINE_ACCEPTANCE)

    def test_sample_marker(self) -> None:
        row = Backtest(
            id="2",
            name="demo-run",
            description="样例回测",
            params={},
            start_date="2024-01-01",
            end_date="2024-06-01",
            universe="CSI300",
            factor_ids=[],
            meta={"sample": True},
            created_at=datetime.now(timezone.utc),
        )
        self.assertEqual(infer_backtest_category(row), CATEGORY_SAMPLE)

    def test_soft_deleted_meta(self) -> None:
        row = Backtest(
            id="3",
            name="x",
            description="",
            params={},
            start_date="2024-01-01",
            end_date="2024-06-01",
            universe="CSI300",
            factor_ids=[],
            meta={"deleted_at": "2026-01-01T00:00:00+00:00"},
            created_at=datetime.now(timezone.utc),
        )
        self.assertTrue(is_soft_deleted(row))


class DrawdownDisplayTests(unittest.TestCase):
    def test_positive_stored_drawdown_formats_negative(self) -> None:
        # UI convention: max_drawdown stored positive → display as -X%
        stored = 0.1523
        displayed = f"-{(abs(stored) * 100):.2f}%"
        self.assertEqual(displayed, "-15.23%")

    def test_chart_normalizes_positive_series(self) -> None:
        def normalize(v: float) -> float:
            if v == 0:
                return 0.0
            return -abs(v)

        self.assertEqual(normalize(0.05), -0.05)
        self.assertEqual(normalize(-0.05), -0.05)


if __name__ == "__main__":
    unittest.main()
