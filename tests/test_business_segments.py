"""Tests for business segment fetch/normalize."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

import pandas as pd

from server.market.business_segments import (
    _filter_periods,
    _parse_em_dataframe,
    summarize_for_consult,
    to_em_market_code,
)


class TestBusinessSegmentsParse(unittest.TestCase):
    def test_em_market_code(self) -> None:
        self.assertEqual(to_em_market_code("600519"), "SH600519")
        self.assertEqual(to_em_market_code("000001"), "SZ000001")
        self.assertEqual(to_em_market_code("300750"), "SZ300750")

    def test_parse_em_dataframe(self) -> None:
        df = pd.DataFrame(
            [
                {
                    "报告日期": date(2025, 12, 31),
                    "分类类型": "按产品分类",
                    "主营构成": "茅台酒",
                    "主营收入": 1.687746e11,
                    "收入比例": 0.999624,
                    "毛利率": 0.912274,
                }
            ]
        )
        rows = _parse_em_dataframe(df, source="em.akshare")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["segment_type"], "product")
        self.assertAlmostEqual(rows[0]["revenue_pct"], 99.9624, places=2)

    def test_filter_periods(self) -> None:
        rows = [
            {"report_period": date(2025, 12, 31)},
            {"report_period": date(2025, 6, 30)},
            {"report_period": date(2024, 12, 31)},
        ]
        out = _filter_periods(rows, periods=2)
        self.assertEqual(len(out), 2)

    def test_summarize_for_consult(self) -> None:
        s = summarize_for_consult(
            "600519",
            {
                "ok": True,
                "report_period": "2025-12-31",
                "source": "em.akshare",
                "items": [
                    {"segment_type": "product", "segment_name": "茅台酒", "revenue_pct": 99.96}
                ],
            },
        )
        self.assertIn("茅台酒", s)
        self.assertIn("em.akshare", s)

    @patch("server.market.business_segments._fetch_em_akshare")
    @patch("server.market.business_segments.run_chain")
    def test_fetch_failover_chain(self, mock_chain, mock_ak) -> None:
        from server.market.business_segments import fetch_business_segments

        mock_chain.return_value = (
            [{"report_period": date(2025, 12, 31), "segment_type": "product", "segment_name": "x", "revenue": 1.0, "revenue_pct": 100.0, "gross_margin": 0.5, "source": "em.akshare"}],
            "em.akshare",
        )
        rows, src, _ = fetch_business_segments("600519")
        self.assertEqual(src, "em.akshare")
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
