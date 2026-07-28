"""Unit tests for minute bar parsers / helpers (no live network)."""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

from server.market.minute_bars import (
    _parse_ths_data_blob,
    _parse_ts_compact,
    _prev_close_from_snapshot,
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


class TestIntradaySpark(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from server.market.minute_bars import _SPARK_CACHE

        _SPARK_CACHE.clear()

    def test_prev_close_from_snapshot(self) -> None:
        self.assertAlmostEqual(_prev_close_from_snapshot(110.0, 10.0), 100.0)
        self.assertIsNone(_prev_close_from_snapshot(None, 10.0))
        self.assertIsNone(_prev_close_from_snapshot(100.0, None))

    async def test_query_intraday_spark_empty(self) -> None:
        from server.market.minute_bars import query_intraday_spark

        out = await query_intraday_spark([])
        self.assertEqual(
            out,
            {
                "trade_date": "",
                "items": {},
                "meta": {"db_n": 0, "live_n": 0, "empty_n": 0, "cached": False},
            },
        )

    async def test_query_intraday_spark_groups_bars(self) -> None:
        from datetime import date
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from server.market.minute_bars import query_intraday_spark

        bars = [
            SimpleNamespace(symbol="600519", ts=datetime(2026, 7, 28, 9, 35), close=100.0),
            SimpleNamespace(symbol="600519", ts=datetime(2026, 7, 28, 9, 40), close=101.0),
        ]
        snap = SimpleNamespace(symbol="600519", latest=101.0, change_pct=1.0)

        class _Scalars:
            def __init__(self, rows):
                self._rows = rows

            def all(self):
                return self._rows

        class _Result:
            def __init__(self, rows):
                self._rows = rows

            def scalars(self):
                return _Scalars(self._rows)

            def all(self):
                return self._rows

            def scalar_one_or_none(self):
                return self._rows

        call_idx = {"n": 0}

        async def _execute(stmt):
            call_idx["n"] += 1
            n = call_idx["n"]
            if n == 1:
                return _Result(bars)
            if n == 2:
                return _Result([snap])
            if n == 3:
                return _Result(date(2026, 7, 27))
            if n == 4:
                return _Result([("600519", 100.0)])
            return _Result([])

        db = MagicMock()
        db.execute = AsyncMock(side_effect=_execute)

        class _Ctx:
            async def __aenter__(self):
                return db

            async def __aexit__(self, *a):
                return False

        factory = MagicMock(return_value=_Ctx())
        tx_mock = MagicMock()

        with (
            patch("server.market.minute_bars.get_session_factory", return_value=factory),
            patch(
                "server.market.capital_flow.resolve_trade_date",
                new=AsyncMock(return_value=date(2026, 7, 28)),
            ),
            patch("server.market.minute_bars.fetch_minute_bars_tx", tx_mock),
        ):
            out = await query_intraday_spark(["600519"])

        self.assertEqual(out["trade_date"], "2026-07-28")
        self.assertIn("600519", out["items"])
        item = out["items"]["600519"]
        self.assertEqual(len(item["points"]), 2)
        self.assertEqual(item["points"][0]["t"], "09:35")
        self.assertAlmostEqual(item["prev_close"], 100.0)
        self.assertEqual(out["meta"]["db_n"], 1)
        self.assertEqual(out["meta"]["live_n"], 0)
        self.assertEqual(out["meta"]["empty_n"], 0)
        self.assertFalse(out["meta"]["cached"])
        tx_mock.assert_not_called()

    async def test_query_intraday_spark_live_fallback(self) -> None:
        from datetime import date
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from server.market.minute_bars import query_intraday_spark

        snap = SimpleNamespace(symbol="600519", latest=101.0, change_pct=1.0)
        live_bars = [
            (datetime(2026, 7, 28, 9, 35), 100.0, 101.0, 99.5, 100.5, 1000.0, None),
            (datetime(2026, 7, 28, 9, 40), 100.5, 101.5, 100.0, 101.0, 900.0, None),
        ]

        class _Scalars:
            def __init__(self, rows):
                self._rows = rows

            def all(self):
                return self._rows

        class _Result:
            def __init__(self, rows):
                self._rows = rows

            def scalars(self):
                return _Scalars(self._rows)

            def all(self):
                return self._rows

            def scalar_one_or_none(self):
                return self._rows

        call_idx = {"n": 0}

        async def _execute(stmt):
            call_idx["n"] += 1
            n = call_idx["n"]
            if n == 1:
                return _Result([])
            if n == 2:
                return _Result([snap])
            if n == 3:
                return _Result(date(2026, 7, 27))
            if n == 4:
                return _Result([("600519", 100.0)])
            return _Result([])

        db = MagicMock()
        db.execute = AsyncMock(side_effect=_execute)

        class _Ctx:
            async def __aenter__(self):
                return db

            async def __aexit__(self, *a):
                return False

        factory = MagicMock(return_value=_Ctx())

        with (
            patch("server.market.minute_bars.get_session_factory", return_value=factory),
            patch(
                "server.market.capital_flow.resolve_trade_date",
                new=AsyncMock(return_value=date(2026, 7, 28)),
            ),
            patch(
                "server.market.minute_bars.fetch_minute_bars_tx",
                return_value=live_bars,
            ) as tx_mock,
        ):
            out = await query_intraday_spark(["600519"])

        self.assertIn("600519", out["items"])
        self.assertEqual(len(out["items"]["600519"]["points"]), 2)
        self.assertEqual(out["items"]["600519"]["points"][0]["t"], "09:35")
        self.assertAlmostEqual(out["items"]["600519"]["points"][0]["c"], 100.5)
        self.assertEqual(out["meta"]["db_n"], 0)
        self.assertEqual(out["meta"]["live_n"], 1)
        self.assertEqual(out["meta"]["empty_n"], 0)
        tx_mock.assert_called_once_with("600519", "5")

    async def test_query_intraday_spark_live_failure_empty(self) -> None:
        from datetime import date
        from unittest.mock import AsyncMock, MagicMock

        from server.market.minute_bars import query_intraday_spark

        class _Scalars:
            def __init__(self, rows):
                self._rows = rows

            def all(self):
                return self._rows

        class _Result:
            def __init__(self, rows):
                self._rows = rows

            def scalars(self):
                return _Scalars(self._rows)

            def all(self):
                return self._rows

            def scalar_one_or_none(self):
                return self._rows

        call_idx = {"n": 0}

        async def _execute(stmt):
            call_idx["n"] += 1
            n = call_idx["n"]
            if n == 1:
                return _Result([])
            if n == 2:
                return _Result([])
            if n == 3:
                return _Result(date(2026, 7, 27))
            return _Result([])

        db = MagicMock()
        db.execute = AsyncMock(side_effect=_execute)

        class _Ctx:
            async def __aenter__(self):
                return db

            async def __aexit__(self, *a):
                return False

        factory = MagicMock(return_value=_Ctx())

        with (
            patch("server.market.minute_bars.get_session_factory", return_value=factory),
            patch(
                "server.market.capital_flow.resolve_trade_date",
                new=AsyncMock(return_value=date(2026, 7, 28)),
            ),
            patch(
                "server.market.minute_bars.fetch_minute_bars_tx",
                side_effect=RuntimeError("tx down"),
            ),
        ):
            out = await query_intraday_spark(["600519"])

        self.assertNotIn("600519", out["items"])
        self.assertEqual(out["meta"]["live_n"], 0)
        self.assertEqual(out["meta"]["empty_n"], 1)

    async def test_query_intraday_spark_cache_hit(self) -> None:
        from datetime import date
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from server.market.minute_bars import query_intraday_spark

        bars = [
            SimpleNamespace(symbol="600519", ts=datetime(2026, 7, 28, 9, 35), close=100.0),
        ]
        snap = SimpleNamespace(symbol="600519", latest=100.0, change_pct=0.0)

        class _Scalars:
            def __init__(self, rows):
                self._rows = rows

            def all(self):
                return self._rows

        class _Result:
            def __init__(self, rows):
                self._rows = rows

            def scalars(self):
                return _Scalars(self._rows)

            def all(self):
                return self._rows

            def scalar_one_or_none(self):
                return self._rows

        call_idx = {"n": 0}

        async def _execute(stmt):
            call_idx["n"] += 1
            n = call_idx["n"]
            if n == 1:
                return _Result(bars)
            if n == 2:
                return _Result([snap])
            if n == 3:
                return _Result(date(2026, 7, 27))
            if n == 4:
                return _Result([("600519", 100.0)])
            return _Result([])

        db = MagicMock()
        db.execute = AsyncMock(side_effect=_execute)

        class _Ctx:
            async def __aenter__(self):
                return db

            async def __aexit__(self, *a):
                return False

        factory = MagicMock(return_value=_Ctx())
        tx_mock = MagicMock()

        with (
            patch("server.market.minute_bars.get_session_factory", return_value=factory),
            patch(
                "server.market.capital_flow.resolve_trade_date",
                new=AsyncMock(return_value=date(2026, 7, 28)),
            ),
            patch("server.market.minute_bars.fetch_minute_bars_tx", tx_mock),
        ):
            first = await query_intraday_spark(["600519"])
            second = await query_intraday_spark(["600519"])

        self.assertFalse(first["meta"]["cached"])
        self.assertTrue(second["meta"]["cached"])
        self.assertEqual(first["items"], second["items"])
        self.assertEqual(call_idx["n"], 4)
        tx_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
