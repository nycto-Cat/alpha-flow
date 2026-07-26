"""Orchestrator capital-flow plan routing heuristics."""

from __future__ import annotations

import unittest

from server.core.orchestrator import (
    OrchStep,
    _capital_flow_default_plan,
    _detect_capital_flow_intent,
    _plan_covers_capital_flow,
    _default_plan,
)


class TestCapitalFlowPlanRoute(unittest.TestCase):
    TASK = "最近一周资金主要流入哪些行业、流出哪些行业？是轮动还是离场？"

    def test_detect_rank_and_rotation(self) -> None:
        intent = _detect_capital_flow_intent(self.TASK)
        self.assertIsNotNone(intent)
        assert intent is not None
        self.assertTrue(intent["need_rank"])
        self.assertTrue(intent["need_rotation"])
        self.assertEqual(intent["days"], 5)

    def test_default_plan_uses_cf_tools(self) -> None:
        steps = _default_plan(self.TASK)
        tools = {s.tool for s in steps}
        self.assertIn("capital_flow_rank", tools)
        self.assertTrue(tools & {"market_capital_trend", "capital_rotation"})
        self.assertNotIn("query_quote", tools)

    def test_reject_quote_only_plan(self) -> None:
        bad = [
            OrchStep(1, "行情", "data_analyst", "query_quote", {"symbol": "600519"}),
        ]
        self.assertFalse(_plan_covers_capital_flow(bad, self.TASK))

    def test_accept_cf_plan(self) -> None:
        good = _capital_flow_default_plan(self.TASK)
        self.assertIsNotNone(good)
        assert good is not None
        self.assertTrue(_plan_covers_capital_flow(good, self.TASK))

    def test_divergence_route(self) -> None:
        steps = _default_plan("有哪些价涨资出或量价背离迹象？")
        self.assertEqual(steps[0].tool, "query_flow_divergence")


if __name__ == "__main__":
    unittest.main()
