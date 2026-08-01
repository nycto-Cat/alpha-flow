"""Tests for close-matrix service and API."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient

from server.market.close_matrix import (
    build_symbol_rows,
    change_direction,
    is_all_symbols,
    parse_symbol_list,
    validate_date_range,
    _needs_kline_supplement,
    _resolve_display_name,
)
from server.market.index_daily import index_storage_symbol


class TestCloseMatrixLogic(unittest.TestCase):
    def test_change_direction(self) -> None:
        self.assertEqual(change_direction(10.5, 10.0), "up")
        self.assertEqual(change_direction(9.5, 10.0), "down")
        self.assertEqual(change_direction(10.0, 10.0), "flat")
        self.assertEqual(change_direction(None, 10.0), "nodata")
        self.assertEqual(change_direction(10.0, None), "nodata")

    def test_parse_symbol_list_filters_invalid(self) -> None:
        valid, invalid = parse_symbol_list("600519, bad, 000001.SZ")
        self.assertEqual(valid, ["600519", "000001"])
        self.assertEqual(invalid, ["bad"])

    def test_prev_close_skips_weekend(self) -> None:
        cal = [
            date(2026, 7, 24),
            date(2026, 7, 25),
            date(2026, 7, 28),
        ]
        closes = {
            "2026-07-24": 10.0,
            "2026-07-25": 10.5,
            "2026-07-28": 11.0,
        }
        row = build_symbol_rows("600519", "茅台", [date(2026, 7, 28)], cal, closes)
        mon = row["rows"][0]
        self.assertEqual(mon["prev_close"], 10.5)
        self.assertEqual(mon["change_direction"], "up")

    def test_first_day_uses_baseline_before_start(self) -> None:
        cal = [date(2026, 7, 24), date(2026, 7, 25), date(2026, 7, 28)]
        display = [date(2026, 7, 25)]
        closes = {"2026-07-24": 9.0, "2026-07-25": 9.5}
        row = build_symbol_rows("600519", "茅台", display, cal, closes)
        first = row["rows"][0]
        self.assertEqual(first["prev_close"], 9.0)
        self.assertEqual(first["change_direction"], "up")

    def test_nodata_when_close_missing(self) -> None:
        cal = [date(2026, 7, 24), date(2026, 7, 25)]
        row = build_symbol_rows("600519", "茅台", [date(2026, 7, 25)], cal, {})
        self.assertIsNone(row["rows"][0]["close"])
        self.assertEqual(row["rows"][0]["change_direction"], "nodata")

    def test_validate_range(self) -> None:
        with self.assertRaises(ValueError):
            validate_date_range(date(2026, 7, 31), date(2026, 7, 1))
        with self.assertRaises(ValueError):
            validate_date_range(date(2026, 1, 1), date(2026, 7, 1))

    def test_is_all_symbols(self) -> None:
        self.assertTrue(is_all_symbols(None))
        self.assertTrue(is_all_symbols(""))
        self.assertTrue(is_all_symbols("all"))
        self.assertFalse(is_all_symbols("600519"))

    def test_resolve_display_name_prefers_daily(self) -> None:
        self.assertEqual(_resolve_display_name("000001", "平安银行"), "平安银行")

    def test_resolve_display_name_falls_back_registry(self) -> None:
        name = _resolve_display_name("000001", "")
        self.assertEqual(name, "平安银行")

    def test_index_storage_symbol_dual_use(self) -> None:
        self.assertEqual(index_storage_symbol("000001", "sh000001"), "sh000001")
        self.assertEqual(index_storage_symbol("000688", "sh000688"), "sh000688")
        self.assertEqual(index_storage_symbol("000300", "sh000300"), "000300")

    def test_needs_kline_supplement(self) -> None:
        dates = {date(2026, 7, 24), date(2026, 7, 25), date(2026, 7, 28)}
        self.assertTrue(_needs_kline_supplement({}, dates))
        self.assertFalse(
            _needs_kline_supplement(
                {"2026-07-24": 10.0, "2026-07-25": 10.1, "2026-07-28": 10.2},
                dates,
            )
        )
        self.assertTrue(
            _needs_kline_supplement({"2026-07-24": 10.0}, dates),
        )


class TestCloseMatrixApi(unittest.IsolatedAsyncioTestCase):
    async def _client(self) -> AsyncClient:
        from server.main import app

        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    async def test_range_exceeds_422(self) -> None:
        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            resp = await client.get(
                                "/api/market/close-matrix",
                                params={
                                    "symbols": "600519",
                                    "start": "2026-01-01",
                                    "end": "2026-07-01",
                                },
                            )
        self.assertEqual(resp.status_code, 422)

    async def test_too_many_symbols_422(self) -> None:
        syms = ",".join(f"{600000 + i:06d}" for i in range(21))
        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            resp = await client.get(
                                "/api/market/close-matrix",
                                params={"symbols": syms, "start": "2026-07-01", "end": "2026-07-31"},
                            )
        self.assertEqual(resp.status_code, 422)

    async def test_matrix_with_mocked_db(self) -> None:
        cal = [date(2026, 7, 24), date(2026, 7, 25), date(2026, 7, 28), date(2026, 7, 29)]
        mock_closes = {"600519": {"2026-07-24": 10.0, "2026-07-25": 10.2, "2026-07-28": 10.0}}

        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            with patch(
                                "server.market.close_matrix.trading_days_between",
                                return_value=cal,
                            ):
                                with patch(
                                    "server.market.close_matrix._load_closes_bulk",
                                    new=AsyncMock(return_value=(mock_closes, {"600519": "贵州茅台"})),
                                ):
                                    with patch(
                                        "server.market.close_matrix._load_names",
                                        new=AsyncMock(return_value={"600519": "贵州茅台"}),
                                    ):
                                        resp = await client.get(
                                            "/api/market/close-matrix",
                                            params={
                                                "symbols": "600519,INVALID",
                                                "start": "2026-07-25",
                                                "end": "2026-07-28",
                                            },
                                        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("warnings", body)
        self.assertEqual(body["items"][0]["name"], "贵州茅台")
        rows = {r["trade_date"]: r for r in body["items"][0]["rows"]}
        self.assertEqual(rows["2026-07-28"]["change_direction"], "down")

    async def test_all_symbols_without_param(self) -> None:
        cal = [date(2026, 7, 24), date(2026, 7, 25)]
        mock_closes = {
            "600519": {"2026-07-24": 10.0, "2026-07-25": 10.1},
            "000001": {"2026-07-24": 5.0, "2026-07-25": 5.0},
        }

        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            with patch(
                                "server.market.close_matrix.trading_days_between",
                                return_value=cal,
                            ):
                                with patch(
                                    "server.market.close_matrix._count_distinct_symbols",
                                    new=AsyncMock(return_value=2),
                                ):
                                    with patch(
                                        "server.market.close_matrix._load_symbol_page",
                                        new=AsyncMock(return_value=["600519", "000001"]),
                                    ):
                                        with patch(
                                            "server.market.close_matrix._load_closes_bulk",
                                            new=AsyncMock(
                                                return_value=(
                                                    mock_closes,
                                                    {"600519": "贵州茅台", "000001": "平安银行"},
                                                )
                                            ),
                                        ):
                                            with patch(
                                                "server.market.close_matrix._load_names",
                                                new=AsyncMock(
                                                    return_value={"600519": "茅台", "000001": "平安银行"}
                                                ),
                                            ):
                                                resp = await client.get(
                                                    "/api/market/close-matrix",
                                                    params={"start": "2026-07-25", "end": "2026-07-25"},
                                                )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get("all_symbols"))
        self.assertEqual(body.get("symbol_count"), 2)
        self.assertEqual(len(body["items"]), 2)
        self.assertEqual(body["pagination"]["total"], 2)
        self.assertFalse(body["pagination"]["has_more"])

    async def test_dual_use_supplement_from_kline(self) -> None:
        cal = [date(2026, 7, 24), date(2026, 7, 25), date(2026, 7, 28)]
        mock_bars = [
            {"date": "2026-07-24", "close": 11.0},
            {"date": "2026-07-25", "close": 11.2},
            {"date": "2026-07-28", "close": 11.5},
        ]

        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            with patch(
                                "server.market.close_matrix.trading_days_between",
                                return_value=cal,
                            ):
                                with patch(
                                    "server.market.close_matrix._load_closes_bulk",
                                    new=AsyncMock(return_value=({"000001": {}}, {})),
                                ):
                                    with patch(
                                        "server.market.close_matrix.fetch_daily_hist_failover",
                                        return_value=(mock_bars, "em"),
                                    ):
                                        with patch(
                                            "server.market.close_matrix._persist_dual_use_stock_rows",
                                            new=AsyncMock(),
                                        ):
                                            with patch(
                                                "server.market.close_matrix._load_names",
                                                new=AsyncMock(return_value={"000001": "平安银行"}),
                                            ):
                                                resp = await client.get(
                                                    "/api/market/close-matrix",
                                                    params={
                                                        "symbols": "000001",
                                                        "start": "2026-07-25",
                                                        "end": "2026-07-28",
                                                    },
                                                )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["items"][0]["name"], "平安银行")
        rows = {r["trade_date"]: r for r in body["items"][0]["rows"]}
        self.assertEqual(rows["2026-07-25"]["close"], 11.2)
        self.assertEqual(rows["2026-07-28"]["change_direction"], "up")
