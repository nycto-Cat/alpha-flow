"""Unit tests for capital-flow pool: conservation, estimate fallback, multi-day rank."""

from __future__ import annotations

import unittest
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from server.market.capital_flow import (
    METHOD_EST,
    METHOD_THS,
    _normalize_real_rows,
    _to_yuan,
    aggregate_by_industry,
    aggregate_market,
    check_conservation,
    estimate_net_inflow,
    infer_external_label,
    merge_stock_rows,
)


class TestThsAmountParseAndMapping(unittest.TestCase):
    def test_cn_unit_to_yuan(self) -> None:
        self.assertAlmostEqual(_to_yuan("-1140.26万") or 0, -11402600.0, places=0)
        self.assertAlmostEqual(_to_yuan("10.47亿") or 0, 1.047e9, places=0)
        self.assertAlmostEqual(_to_yuan(1140.26) or 0, 11402600.0, places=0)  # bare=万元

    def test_normalize_净额_and_大单净额(self) -> None:
        import pandas as pd

        df = pd.DataFrame(
            [
                {
                    "股票代码": "300897",
                    "股票简称": "山科智能",
                    "流入资金": "3077.33万",
                    "流出资金": "4217.59万",
                    "净额": "-1140.26万",
                    "成交额": "1.2亿",
                },
                {
                    "股票代码": "300750",
                    "股票简称": "宁德时代",
                    "净额": "10.47亿",
                    "大单净额": "8.00亿",
                    "成交额": "100亿",
                },
            ]
        )
        rows = _normalize_real_rows(df, method=METHOD_THS, source="capital_flow.ths")
        by = {r["scope_key"]: r for r in rows}
        a = by["300897"]
        self.assertAlmostEqual(a["net_inflow"], -11402600.0, places=0)
        self.assertAlmostEqual(a["main_net_inflow"], -11402600.0, places=0)  # THS 无大单列→回退净额
        self.assertLess(a["net_inflow"], 0)  # 流入为正：涨停票净流出应为负
        b = by["300750"]
        self.assertAlmostEqual(b["net_inflow"], 1.047e9, places=0)
        self.assertAlmostEqual(b["main_net_inflow"], 8.0e8, places=0)
        self.assertGreater(b["net_inflow"], 0)


class TestEstimateAndLabel(unittest.TestCase):
    def test_estimate_sign(self) -> None:
        self.assertEqual(estimate_net_inflow(2.5, 1e8), 1e8)
        self.assertEqual(estimate_net_inflow(-1.2, 1e8), -1e8)
        self.assertEqual(estimate_net_inflow(0.0, 1e8), 0.0)
        self.assertEqual(estimate_net_inflow(None, 1e8), 0.0)

    def test_external_label_rules(self) -> None:
        self.assertEqual(
            infer_external_label(net_inflow=1e9, amount=2e11, amount_ma5=1e11),
            "入场",
        )
        self.assertEqual(
            infer_external_label(net_inflow=-1e9, amount=5e10, amount_ma5=1e11),
            "离场",
        )
        self.assertEqual(
            infer_external_label(net_inflow=1e9, amount=5e10, amount_ma5=1e11),
            "观望",
        )
        self.assertEqual(
            infer_external_label(net_inflow=-1e9, amount=2e11, amount_ma5=1e11),
            "观望",
        )


