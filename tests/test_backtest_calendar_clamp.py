"""Qlib backtest end-date clamp (calendar boundary IndexError)."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

from server.plugins.backtest_engine import _clamp_end_for_qlib_calendar


class TestClampEndForQlib(unittest.TestCase):
    def test_clamps_last_calendar_day(self) -> None:
        cal = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]
        with patch(
            "server.research.date_window.load_trading_calendar",
            return_value=cal,
        ):
            end, prev = _clamp_end_for_qlib_calendar(date(2024, 1, 2), date(2024, 1, 4))
        self.assertEqual(end, date(2024, 1, 3))
        self.assertEqual(prev, date(2024, 1, 4))

    def test_no_clamp_when_before_last(self) -> None:
        cal = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]
        with patch(
            "server.research.date_window.load_trading_calendar",
            return_value=cal,
        ):
            end, prev = _clamp_end_for_qlib_calendar(date(2024, 1, 2), date(2024, 1, 3))
        self.assertEqual(end, date(2024, 1, 3))
        self.assertIsNone(prev)

    def test_too_short_raises(self) -> None:
        cal = [date(2024, 1, 2), date(2024, 1, 3)]
        with patch(
            "server.research.date_window.load_trading_calendar",
            return_value=cal,
        ):
            with self.assertRaises(RuntimeError):
                _clamp_end_for_qlib_calendar(date(2024, 1, 3), date(2024, 1, 3))


if __name__ == "__main__":
    unittest.main()
