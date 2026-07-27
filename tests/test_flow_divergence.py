"""Tests for volume-price / volume-structure divergence detection."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd

from server.market.capital_flow import METHOD_EST, METHOD_THS, stock_flow_summary
from server.research.flow_divergence import (
    CALIBER_EST,
    CALIBER_REAL,
    DIR_DOWN_IN,
    DIR_UP_OUT,
    EST_UP_OUT_TEXT,
    detect_divergence_for_symbol,
    detect_divergence_frame,
    detect_single_day_caliber_split,
    format_divergence_push_lines,
    resolve_window_nets,
)


class TestResolveCaliber(unittest.TestCase):
    def test_prefer_main_when_all_present(self) -> None:
        nets, cal = resolve_window_nets(
            main_nets=[-1.0, -2.0, -3.0, -4.0, -5.0],
            est_nets=[1.0, 1.0, 1.0, 1.0, 1.0],
            net_inflows=[9.0, 9.0, 9.0, 9.0, 9.0],
        )
        self.assertEqual(cal, CALIBER_REAL)
        self.assertEqual(nets, [-1.0, -2.0, -3.0, -4.0, -5.0])

    def test_fallback_est_when_main_missing(self) -> None:
        nets, cal = resolve_window_nets(
            main_nets=[None, None, -1.0, -2.0, -3.0],
            est_nets=[-10.0, -20.0, -10.0, -30.0, -10.0],
            net_inflows=[0.0, 0.0, 0.0, 0.0, 0.0],
        )
        self.assertEqual(cal, CALIBER_EST)
        self.assertEqual(nets, [-10.0, -20.0, -10.0, -30.0, -10.0])


class TestDetectRules(unittest.TestCase):
    def test_real_price_up_flow_out(self) -> None:
        closes = [100.0, 101, 102, 103, 105, 110.0]
        nets = [-1e8, -2e8, -1e8, -3e8, -1e8]
        hit = detect_divergence_for_symbol(closes=closes, nets=nets, caliber=CALIBER_REAL)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit["direction"], DIR_UP_OUT)
        self.assertEqual(hit["direction_label"], "价涨资出")
        self.assertEqual(hit["view"], "看空")
        self.assertEqual(hit["severity"], "warn")
        self.assertEqual(hit["caliber"], CALIBER_REAL)
        self.assertEqual(hit["caliber_label"], "真实源")
        self.assertLess(hit["net_inflow_5d"], 0)
        self.assertGreater(hit["price_chg_5d"], 5)
        self.assertNotIn("出货", hit["narrative"])
        self.assertNotIn("派发", hit["narrative"])

    def test_est_price_up_downgraded(self) -> None:
        closes = [100.0, 101, 102, 103, 105, 110.0]
        nets = [-1e8, -2e8, -1e8, -3e8, -1e8]
        hit = detect_divergence_for_symbol(closes=closes, nets=nets, caliber=CALIBER_EST)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit["direction"], DIR_UP_OUT)
        self.assertEqual(hit["direction_label"], "量能结构偏弱")
        self.assertEqual(hit["view"], "关注")
        self.assertEqual(hit["severity"], "info")
        self.assertEqual(hit["caliber"], CALIBER_EST)
        self.assertEqual(hit["narrative"], EST_UP_OUT_TEXT)
        self.assertNotIn("出货", hit["narrative"])
        self.assertNotIn("派发", hit["narrative"])

    def test_real_price_down_flow_in(self) -> None:
        closes = [100.0, 98, 96, 94, 92, 90.0]
        nets = [1e8, 2e8, 1e8, 3e8, 1e8]
        hit = detect_divergence_for_symbol(closes=closes, nets=nets, caliber=CALIBER_REAL)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit["direction"], DIR_DOWN_IN)
        self.assertEqual(hit["view"], "看多")
        self.assertEqual(hit["caliber_label"], "真实源")
        self.assertEqual(hit["method_label"], "真实源")

    def test_skip_insufficient_sample(self) -> None:
        self.assertIsNone(
            detect_divergence_for_symbol(
                closes=[100, 110], nets=[-1, -1], caliber=CALIBER_EST
            )
        )

    def test_no_hit_when_aligned(self) -> None:
        closes = [100.0, 101, 102, 103, 105, 110.0]
        nets = [1e8, 2e8, 1e8, 3e8, 1e8]
        self.assertIsNone(
            detect_divergence_for_symbol(closes=closes, nets=nets, caliber=CALIBER_REAL)
        )


class TestSingleDayCaliberSplit(unittest.TestCase):
    def test_limit_up_main_out_est_in(self) -> None:
        hit = detect_single_day_caliber_split(
            prev_close=10.0,
            close=12.0,  # +20%
            main_net=-1.14e7,
            est_net=8.5e8,
        )
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit["direction"], DIR_UP_OUT)
        self.assertEqual(hit["direction_label"], "价涨资出")
        self.assertEqual(hit["caliber"], CALIBER_REAL)
        self.assertEqual(hit["caliber_label"], "真实源")
        self.assertTrue(hit["caliber_split"])
        self.assertEqual(hit["window"], "1d")
        self.assertAlmostEqual(hit["net_inflow_5d"], -1.14e7)

    def test_skip_same_sign(self) -> None:
        self.assertIsNone(
            detect_single_day_caliber_split(
                prev_close=10.0,
                close=12.0,
                main_net=-1e7,
                est_net=-2e7,
            )
        )


class TestFrameAndPush(unittest.TestCase):
    def test_frame_est_caliber_and_soft_label(self) -> None:
        base = date(2026, 7, 20)
        dates = [base + timedelta(days=i) for i in range(6)]
        flow_rows = []
        close_rows = []
        closes_a = [100, 101, 102, 103, 105, 110]
        nets_a = [-10.0, -20, -10, -30, -10, -5]
        for i, d in enumerate(dates):
            if i >= 1:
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
        hits = detect_divergence_frame(
            pd.DataFrame(flow_rows), pd.DataFrame(close_rows), asof=dates[-1]
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["caliber"], CALIBER_EST)
        self.assertEqual(hits[0]["direction"], DIR_UP_OUT)
        self.assertEqual(hits[0]["severity"], "info")
        self.assertEqual(hits[0]["direction_label"], "量能结构偏弱")
        self.assertAlmostEqual(hits[0]["price_chg_5d"], (110 / 100 - 1) * 100, places=6)
        self.assertAlmostEqual(hits[0]["net_inflow_5d"], sum(nets_a[-5:]), places=6)

    def test_frame_real_main_preferred(self) -> None:
        base = date(2026, 7, 20)
        dates = [base + timedelta(days=i) for i in range(6)]
        flow_rows = []
        close_rows = []
        closes_a = [100, 101, 102, 103, 105, 110]
        main_a = [-100.0, -200, -100, -300, -100, -50]
        est_a = [999.0, 999, 999, 999, 999, 999]  # would NOT diverge if used
        for i, d in enumerate(dates):
            if i >= 1:
                flow_rows.append(
                    {
                        "symbol": "600519",
                        "trade_date": d,
                        "net_inflow": est_a[i],
                        "main_net_inflow": main_a[i],
                        "est_net_inflow": est_a[i],
                        "method": "ths",
                    }
                )
            close_rows.append({"symbol": "600519", "trade_date": d, "close": closes_a[i]})
        hits = detect_divergence_frame(
            pd.DataFrame(flow_rows), pd.DataFrame(close_rows), asof=dates[-1]
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["caliber"], CALIBER_REAL)
        self.assertEqual(hits[0]["severity"], "warn")
        self.assertEqual(hits[0]["direction_label"], "价涨资出")
        self.assertAlmostEqual(hits[0]["net_inflow_5d"], sum(main_a[-5:]), places=6)

    def test_frame_single_day_caliber_split(self) -> None:
        """价涨停 + 主力净流出 + 估算流入 → 即使 5 日窗口不背离也命中。"""
        base = date(2026, 7, 20)
        dates = [base + timedelta(days=i) for i in range(3)]
        flow_rows = [
            {
                "symbol": "300897",
                "trade_date": dates[0],
                "net_inflow": 1e7,
                "main_net_inflow": 1e7,
                "est_net_inflow": 1e7,
                "method": "real_ths",
            },
            {
                "symbol": "300897",
                "trade_date": dates[1],
                "net_inflow": 1e7,
                "main_net_inflow": 1e7,
                "est_net_inflow": 1e7,
                "method": "real_ths",
            },
            {
                "symbol": "300897",
                "trade_date": dates[2],
                "net_inflow": -1.14e7,
                "main_net_inflow": -1.14e7,
                "est_net_inflow": 5e8,  # 涨停量价估算为正
                "method": "real_ths",
            },
        ]
        close_rows = [
            {"symbol": "300897", "trade_date": dates[0], "close": 10.0},
            {"symbol": "300897", "trade_date": dates[1], "close": 10.1},
            {"symbol": "300897", "trade_date": dates[2], "close": 12.12},  # ~20%
        ]
        hits = detect_divergence_frame(
            pd.DataFrame(flow_rows), pd.DataFrame(close_rows), asof=dates[-1]
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["direction_label"], "价涨资出")
        self.assertEqual(hits[0]["caliber_label"], "真实源")
        self.assertTrue(hits[0]["caliber_split"])
        self.assertEqual(hits[0]["window"], "1d")

    def test_push_lines_show_caliber(self) -> None:
        text = format_divergence_push_lines(
            [
                {
                    "symbol": "600000",
                    "direction_label": "量能结构偏弱",
                    "caliber_label": "量能估算",
                    "price_chg_5d": 6.5,
                    "net_inflow_5d": -1e8,
                    "streak": 3,
                }
            ]
        )
        self.assertIn("量能估算", text)
        self.assertIn("600000", text)
        self.assertIn("量能结构偏弱", text)
        self.assertNotIn("出货", text)
        self.assertNotIn("派发", text)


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
        self.assertEqual(s["streak"], 3)
        self.assertEqual(s["streak_direction"], "inflow")
        self.assertEqual(s["method_label"], "真实")

    def test_summary_caliber_split(self) -> None:
        rows = [
            SimpleNamespace(
                net_inflow=-1.14e7,
                method=METHOD_THS,
                main_net_inflow=-1.14e7,
                est_net_inflow=8.5e8,
            )
        ]
        s = stock_flow_summary(rows)  # type: ignore[arg-type]
        self.assertTrue(s["caliber_split"])
        self.assertAlmostEqual(s["latest_net_inflow"], -1.14e7)
        self.assertAlmostEqual(s["latest_est_net_inflow"], 8.5e8)


if __name__ == "__main__":
    unittest.main()
