"""Unit tests for minute bar parsers / helpers (no live network)."""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

from server.market.minute_bars import (
    _parse_ths_data_blob,
    _parse_ts_compact,
    _tx_amount,
    bars_to_rows,
    to_ths_line_code,
)


class TestParsers(unittest.TestCase):
    def test_parse_ts_compact(self) -> None:
        self.assertEqual(_parse_ts_compact("202607271500"), datetime(2026, 7, 27, 15, 0))
        self.assertEqual(
            _parse_ts_compact("2026-07-27 14:30"), datetime(2026, 7, 27, 14, 30)
        )

    def test_ths_blob(self) -> None:
        blob = (
            "202607021030,384.55,388.00,383.30,387.32,4326782,1670505200.00,0.102,,,0;"
            "202607021100,387.31,390.99,386.00,388.00,1000000,388000000.00,0.05,,,0"
        )
        bars = _parse_ths_data_blob(blob)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0][0], datetime(2026, 7, 2, 10, 30))
        # volume 股 → 手
        self.assertAlmostEqual(bars[0][5], 43267.82, places=2)
        self.assertAlmostEqual(bars[0][6] or 0, 1670505200.0, places=0)

    def test_tx_amount(self) -> None:
        # 手 × 100 × 均价
        amt = _tx_amount(10.0, 11.0, 9.0, 10.0, 100.0)
        self.assertAlmostEqual(amt, 100.0 * 100.0 * 10.0, places=2)

    def test_ths_code(self) -> None:
        self.assertEqual(to_ths_line_code("300750"), "sz_300750")
        self.assertEqual(to_ths_line_code("600519"), "hs_600519")

    def test_bars_to_rows(self) -> None:
        bars = [(datetime(2026, 7, 27, 15, 0), 1.0, 2.0, 0.5, 1.5, 10.0, 1500.0)]
        rows = bars_to_rows("300750", "30", bars, source="minute.ths")
        self.assertEqual(rows[0]["symbol"], "300750")
        self.assertEqual(rows[0]["period"], "30")
        self.assertEqual(rows[0]["source"], "minute.ths")


class TestTxFetchMock(unittest.TestCase):
    def test_tx_parse_shape(self) -> None:
        from server.market.minute_bars import fetch_minute_bars_tx

        payload = {
            "data": {
                "sz300750": {
                    "m30": [
                        ["202607271500", "399.98", "400.00", "401.00", "399.40", "43074.00", {}, "10.11"],
                    ]
                }
            }
        }

        class _R:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return payload

        class _Client:
            def __init__(self, *a, **k) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get(self, *a, **k):
                return _R()

        with patch("server.market.minute_bars.httpx.Client", _Client):
            bars = fetch_minute_bars_tx("300750", "30")
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0][0], datetime(2026, 7, 27, 15, 0))
        self.assertAlmostEqual(bars[0][5], 43074.0)


if __name__ == "__main__":
    unittest.main()
