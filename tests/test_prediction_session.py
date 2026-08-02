"""Prediction score_day calendar resolution + next-session preview tests."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from server.plugins.qlib_bridge import (
    is_data_update_window,
    prediction_stale_reason,
    resolve_prediction_score_day,
)
from server.research.composite import preview_next_prediction_session


def _cn(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=timezone(timedelta(hours=8)))


# Tue 2026-09-29, Wed 2026-09-30, Thu 2026-10-01 … Fri 2026-10-09 (National Day gap Oct 2–8)
_CAL = [
    date(2026, 9, 29),
    date(2026, 9, 30),
    date(2026, 10, 1),
    date(2026, 10, 9),
    date(2026, 10, 10),
]


class ResolveScoreDayTests(unittest.TestCase):
    def _days(self, start: date, end: date) -> list[date]:
        return [d for d in _CAL if start <= d <= end]

    def test_tuesday_morning_uses_previous_trading_day(self) -> None:
        with patch("server.plugins.qlib_bridge.load_trading_calendar_days", side_effect=self._days):
            sd = resolve_prediction_score_day(now=_cn(2026, 9, 30, 9, 0))
        self.assertEqual(sd, date(2026, 9, 29))

    def test_tuesday_after_close_uses_same_day_when_in_calendar(self) -> None:
        with patch("server.plugins.qlib_bridge.load_trading_calendar_days", side_effect=self._days):
            sd = resolve_prediction_score_day(now=_cn(2026, 9, 30, 16, 30))
        self.assertEqual(sd, date(2026, 9, 30))

    def test_post_holiday_first_day_morning_uses_last_pre_holiday_session(self) -> None:
        with patch("server.plugins.qlib_bridge.load_trading_calendar_days", side_effect=self._days):
            sd = resolve_prediction_score_day(now=_cn(2026, 10, 9, 9, 0))
        self.assertEqual(sd, date(2026, 10, 1))

    def test_old_weekday_logic_would_fail_post_holiday(self) -> None:
        from server.plugins.qlib_bridge import expected_qlib_coverage_date

        wrong = expected_qlib_coverage_date(now=_cn(2026, 10, 9, 9, 0))
        self.assertEqual(wrong, date(2026, 10, 8))
        with patch("server.plugins.qlib_bridge.load_trading_calendar_days", side_effect=self._days):
            sd = resolve_prediction_score_day(now=_cn(2026, 10, 9, 9, 0))
        self.assertNotEqual(sd, wrong)


class FreshnessMessageTests(unittest.TestCase):
    def test_update_window_message(self) -> None:
        msg = prediction_stale_reason(
            score_day=date(2026, 9, 30),
            cov_last=date(2026, 9, 29),
            now=_cn(2026, 9, 30, 17, 0),
        )
        self.assertIn("18:35", msg)
        self.assertIn("尚未入库", msg)

    def test_generic_stale_message(self) -> None:
        msg = prediction_stale_reason(
            score_day=date(2026, 9, 30),
            cov_last=date(2026, 9, 25),
            now=_cn(2026, 9, 30, 10, 0),
        )
        self.assertIn("数据覆盖至", msg)
        self.assertIn("请检查数据更新任务", msg)

    def test_is_data_update_window(self) -> None:
        self.assertTrue(is_data_update_window(_cn(2026, 9, 30, 16, 0)))
        self.assertTrue(is_data_update_window(_cn(2026, 9, 30, 18, 35)))
        self.assertFalse(is_data_update_window(_cn(2026, 9, 30, 18, 36)))
        self.assertFalse(is_data_update_window(_cn(2026, 9, 30, 10, 0)))


class NextSessionPreviewTests(unittest.TestCase):
    def test_preview_not_ready_during_update_window(self) -> None:
        with patch("server.plugins.qlib_bridge.load_trading_calendar_days", return_value=_CAL):
            with patch(
                "server.research.composite.resolve_prediction_score_day",
                return_value=date(2026, 9, 30),
            ):
                with patch(
                    "server.research.composite.next_trading_day",
                    return_value=date(2026, 10, 1),
                ):
                    with patch(
                        "server.research.composite.assert_qlib_fresh_for_prediction",
                        return_value=(False, "今日数据尚未入库（每日 18:35 自动更新），请稍后再生成", date(2026, 9, 29)),
                    ):
                        out = preview_next_prediction_session(now=_cn(2026, 9, 30, 17, 0))
        self.assertEqual(out["score_day"], "2026-09-30")
        self.assertEqual(out["target_date"], "2026-10-01")
        self.assertFalse(out["data_ready"])
        self.assertIn("18:35", out["reason"])

    def test_preview_ready(self) -> None:
        with patch(
            "server.research.composite.resolve_prediction_score_day",
            return_value=date(2026, 9, 29),
        ):
            with patch(
                "server.research.composite.next_trading_day",
                return_value=date(2026, 9, 30),
            ):
                with patch(
                    "server.research.composite.assert_qlib_fresh_for_prediction",
                    return_value=(True, "ok", date(2026, 9, 29)),
                ):
                    out = preview_next_prediction_session(now=_cn(2026, 9, 30, 9, 0))
        self.assertTrue(out["data_ready"])
        self.assertIsNone(out["reason"])
        self.assertEqual(out["score_day"], "2026-09-29")
        self.assertEqual(out["target_date"], "2026-09-30")


if __name__ == "__main__":
    unittest.main()
