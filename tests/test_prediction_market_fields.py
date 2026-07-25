"""Prediction list market fields: name / last / MA5 support."""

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
            {"000001": {"name": "平安银行", "last": 11.2, "support_ma5": 11.0}},
        )
        self.assertEqual(items[0]["name"], "平安银行")
        self.assertEqual(items[0]["last"], 11.2)
        self.assertEqual(items[0]["support_ma5"], 11.0)

    def test_enrich_computes_ma5_from_daily(self) -> None:
        snap = MagicMock()
        snap.symbol = "600000"
        snap.name = "浦发银行"
        snap.latest = 10.5

        # newest first closes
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
            # first call: snapshots select; subsequent: daily closes
            if calls["n"] == 1:
                return _Result([snap])
            return _Result(closes)

        session = MagicMock()
        session.execute.side_effect = _execute
        session.__enter__ = lambda s: session
        session.__exit__ = lambda *a: None

        with (
            patch("server.market.instrument_registry.stock_name", return_value=None),
            patch("server.storage.db_sync.sync_session", return_value=session),
        ):
            out = enrich_prediction_market_fields(["600000"], as_of=date(2026, 7, 24))

        self.assertEqual(out["600000"]["name"], "浦发银行")
        self.assertEqual(out["600000"]["last"], 10.5)
        self.assertAlmostEqual(out["600000"]["support_ma5"], sum(closes) / 5)


if __name__ == "__main__":
    unittest.main()
