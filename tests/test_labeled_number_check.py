"""Semantic labeled number_check: score/price/PE must match tool fields."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from server.core.guardrails import check_labeled_numbers, check_numbers
from server.core.orchestrator import _build_flow_composite_intersection
from server.core.tools import ToolResult


def _tr(data: dict, *, source: str = "plugin.factor_toolkit.rank_by_composite") -> ToolResult:
    return ToolResult(
        data=data,
        summary="test",
        source=source,
        data_asof=datetime.now(timezone.utc),
    )


class TestLabeledScoreCheck(unittest.TestCase):
    def test_fabricated_score_veto(self) -> None:
        tr = _tr({"ok": True, "long": [{"symbol": "600000", "score": 2.143, "rank": 1}]})
        issues = check_labeled_numbers("候选 600000 得分 95.43，值得关注", [tr])
        self.assertTrue(issues)
        self.assertTrue(any("score" in i.message for i in issues))
        self.assertTrue(any(i.severity == "veto" for i in issues))

    def test_correct_score_pass(self) -> None:
        tr = _tr({"ok": True, "long": [{"symbol": "600000", "score": 2.143, "rank": 1}]})
        issues = check_labeled_numbers("候选 600000 得分 2.143", [tr])
        self.assertEqual(issues, [])

    def test_score_cannot_borrow_market_cap(self) -> None:
        tr = _tr(
            {
                "ok": True,
                "long": [
                    {
                        "symbol": "600000",
                        "score": 1.2,
                        "total_market_cap_yi": 95.43,
                        "latest_close": 8.5,
                    }
                ],
            }
        )
        issues = check_labeled_numbers("综合得分:95.43", [tr])
        self.assertTrue(any("张冠李戴" in i.message for i in issues))

    def test_check_numbers_wires_labeled(self) -> None:
        tr = _tr({"ok": True, "long": [{"symbol": "600000", "score": 2.143}]})
        with patch("server.core.guardrails.get_settings") as gs:
            settings = MagicMock()
            settings.number_check_enabled = True
            gs.return_value = settings
            issues = check_numbers("得分 95.43", [tr], task_text="选股")
        self.assertTrue(any("score" in i.message or "张冠李戴" in i.message for i in issues))


class TestFlowCompositeIntersection(unittest.TestCase):
    def test_intersect_sorted_by_score(self) -> None:
        flow = _tr(
            {
                "ok": True,
                "scope": "stock",
                "top": [
                    {"scope_key": "600001", "net_inflow": 2e8, "method_label": "真实"},
                    {"scope_key": "600002", "net_inflow": 1e8, "method_label": "量价估算"},
                    {"scope_key": "600003", "net_inflow": 3e8, "method_label": "真实"},
                ],
            },
            source="plugin.capital_flow.capital_flow_rank",
        )
        comp = _tr(
            {
                "ok": True,
                "factors_used": [{"id": "f1"}],
                "long": [
                    {
                        "symbol": "600002",
                        "score": 3.5,
                        "name": "B",
                        "industry": "银行",
                        "latest_close": 5.1,
                    },
                    {
                        "symbol": "600001",
                        "score": 1.1,
                        "name": "A",
                        "industry": "银行",
                        "latest_close": 6.2,
                    },
                ],
            }
        )
        out = _build_flow_composite_intersection([flow, comp])
        items = out.data["items"]
        self.assertEqual([x["symbol"] for x in items], ["600002", "600001"])
        self.assertEqual(items[0]["score"], 3.5)
        self.assertIn("量价估算", items[0]["method_label"])
        self.assertNotIn("600003", [x["symbol"] for x in items])


if __name__ == "__main__":
    unittest.main()
