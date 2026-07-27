"""intersect_rankings + plausibility + plan date alignment."""

from __future__ import annotations

import unittest

from server.core.guardrails import check_plausibility
from server.core.orchestrator import OrchStep
from server.core.plan_validate import validate_composite_flow_dates
from server.core.tools import ToolResult
from server.research.rank_intersect import (
    compute_flow_composite_intersection,
    summarize_intersection,
)


class TestRankIntersect(unittest.TestCase):
    def test_missing_detail_not_zero_count(self) -> None:
        data = compute_flow_composite_intersection(
            {"ok": True, "scope": "stock", "top": [{"scope_key": "600001", "net_inflow": 1e8}]},
            {"ok": False, "skipped": True, "reason": "no factors", "long": []},
        )
        self.assertFalse(data["computable"])
        self.assertIsNone(data["count"])
        self.assertIn("无法计算", summarize_intersection(data))
        self.assertNotIn("交集 0 只", summarize_intersection(data))

    def test_empty_intersection_reports_sizes(self) -> None:
        data = compute_flow_composite_intersection(
            {
                "ok": True,
                "data_asof": "2026-07-24",
                "top": [{"scope_key": "600001", "net_inflow": 1e8, "method_label": "真实"}],
            },
            {
                "ok": True,
                "date": "2026-07-24",
                "factors_used": [],
                "long": [{"symbol": "600002", "score": 1.2, "rank": 1}],
            },
        )
        self.assertTrue(data["computable"])
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["flow_count"], 1)
        self.assertEqual(data["composite_count"], 1)
        self.assertIn("交集 0 只", summarize_intersection(data))


class TestPlausibility(unittest.TestCase):
    def test_icir_veto_above_20(self) -> None:
        issues = check_plausibility("平均|ICIR|=72.38，因子有效", [])
        self.assertTrue(any(i.severity == "veto" and "ICIR" in i.message for i in issues))

    def test_icir_warn_above_5(self) -> None:
        issues = check_plausibility("ICIR=6.2", [])
        self.assertTrue(any(i.severity == "warn" and "ICIR" in i.message for i in issues))

    def test_inflow_over_mcap_warn(self) -> None:
        tr = ToolResult(
            data={
                "items": [
                    {
                        "symbol": "600001",
                        "net_inflow": 1.2e10,  # 120亿
                        "total_market_cap": 1e10,  # 100亿 → 120%
                        "method_label": "量价估算",
                    }
                ]
            },
            summary="flow",
            source="plugin.capital_flow.capital_flow_rank",
        )
        issues = check_plausibility("参考工具数据", [tr])
        self.assertTrue(
            any(i.severity == "warn" and "占市值比例异常" in i.message for i in issues)
        )


class TestPlanDateAlignment(unittest.TestCase):
    def test_mismatched_dates_rejected(self) -> None:
        steps = [
            OrchStep(
                1,
                "flow",
                "data_analyst",
                "capital_flow_rank",
                {"scope": "stock", "end": "2026-07-20", "top_n": 50},
            ),
            OrchStep(
                2,
                "comp",
                "data_analyst",
                "rank_by_composite",
                {"top_n": 50, "date": "2026-07-24"},
            ),
        ]
        issues = validate_composite_flow_dates(steps)
        self.assertTrue(issues)
        self.assertEqual(issues[0].kind, "date_mismatch")

    def test_both_omitted_ok(self) -> None:
        steps = [
            OrchStep(1, "flow", "data_analyst", "capital_flow_rank", {"scope": "stock"}),
            OrchStep(2, "comp", "data_analyst", "rank_by_composite", {"top_n": 50}),
        ]
        self.assertEqual(validate_composite_flow_dates(steps), [])


if __name__ == "__main__":
    unittest.main()