class TestConservationAndMerge(unittest.TestCase):
    def test_aggregate_conservation(self) -> None:
        universe = [
            {"symbol": "600000", "change_pct": 1.0, "turnover": 100.0, "industry": "银行", "name": "A"},
            {"symbol": "600001", "change_pct": -1.0, "turnover": 40.0, "industry": "银行", "name": "B"},
            {"symbol": "000001", "change_pct": 2.0, "turnover": 60.0, "industry": "地产", "name": "C"},
        ]
        # THS covers only first stock
        real = {
            "600000": {
                "scope_key": "600000",
                "net_inflow": 200.0,
                "main_net_inflow": 200.0,
                "method": METHOD_THS,
                "source": "capital_flow.ths",
                "meta": {"name": "A"},
            }
        }
        stocks = merge_stock_rows(universe, real)
        self.assertEqual(len(stocks), 3)
        # Real preferred
        self.assertEqual(stocks[0]["net_inflow"], 200.0)
        self.assertEqual(stocks[0]["method"], METHOD_THS)
        self.assertEqual(stocks[0]["est_net_inflow"], 100.0)
        # Estimate fallback — main_net must be None
        est_row = next(r for r in stocks if r["scope_key"] == "600001")
        self.assertEqual(est_row["method"], METHOD_EST)
        self.assertIsNone(est_row["main_net_inflow"])
        self.assertEqual(est_row["net_inflow"], -40.0)

        industries = aggregate_by_industry(stocks)
        market = aggregate_market(stocks)
        stock_sum = sum(float(r["net_inflow"]) for r in stocks)
        ind_sum = sum(float(r["net_inflow"]) for r in industries)
        cons = check_conservation(stock_sum, ind_sum, float(market["net_inflow"]))
        self.assertTrue(cons["ok"])
        self.assertAlmostEqual(stock_sum, ind_sum)
        self.assertAlmostEqual(stock_sum, float(market["net_inflow"]))

    def test_ths_fail_estimate_full_coverage(self) -> None:
        """降级路径：无真实源 → 全部 estimate，main_net_inflow 全 null。"""
        universe = [
            {"symbol": "600519", "change_pct": 1.5, "turnover": 1e9, "industry": "白酒", "name": "茅台"},
            {"symbol": "000858", "change_pct": -0.5, "turnover": 5e8, "industry": "白酒", "name": "五粮液"},
        ]
        stocks = merge_stock_rows(universe, {})
        self.assertTrue(all(r["method"] == METHOD_EST for r in stocks))
        self.assertTrue(all(r["main_net_inflow"] is None for r in stocks))
        market = aggregate_market(stocks)
        self.assertAlmostEqual(market["net_inflow"], 1e9 - 5e8)
        self.assertEqual(market["meta"]["real_coverage"], 0.0)


class TestRankMultiDay(unittest.IsolatedAsyncioTestCase):
    async def test_rank_sums_multiple_days(self) -> None:
        from server.market import capital_flow as cf

        class FakeRow:
            def __init__(self, key: str, td: date, net: float, method: str = METHOD_THS) -> None:
                self.scope = "industry"
                self.scope_key = key
                self.trade_date = td
                self.net_inflow = net
                self.amount = abs(net) * 2
                self.method = method
                self.main_net_inflow = None
                self.est_net_inflow = net
                self.gross_inflow = None
                self.gross_outflow = None
                self.source = "t"
                self.meta: dict[str, Any] = {}

        d1, d2, d3 = date(2026, 7, 23), date(2026, 7, 24), date(2026, 7, 25)
        rows = [
            FakeRow("银行", d1, 100),
            FakeRow("银行", d2, 50),
            FakeRow("银行", d3, 30),
            FakeRow("地产", d1, -20),
            FakeRow("地产", d2, -10),
            FakeRow("地产", d3, 5),
            FakeRow("白酒", d3, 200, METHOD_EST),
        ]

        class FakeResult:
            def __init__(self, value: Any) -> None:
                self._value = value

            def scalar_one_or_none(self) -> Any:
                return self._value

            def all(self) -> Any:
                return self._value

            def scalars(self) -> Any:
                m = MagicMock()
                m.all.return_value = self._value
                return m

        call_n = {"n": 0}

        async def fake_execute(stmt: Any) -> Any:
            call_n["n"] += 1
            n = call_n["n"]
            if n == 1:
                return FakeResult(d3)  # max date
            if n == 2:
                return FakeResult([(d3,), (d2,), (d1,)])  # last 3 dates
            return FakeResult(rows)

        fake_db = MagicMock()
        fake_db.execute = AsyncMock(side_effect=fake_execute)
        fake_db.__aenter__ = AsyncMock(return_value=fake_db)
        fake_db.__aexit__ = AsyncMock(return_value=None)
        session_factory = MagicMock(return_value=fake_db)

        with (
            patch.object(cf, "get_session_factory", return_value=session_factory),
            patch.object(cf, "resolve_real_since", new=AsyncMock(return_value=None)),
        ):
            data = await cf.rank_flow(scope="industry", days=3, top_n=10)

        self.assertTrue(data["ok"])
        by_key = {it["scope_key"]: it for it in data["items"]}
        self.assertAlmostEqual(by_key["银行"]["net_inflow"], 180.0)
        self.assertAlmostEqual(by_key["地产"]["net_inflow"], -25.0)
        self.assertAlmostEqual(by_key["白酒"]["net_inflow"], 200.0)
        self.assertTrue(data["has_estimate"])
        self.assertIn("估算", data["note"])
        self.assertIn("estimate_ratio", data)


