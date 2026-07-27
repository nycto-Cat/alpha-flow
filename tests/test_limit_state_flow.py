"""Tests for limit-up day caliber artifact handling."""

from __future__ import annotations

import unittest
from datetime import date, timedelta

import pandas as pd

from server.market.capital_flow import METHOD_THS, annotate_limit_state_meta
from server.market.quote_fields import (
    LIMIT_RELIABILITY_NOTE,
    SEALED_DIVERGENCE_NOTE,
    calc_limit_prices,
    detect_limit_state,
    is_st_name,
    limit_pct,
)
from server.research.flow_divergence import (
    DIR_UP_OUT,
    apply_limit_state_gate,
    detect_divergence_frame,
    detect_single_day_caliber_split,
)


class TestLimitPctAndDetect(unittest.TestCase):
    def test_st_and_board_pct(self) -> None:
        self.assertTrue(is_st_name("*ST宁科"))
        self.assertEqual(limit_pct("600000", "*ST宁科"), 0.05)
        self.assertEqual(limit_pct("300897", "山科智能"), 0.20)
        self.assertEqual(limit_pct("600519", "贵州茅台"), 0.10)
        up, _ = calc_limit_prices(12.45, "300897", "山科智能")
        self.assertAlmostEqual(up or 0, 14.94, places=2)

    def test_sealed_all_day(self) -> None:
        state = detect_limit_state(
            symbol="600000",
            name="测试",
            high=11.0,
            low=11.0,
            close=11.0,
            prev_close=10.0,
        )
        self.assertEqual(state, "sealed_all_day")

    def test_sealed_touch(self) -> None:
        # 300897 2026-07-27 shape
        state = detect_limit_state(
            symbol="300897",
            name="山科智能",
            high=14.94,
            low=12.46,
            close=14.94,
            prev_close=12.45,
        )
        self.assertEqual(state, "sealed")

    def test_not_sealed_when_not_at_limit(self) -> None:
        self.assertIsNone(
            detect_limit_state(
                symbol="600000",
                high=10.5,
                low=10.0,
                close=10.4,
                prev_close=10.0,
            )
        )


class TestAnnotateMeta(unittest.TestCase):
    def test_一字板_real_negative_marked_low(self) -> None:
        rows = [
            {
                "scope_key": "600001",
                "net_inflow": -1e7,
                "main_net_inflow": -1e7,
                "est_net_inflow": 5e8,
                "method": METHOD_THS,
                "meta": {"name": "测试一字"},
            }
        ]
        out = annotate_limit_state_meta(
            rows,
            ohlc_by_symbol={
                "600001": {"open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0}
            },
            prev_close_by_symbol={"600001": 10.0},
        )
        meta = out[0]["meta"]
        self.assertEqual(meta["limit_state"], "sealed_all_day")
        self.assertEqual(meta["real_reliability"], "low")
        self.assertEqual(meta["real_reliability_note"], LIMIT_RELIABILITY_NOTE)


class TestDivergenceLimitGate(unittest.TestCase):
    def test_skip_sealed_all_day_up_out(self) -> None:
        hit = detect_single_day_caliber_split(
            prev_close=10.0,
            close=12.0,
            main_net=-1e7,
            est_net=5e8,
        )
        self.assertIsNotNone(hit)
        gated = apply_limit_state_gate(hit, "sealed_all_day")
        self.assertIsNone(gated)

    def test_sealed_keeps_with_medium_note(self) -> None:
        hit = detect_single_day_caliber_split(
            prev_close=10.0,
            close=12.0,
            main_net=-1e7,
            est_net=5e8,
        )
        gated = apply_limit_state_gate(hit, "sealed")
        self.assertIsNotNone(gated)
        assert gated is not None
        self.assertEqual(gated["direction"], DIR_UP_OUT)
        self.assertIn(SEALED_DIVERGENCE_NOTE, gated["narrative"])
        self.assertEqual(gated["signal_confidence"], "medium")

    def test_frame_skips_一字板(self) -> None:
        base = date(2026, 7, 20)
        dates = [base + timedelta(days=i) for i in range(3)]
        flow_rows = [
            {
                "symbol": "600001",
                "trade_date": d,
                "net_inflow": -1e7,
                "main_net_inflow": -1e7,
                "est_net_inflow": 5e8,
                "method": "real_ths",
                "limit_state": "sealed_all_day" if i == 2 else None,
            }
            for i, d in enumerate(dates)
        ]
        close_rows = [
            {"symbol": "600001", "trade_date": dates[0], "close": 10.0},
            {"symbol": "600001", "trade_date": dates[1], "close": 10.1},
            {"symbol": "600001", "trade_date": dates[2], "close": 11.0},
        ]
        hits = detect_divergence_frame(
            pd.DataFrame(flow_rows), pd.DataFrame(close_rows), asof=dates[-1]
        )
        self.assertEqual(hits, [])


class Test300897Shape(unittest.TestCase):
    def test_actual_disk_shape_is_sealed_not_yizi(self) -> None:
        """回看 300897 当日盘口：触板封住，非一字。"""
        state = detect_limit_state(
            symbol="300897",
            name="山科智能",
            high=14.94,
            low=12.46,
            close=14.94,
            prev_close=12.45,
        )
        self.assertEqual(state, "sealed")
        rows = annotate_limit_state_meta(
            [
                {
                    "scope_key": "300897",
                    "net_inflow": -11402600.0,
                    "main_net_inflow": -11402600.0,
                    "est_net_inflow": 1e8,
                    "method": METHOD_THS,
                    "meta": {"name": "山科智能"},
                }
            ],
            ohlc_by_symbol={
                "300897": {"open": 12.52, "high": 14.94, "low": 12.46, "close": 14.94}
            },
            prev_close_by_symbol={"300897": 12.45},
        )
        meta = rows[0]["meta"]
        self.assertEqual(meta["limit_state"], "sealed")
        self.assertEqual(meta["real_reliability"], "low")
        self.assertIn("参考价值低", meta["real_reliability_note"])


if __name__ == "__main__":
    unittest.main()
