"""Tests for prediction regime book sizing."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

from server.trading.regime_filter import evaluate_regime_filter


class RegimeFilterTests(unittest.TestCase):
    def test_bull_when_index_above_ma20(self) -> None:
        closes = {f"2026-07-{d:02d}": 100.0 + d for d in range(1, 32)}
        blocked, _, meta = evaluate_regime_filter("index_ma20", date(2026, 8, 1), closes)
        self.assertFalse(blocked)
        self.assertIn("index_ma", meta)

    def test_bear_when_index_below_ma20(self) -> None:
        closes: dict[str, float] = {}
        for d in range(1, 25):
            closes[f"2026-07-{d:02d}"] = 100.0
        for d in range(25, 32):
            closes[f"2026-07-{d:02d}"] = 80.0
        blocked, _, _ = evaluate_regime_filter("index_ma20", date(2026, 8, 1), closes)
        self.assertTrue(blocked)

    def test_prediction_regime_asof(self) -> None:
        from server.research.prediction_regime import prediction_regime_asof

        bull_closes = {f"2026-07-{d:02d}": 100.0 + d for d in range(1, 32)}
        with patch("server.research.prediction_regime._load_hs300_closes", return_value=bull_closes):
            regime, meta = prediction_regime_asof(date(2026, 7, 31))
        self.assertEqual(regime, "bull")
        self.assertEqual(meta.get("regime"), "bull")


if __name__ == "__main__":
    unittest.main()