class TestCumulativeAndRange(unittest.IsolatedAsyncioTestCase):
    async def test_cumulative_monotonic_and_keys_limit(self) -> None:
        from server.market import capital_flow as cf

        class FakeRow:
            def __init__(self, key: str, td: date, net: float, method: str = METHOD_EST) -> None:
                self.scope = "industry"
                self.scope_key = key
                self.trade_date = td
                self.net_inflow = net
                self.amount = abs(net) * 2
                self.method = method
                self.main_net_inflow = None
                self.est_net_inflow = net
                self.gross_inflow = None
                self.gross_outflow = None
                self.source = "t"
                self.meta: dict[str, Any] = {}

        d1, d2, d3 = date(2026, 7, 21), date(2026, 7, 22), date(2026, 7, 23)
        rows = [
            FakeRow("白酒", d1, 100),
            FakeRow("白酒", d2, -30),
            FakeRow("白酒", d3, 50),
            FakeRow("半导体", d1, 10),
            FakeRow("半导体", d2, 20),
            FakeRow("半导体", d3, 30),
        ]

        class FakeResult:
            def __init__(self, value: Any) -> None:
                self._value = value

            def scalar_one_or_none(self) -> Any:
                return self._value

            def all(self) -> Any:
                return self._value

            def scalars(self) -> Any:
                m = MagicMock()
                m.all.return_value = self._value
                return m

        async def fake_execute(_stmt: Any) -> Any:
            return FakeResult(rows)

        fake_db = MagicMock()
        fake_db.execute = AsyncMock(side_effect=fake_execute)
        fake_db.__aenter__ = AsyncMock(return_value=fake_db)
        fake_db.__aexit__ = AsyncMock(return_value=None)
        session_factory = MagicMock(return_value=fake_db)

        with (
            patch.object(cf, "get_session_factory", return_value=session_factory),
            patch.object(cf, "resolve_real_since", new=AsyncMock(return_value="2026-07-20")),
        ):
            data = await cf.cumulative_flow(
                "industry",
                ["白酒", "半导体"],
                start="2026-07-21",
                end="2026-07-23",
            )
            limited = await cf.cumulative_flow(
                "industry",
                [f"k{i}" for i in range(9)],
                start="2026-07-21",
                end="2026-07-23",
            )

        self.assertTrue(data["ok"])
        by_key = {it["key"]: it["points"] for it in data["items"]}
        Bai = [p["cumulative"] for p in by_key["白酒"]]
        self.assertEqual(Bai, [100.0, 70.0, 120.0])
        semi = [p["cumulative"] for p in by_key["半导体"]]
        self.assertEqual(semi, [10.0, 30.0, 60.0])
        self.assertEqual(data["estimate_ratio"], 1.0)
        self.assertFalse(limited["ok"])
        self.assertEqual(limited.get("code"), "keys_limit")

    async def test_rank_range_structure(self) -> None:
        from server.market import capital_flow as cf

        class FakeRow:
            def __init__(self, key: str, td: date, net: float, method: str = METHOD_THS) -> None:
                self.scope = "industry"
                self.scope_key = key
                self.trade_date = td
                self.net_inflow = net
                self.amount = 1e9
                self.method = method
                self.main_net_inflow = None
                self.est_net_inflow = net
                self.gross_inflow = None
                self.gross_outflow = None
                self.source = "t"
                self.meta: dict[str, Any] = {}

        d1, d2 = date(2026, 7, 22), date(2026, 7, 23)
        rows = [FakeRow("银行", d1, 100), FakeRow("银行", d2, 50, METHOD_EST)]

        class FakeResult:
            def __init__(self, value: Any) -> None:
                self._value = value

            def scalar_one_or_none(self) -> Any:
                return self._value

            def all(self) -> Any:
                return self._value

            def scalars(self) -> Any:
                m = MagicMock()
                m.all.return_value = self._value
                return m

        call_n = {"n": 0}

        async def fake_execute(_stmt: Any) -> Any:
            call_n["n"] += 1
            if call_n["n"] == 1:
                return FakeResult(d2)
            if call_n["n"] == 2:
                return FakeResult([(d1,), (d2,)])
            return FakeResult(rows)

        fake_db = MagicMock()
        fake_db.execute = AsyncMock(side_effect=fake_execute)
        fake_db.__aenter__ = AsyncMock(return_value=fake_db)
        fake_db.__aexit__ = AsyncMock(return_value=None)

        with (
            patch.object(cf, "get_session_factory", return_value=MagicMock(return_value=fake_db)),
            patch.object(cf, "resolve_real_since", new=AsyncMock(return_value=None)),
        ):
            data = await cf.rank_flow(
                scope="industry",
                start="2026-07-01",
                end="2026-07-23",
                top_n=10,
            )

        self.assertTrue(data["ok"])
        self.assertIn("estimate_ratio", data)
        self.assertIn("top", data)
        self.assertIn("bottom", data)
        self.assertEqual(data["items"][0]["scope_key"], "银行")
        self.assertAlmostEqual(data["items"][0]["net_inflow"], 150.0)
        self.assertEqual(data["items"][0]["method_label"], "真实")


