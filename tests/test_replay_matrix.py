"""Smoke tests for replay matrix comparison builder."""

from __future__ import annotations

import unittest

from server.trading.replay_matrix import _consistency_score, _window_metrics


class TestReplayMatrix(unittest.TestCase):
    def test_consistency_all_positive(self) -> None:
        rows = [
            {"excess_cumulative": 0.01, "expectancy_pct": 0.5},
            {"excess_cumulative": 0.02, "expectancy_pct": 0.3},
        ]
        c = _consistency_score(rows)
        self.assertTrue(c["all_excess_positive"])
        self.assertTrue(c["adoptable"])

    def test_window_metrics_payoff(self) -> None:
        m = _window_metrics(
            {
                "cumulative_return": -0.04,
                "excess_cumulative": 0.03,
                "trade_stats": {
                    "win_rate": 0.32,
                    "avg_win": 5.0,
                    "avg_loss": -2.5,
                    "expectancy_pct": -0.87,
                    "fee_ratio_pct": 3.64,
                    "closed_trades": 31,
                    "exit_reason_dist": {"expired": 20, "stop_loss": 9, "take_profit": 2},
                },
            }
        )
        self.assertAlmostEqual(m["payoff_ratio"], 2.0, places=2)
        self.assertEqual(m["closed_trades"], 31)


if __name__ == "__main__":
    unittest.main()
