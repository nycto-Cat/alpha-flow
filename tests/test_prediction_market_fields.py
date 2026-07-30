"""Prediction list market fields: name / last / MA5 / mcap / pe + industry fallback."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from server.research.composite import (
    _attach_market_fields,
    enrich_prediction_market_fields,
    format_prediction_table,
)


class TestPredictionMarketFields(unittest.TestCase):
    def test_format_table_includes_name_price_ma5(self) -> None:
        result = {
            "ok": True,
            "skipped": False,
            "date": "2026-07-24",
            "target_date": "2026-07-25",
            "factors_used": [{"id": "f1"}],
            "factors_dropped_corr": [],
            "mean_abs_icir": 0.12,
            "long": [
                {
                    "symbol": "600519",
                    "name": "贵州茅台",
                    "last": 1500.5,
                    "support_ma5": 1488.2,
                    "score": 1.234,
                    "rank": 1,
                    "contributions": [{"name": "动量", "contrib": 0.5}],
                }
            ],
            "short": [],
        }
        table = format_prediction_table(result)
        self.assertIn("名称", table)
        self.assertIn("5日支撑", table)
        self.assertIn("贵州茅台", table)
        self.assertIn("1500.50", table)
        self.assertIn("1488.20", table)

    def test_attach_market_fields(self) -> None:
        items = [{"symbol": "000001", "score": 1.0}]
        _attach_market_fields(
            items,
            {
                "000001": {
                    "name": "平安银行",
                    "last": 11.2,
                    "support_ma5": 11.0,
                    "total_market_cap": 2.5e11,
                    "pe": 5.5,
                    "pb": 0.8,
                    "fields_missing": [],
                }
            },
        )
        self.assertEqual(items[0]["name"], "平安银行")
        self.assertEqual(items[0]["last"], 11.2)
        self.assertEqual(items[0]["support_ma5"], 11.0)
        self.assertEqual(items[0]["market_cap"], 2.5e11)
        self.assertEqual(items[0]["pe"], 5.5)

    def test_enrich_full_snapshot_fields(self) -> None:
        snap = MagicMock()
        snap.symbol = "600000"
        snap.name = "浦发银行"
        snap.industry = "银行"
        snap.latest = 10.5
        snap.total_market_cap = 3.0e11
        snap.circ_market_cap = 2.0e11
        snap.pe = 6.2
        snap.pb = 0.55
        snap.snapshot_time = None

        closes = [10.0, 10.2, 10.4, 10.6, 10.8]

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

        calls = {"n": 0}

        def _execute(stmt):  # noqa: ANN001
            calls["n"] += 1
            if calls["n"] == 1:
                return _Result([snap])
            return _Result(closes)

        session = MagicMock()
        session.execute.side_effect = _execute
        session.__enter__ = lambda s: session
        session.__exit__ = lambda *a: None

        with (
            patch("server.market.instrument_registry.stock_name", return_value=None),
            patch("server.market.industry_map.load_industry_map", return_value={}),
            patch("server.storage.db_sync.sync_session", return_value=session),
        ):
            out = enrich_prediction_market_fields(["600000"], as_of=date(2026, 7, 24))

        row = out["600000"]
        self.assertEqual(row["name"], "浦发银行")
        self.assertEqual(row["industry"], "银行")
        # as_of set → PIT daily close overrides live snapshot
        self.assertEqual(row["last"], 10.0)
        self.assertEqual(row["latest_close"], 10.0)
        self.assertEqual(row["total_market_cap"], 3.0e11)
        self.assertEqual(row["pe"], 6.2)
        self.assertEqual(row["fields_missing"], [])
        cov = out["_coverage"]
        self.assertEqual(cov["total"], 1)
        self.assertEqual(cov["industry_n"], 1)
        self.assertEqual(cov["mcap_n"], 1)
        self.assertEqual(cov["pe_n"], 1)

    def test_enrich_industry_map_fallback(self) -> None:
        snap = MagicMock()
        snap.symbol = "600000"
        snap.name = "浦发银行"
        snap.industry = ""
        snap.latest = 10.5
        snap.total_market_cap = None
        snap.circ_market_cap = None
        snap.pe = None
        snap.pb = None
        snap.snapshot_time = None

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

        calls = {"n": 0}

        def _execute(stmt):  # noqa: ANN001
            calls["n"] += 1
            if calls["n"] == 1:
                return _Result([snap])
            return _Result([])

        session = MagicMock()
        session.execute.side_effect = _execute
        session.__enter__ = lambda s: session
        session.__exit__ = lambda *a: None

        with (
            patch("server.market.instrument_registry.stock_name", return_value=None),
            patch(
                "server.market.industry_map.load_industry_map",
                return_value={"600000": "银行"},
            ),
            patch("server.storage.db_sync.sync_session", return_value=session),
        ):
            out = enrich_prediction_market_fields(["600000"], as_of=date(2026, 7, 24))

        self.assertEqual(out["600000"]["industry"], "银行")
        self.assertIn("total_market_cap", out["600000"]["fields_missing"])
        self.assertIn("pe", out["600000"]["fields_missing"])

    def test_enrich_all_missing(self) -> None:
        class _Scalars:
            def all(self):
                return []

        class _Result:
            def scalars(self):
                return _Scalars()

        session = MagicMock()
        session.execute.return_value = _Result()
        session.__enter__ = lambda s: session
        session.__exit__ = lambda *a: None

        with (
            patch("server.market.instrument_registry.stock_name", return_value=None),
            patch("server.market.industry_map.load_industry_map", return_value={}),
            patch("server.storage.db_sync.sync_session", return_value=session),
        ):
            out = enrich_prediction_market_fields(["600000"], as_of=date(2026, 7, 24))

        row = out["600000"]
        self.assertIsNone(row["name"])
        self.assertIsNone(row["industry"])
        self.assertIsNone(row["total_market_cap"])
        self.assertEqual(
            set(row["fields_missing"]),
            {"name", "industry", "latest_close", "total_market_cap", "pe"},
        )

    def test_enrich_computes_ma5_from_daily(self) -> None:
        snap = MagicMock()
        snap.symbol = "600000"
        snap.name = "浦发银行"
        snap.industry = ""
        snap.latest = 10.5
        snap.total_market_cap = None
        snap.circ_market_cap = None
        snap.pe = None
        snap.pb = None
        snap.snapshot_time = None

        closes = [10.0, 10.2, 10.4, 10.6, 10.8]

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

        calls = {"n": 0}

        def _execute(stmt):  # noqa: ANN001
            calls["n"] += 1
            if calls["n"] == 1:
                return _Result([snap])
            return _Result(closes)

        session = MagicMock()
        session.execute.side_effect = _execute
        session.__enter__ = lambda s: session
        session.__exit__ = lambda *a: None

        with (
            patch("server.market.instrument_registry.stock_name", return_value=None),
            patch("server.market.industry_map.load_industry_map", return_value={}),
            patch("server.storage.db_sync.sync_session", return_value=session),
        ):
            out = enrich_prediction_market_fields(["600000"], as_of=date(2026, 7, 24))

        self.assertEqual(out["600000"]["name"], "浦发银行")
        self.assertEqual(out["600000"]["last"], 10.0)
        self.assertEqual(out["600000"]["latest_close"], 10.0)
        self.assertAlmostEqual(out["600000"]["support_ma5"], sum(closes) / 5)


class TestCandidatePoolEnrich(unittest.TestCase):
    def test_pool_transmits_mcap_pe_flow(self) -> None:
        from server.trading.candidate_pool import build_candidate_pool

        bundle = {
            "rank_by_composite": {
                "data": {
                    "long": [
                        {
                            "symbol": "600519",
                            "score": 2.0,
                            "rank": 1,
                            "name": "茅台",
                            "industry": "白酒",
                            "market_cap": 2e12,
                            "pe": 30.0,
                            "support_ma5": 1400.0,
                            "latest_close": 1500.0,
                        },
                        {
                            "symbol": "000002",
                            "score": 1.0,
                            "rank": 2,
                            "name": "万科",
                            "industry": None,
                            "market_cap": None,
                            "pe": None,
                        },
                    ]
                }
            },
            "capital_flow_rank": {
                "data": {
                    "top": [{"scope_key": "600519", "net_inflow": 1e8}],
                    "bottom": [],
                }
            },
            "flow_divergence": {"data": {"items": []}},
        }
        pool = build_candidate_pool(bundle)
        by_sym = {x["symbol"]: x for x in pool["items"]}
        self.assertIn("600519", by_sym)
        self.assertEqual(by_sym["600519"]["market_cap"], 2e12)
        self.assertEqual(by_sym["600519"]["pe"], 30.0)
        self.assertEqual(by_sym["600519"]["support_ma5"], 1400.0)
        self.assertEqual(by_sym["600519"]["flow_direction"], "流入")
        self.assertEqual(by_sym["600519"]["net_inflow"], 1e8)
        # 000002 kept (not outflow) with 无数据 flow
        self.assertIn("000002", by_sym)
        self.assertEqual(by_sym["000002"]["flow_direction"], "无数据")
        self.assertIsNone(by_sym["000002"]["net_inflow"])
        self.assertEqual(pool["meta"]["industry_n"], 1)
        self.assertEqual(pool["meta"]["mcap_n"], 1)
        self.assertEqual(pool["meta"]["flow_n"], 1)


if __name__ == "__main__":
    unittest.main()