class TestComputeMa5(unittest.TestCase):
    def test_ma5_available_mean_or_null(self) -> None:
        from server.market.capital_flow import compute_amount_ma5

        self.assertIsNone(compute_amount_ma5([]))
        self.assertIsNone(compute_amount_ma5([None, None]))
        self.assertAlmostEqual(compute_amount_ma5([10.0, 20.0, None]), 15.0)


class TestJobDegradedPath(unittest.IsolatedAsyncioTestCase):
    async def test_job_uses_estimate_when_ths_fails(self) -> None:
        from server.market import capital_flow as cf

        universe = [
            {"symbol": "600000", "change_pct": 1.0, "turnover": 1e8, "industry": "银行", "name": "A"},
            {"symbol": "600001", "change_pct": -1.0, "turnover": 2e8, "industry": "银行", "name": "B"},
        ]

        with (
            patch.object(cf, "resolve_trade_date", new=AsyncMock(return_value=date(2026, 7, 25))),
            patch.object(
                cf,
                "collect_real_source",
                return_value={
                    "ok": False,
                    "rows": [],
                    "method": None,
                    "source": None,
                    "error": "TimeoutError: ths",
                    "failover": {"sources": {"ths": {"fail_count": 1, "last_error": "timeout"}}},
                },
            ),
            patch.object(cf, "_load_daily_universe", new=AsyncMock(return_value=universe)),
            patch.object(cf, "upsert_capital_rows", new=AsyncMock(return_value=2)),
            patch.object(cf, "aggregate_boards_and_tags", new=AsyncMock(return_value=[])),
            patch.object(cf, "aggregate_day_from_stocks", new=AsyncMock(
                return_value={
                    "industry_rows": [
                        {
                            "scope": "industry",
                            "scope_key": "银行",
                            "net_inflow": -1e8,
                            "est_net_inflow": -1e8,
                            "amount": 3e8,
                            "method": METHOD_EST,
                            "source": "x",
                            "meta": {},
                        }
                    ],
                    "board_rows": [],
                    "market_row": {
                        "scope": "market",
                        "scope_key": "ALL",
                        "net_inflow": -1e8,
                        "est_net_inflow": -1e8,
                        "amount": 3e8,
                        "method": METHOD_EST,
                        "source": "x",
                        "meta": {"real_coverage": 0.0},
                    },
                    "external_row": {
                        "scope": "external",
                        "scope_key": "ALL",
                        "net_inflow": -1e8,
                        "est_net_inflow": -1e8,
                        "amount": 3e8,
                        "method": METHOD_EST,
                        "source": "x",
                        "meta": {"label": "观望"},
                    },
                    "agg_payloads": [],
                }
            )),
            patch.object(cf, "_upsert_source_status", new=AsyncMock()),
            patch.object(cf, "get_session_factory") as gf,
        ):
            fake_db = MagicMock()
            fake_db.execute = AsyncMock()
            fake_db.commit = AsyncMock()
            fake_db.__aenter__ = AsyncMock(return_value=fake_db)
            fake_db.__aexit__ = AsyncMock(return_value=None)
            gf.return_value = fake_db

            captured: list[list[dict[str, Any]]] = []

            async def capture_upsert(_td: date, payloads: list[dict[str, Any]], **_kw: Any) -> int:
                captured.append(payloads)
                return len(payloads)

            with patch.object(cf, "upsert_capital_rows", new=capture_upsert):
                result = await cf.run_capital_flow_job(trade_date=date(2026, 7, 25))

        self.assertTrue(result["ok"])
        self.assertFalse(result["real_ok"])
        self.assertEqual(result["real_coverage"], 0.0)
        self.assertTrue(result["has_estimate"])
        stock_payloads = captured[0]
        self.assertTrue(all(r["method"] == METHOD_EST for r in stock_payloads))
        self.assertTrue(all(r["main_net_inflow"] is None for r in stock_payloads))
        self.assertTrue(result["conservation"]["ok"])


if __name__ == "__main__":
    unittest.main()
