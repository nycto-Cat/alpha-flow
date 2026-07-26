"""Tests for volume-price divergence detection and stock flow summary."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd

from server.market.capital_flow import METHOD_EST, METHOD_THS, stock_flow_summary
from server.research.flow_divergence import (
    DIR_DOWN_IN,
    DIR_UP_OUT,
    detect_divergence_for_symbol,
    detect_divergence_frame,
    format_divergence_push_lines,
)


class TestDetectRules(unittest.TestCase):
    def test_price_up_flow_out(self) -> None:
        # 6 closes: +10% over 5 days; 5 days negative net
        closes = [100.0, 101, 102, 103, 105, 110.0]
        nets = [-1e8, -2e8, -1e8, -3e8, -1e8]
        hit = detect_divergence_for_symbol(closes=closes, nets=nets, methods=["estimate"] * 5)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit["direction"], DIR_UP_OUT)
        self.assertEqual(hit["view"], "看空")
        self.assertEqual(hit["severity"], "warn")
        self.assertLess(hit["net_inflow_5d"], 0)
        self.assertGreater(hit["price_chg_5d"], 5)

    def test_price_down_flow_in(self) -> None:
        closes = [100.0, 98, 96, 94, 92, 90.0]  # -10%
        nets = [1e8, 2e8, 1e8, 3e8, 1e8]
        hit = detect_divergence_for_symbol(closes=closes, nets=nets, methods=[METHOD_THS] * 5)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit["direction"], DIR_DOWN_IN)
        self.assertEqual(hit["view"], "看多")
        self.assertEqual(hit["method_label"], "真实")

    def test_skip_insufficient_sample(self) -> None:
        self.assertIsNone(
            detect_divergence_for_symbol(closes=[100, 110], nets=[-1, -1], methods=["estimate"] * 2)
        )

    def test_no_hit_when_aligned(self) -> None:
        closes = [100.0, 101, 102, 103, 105, 110.0]
        nets = [1e8, 2e8, 1e8, 3e8, 1e8]  # both up
        self.assertIsNone(detect_divergence_for_symbol(closes=closes, nets=nets))


class TestFrameAndPush(unittest.TestCase):
    def test_frame_detects_and_matches_hand(self) -> None:
        base = date(2026, 7, 20)
        dates = [base + timedelta(days=i) for i in range(6)]
        # A: price up, flow out
        flow_rows = []
        close_rows = []
        closes_a = [100, 101, 102, 103, 105, 110]
        nets_a = [-10.0, -20, -10, -30, -10, -5]
        for i, d in enumerate(dates):
            if i >= 1:  # 5 flow days ending on last
                flow_rows.append(
                    {
                        "symbol": "600000",
                        "trade_date": d,
                        "net_inflow": nets_a[i],
                        "main_net_inflow": None,
                        "est_net_inflow": nets_a[i],
                        "method": "estimate",
                    }
                )
            close_rows.append({"symbol": "600000", "trade_date": d, "close": closes_a[i]})
        flow_df = pd.DataFrame(flow_rows)
        close_df = pd.DataFrame(close_rows)
        hits = detect_divergence_frame(flow_df, close_df, asof=dates[-1])
        self.assertEqual(len(hits), 1)
        hand_chg = (110 / 100 - 1) * 100
        hand_net = sum(nets_a[-5:])
        self.assertAlmostEqual(hits[0]["price_chg_5d"], hand_chg, places=6)
        self.assertAlmostEqual(hits[0]["net_inflow_5d"], hand_net, places=6)
        self.assertEqual(hits[0]["direction"], DIR_UP_OUT)

    def test_push_lines(self) -> None:
        text = format_divergence_push_lines(
            [
                {
                    "symbol": "600000",
                    "direction_label": "价涨资出",
                    "price_chg_5d": 6.5,
                    "net_inflow_5d": -1e8,
                    "streak": 3,
                }
            ]
        )
        self.assertIn("量价背离", text)
        self.assertIn("600000", text)
        self.assertIn("价涨资出", text)


class TestStockFlowSummary(unittest.TestCase):
    def test_summary_fields(self) -> None:
        rows = []
        for i, net in enumerate([1, 2, -3, 4, 5, 6]):
            rows.append(
                SimpleNamespace(
                    net_inflow=float(net) * 1e8,
                    method=METHOD_EST if i < 3 else METHOD_THS,
                    main_net_inflow=None,
                    est_net_inflow=float(net) * 1e8,
                )
            )
        s = stock_flow_summary(rows)  # type: ignore[arg-type]
        self.assertAlmostEqual(s["net_5d"], (2 - 3 + 4 + 5 + 6) * 1e8)
        self.assertEqual(s["streak"], 3)  # last three positive
        self.assertEqual(s["streak_direction"], "inflow")
        self.assertEqual(s["method_label"], "真实")


if __name__ == "__main__":
    unittest.main()
