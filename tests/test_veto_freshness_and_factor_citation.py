"""VETO triple: asof_close reason filter, daily freshness boundary, factor citation pipeline."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from server.config import Settings
from server.core.freshness_policy import evaluate_tool_freshness, weekday_trading_days_behind
from server.core.guardrails import GateIssue, GateResult, check_factor_citation
from server.core.tools import ToolResult

CN = ZoneInfo("Asia/Shanghai")


class TestGateReasonVetoOnly(unittest.TestCase):
    def test_asof_close_info_not_in_reason(self) -> None:
        gate = GateResult(
            decision="pass",
            issues=[
                GateIssue(code="asof_close", message="最近收盘 07-24 15:00", severity="info"),
            ],
        )
        self.assertEqual(gate.reason, "PASS")
        self.assertNotIn("asof_close", gate.reason)
        self.assertNotIn("最近收盘", gate.reason)

    def test_veto_reason_excludes_info_warn(self) -> None:
        gate = GateResult(
            decision="veto",
            issues=[
                GateIssue(code="asof_close", message="最近收盘 07-24 15:00", severity="info"),
                GateIssue(code="factor_evaluation", message="缺少评估记录", severity="veto"),
                GateIssue(code="freshness", message="略旧", severity="warn"),
            ],
        )
        self.assertIn("factor_evaluation", gate.reason)
        self.assertNotIn("asof_close", gate.reason)
        self.assertNotIn("最近收盘", gate.reason)
        self.assertNotIn("略旧", gate.reason)


class TestDailyFreshnessBoundary(unittest.TestCase):
    def test_weekday_behind_fri_vs_thu_wed(self) -> None:
        # Friday close vs Thursday asof → behind=1; vs Wednesday → behind=2
        fri = datetime(2026, 7, 24, 15, 0, tzinfo=CN)
        thu = datetime(2026, 7, 23, 15, 0, tzinfo=CN)
        wed = datetime(2026, 7, 22, 15, 0, tzinfo=CN)
        self.assertEqual(weekday_trading_days_behind(thu, fri), 1)
        self.assertEqual(weekday_trading_days_behind(wed, fri), 2)

    def test_sat_query_thu_asof_tol1_no_veto(self) -> None:
        """Fri close then Sat query: asof=Thu (behind=1, tol=1) must not freshness-veto."""
        sat = datetime(2026, 7, 25, 10, 0, tzinfo=CN)
        fri_close = datetime(2026, 7, 24, 15, 0, tzinfo=CN)
        thu_asof = datetime(2026, 7, 23, 15, 0, tzinfo=CN)
        settings = Settings(freshness_daily_days=1)
        tr = ToolResult(
            data={},
            summary="kline",
            source="plugin.akshare.query_kline",
            data_asof=thu_asof.astimezone(timezone.utc),
            granularity="daily",
        )
        with (
            patch("server.core.freshness_policy.last_trading_close", return_value=fri_close),
            patch("server.core.freshness_policy.is_session_active", return_value=False),
        ):
            issues = evaluate_tool_freshness(tr, settings=settings, now=sat)
        codes = [i["code"] for i in issues]
        self.assertNotIn("freshness", codes)

    def test_sat_query_wed_asof_tol1_veto(self) -> None:
        """asof=Wed (behind=2, tol=1) must freshness-veto."""
        sat = datetime(2026, 7, 25, 10, 0, tzinfo=CN)
        fri_close = datetime(2026, 7, 24, 15, 0, tzinfo=CN)
        wed_asof = datetime(2026, 7, 22, 15, 0, tzinfo=CN)
        settings = Settings(freshness_daily_days=1)
        tr = ToolResult(
            data={},
            summary="kline",
            source="plugin.akshare.query_kline",
            data_asof=wed_asof.astimezone(timezone.utc),
            granularity="daily",
        )
        with (
            patch("server.core.freshness_policy.last_trading_close", return_value=fri_close),
            patch("server.core.freshness_policy.is_session_active", return_value=False),
        ):
            issues = evaluate_tool_freshness(tr, settings=settings, now=sat)
        vetos = [i for i in issues if i["code"] == "freshness" and i["severity"] == "veto"]
        self.assertEqual(len(vetos), 1)


class TestFactorCitationGate(unittest.TestCase):
    def test_icir_with_tool_evaluation_id_passes(self) -> None:
        text = "该因子 ICIR=0.45，判定因子有效。"
        issues = check_factor_citation(text, factor_evaluation_ids=["abcdef123456"])
        self.assertEqual(issues, [])

    def test_icir_without_any_id_vetoes(self) -> None:
        text = "该因子 ICIR=0.45，判定因子有效。"
        issues = check_factor_citation(text, factor_evaluation_ids=None)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].code, "factor_evaluation")
        self.assertEqual(issues[0].severity, "veto")

    def test_icir_with_text_citation_passes(self) -> None:
        text = "该因子 ICIR=0.45，[评估记录 abcdef123456]，判定因子有效。"
        issues = check_factor_citation(text, factor_evaluation_ids=None)
        self.assertEqual(issues, [])


class TestCollectEvaluationIds(unittest.TestCase):
    def test_walks_nested_tool_data(self) -> None:
        from server.core.orchestrator import _collect_evaluation_ids

        trs = [
            ToolResult(
                data={
                    "evaluation_id": "aaa111bbbbbb",
                    "items": [{"name": "f1", "evaluation_id": "ccc222dddddd"}],
                    "factors_used": [{"id": "x", "evaluation_id": None}],
                },
                summary="ok",
                source="plugin.factor_toolkit.evaluate_factor",
                data_asof=datetime.now(timezone.utc),
            )
        ]
        ids = _collect_evaluation_ids(trs)
        self.assertEqual(ids, ["aaa111bbbbbb", "ccc222dddddd"])


if __name__ == "__main__":
    unittest.main()
