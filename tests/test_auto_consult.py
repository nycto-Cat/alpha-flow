"""Tests for auto-trade expert consult + risk officer review."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from server.core.llm_schemas import RiskOfficerOutput, StrategyManagerDecision

from server.trading.auto_consult import (
    apply_risk_gate,
    apply_risk_unavailable,
    apply_risk_veto,
    format_expert_consult_block,
    review_decision,
    risk_review_label,
    run_expert_consult,
    RISK_STATUS_UNAVAILABLE,
)


class TestExpertConsultFormat(unittest.TestCase):
    def test_format_block_includes_summaries_and_ratings(self) -> None:
        consult = {
            "summaries": {"technical_analyst": "整体偏强"},
            "by_symbol": {
                "600519": {
                    "technical_analyst": {"rating": "bullish"},
                    "data_analyst": {"rating": "neutral"},
                }
            },
            "experts": [],
        }
        block = format_expert_consult_block(consult)
        self.assertIn("【专家会诊】", block)
        self.assertIn("technical_analyst: 整体偏强", block)
        self.assertIn("600519", block)
        self.assertIn("bullish", block)

    def test_format_block_disabled(self) -> None:
        block = format_expert_consult_block({"disabled": True})
        self.assertIn("会诊已关闭", block)

    def test_apply_veto_replaces_actions(self) -> None:
        decision = {
            "summary": "买入",
            "actions": [{"symbol": "600519", "side": "buy", "quantity_pct": 20, "rationale": "x" * 60}],
        }
        review = {"decision": "veto", "reason": "量纲错误", "flags": []}
        out = apply_risk_veto(decision, review)
        self.assertEqual(len(out["actions"]), 1)
        self.assertEqual(out["actions"][0]["side"], "hold")
        self.assertIn("风控官一票否决", out["actions"][0]["rationale"])
        self.assertIn("量纲错误", out["actions"][0]["rationale"])


class TestRunExpertConsult(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_experts_partial_failure(self) -> None:
        pool = {
            "items": [
                {
                    "symbol": "600519",
                    "score": 0.978,
                    "rank": 1,
                    "latest_close": 1500,
                    "support_ma5": 1480,
                    "pe": 25,
                    "pb": 8,
                    "market_cap": 2e12,
                    "industry": "白酒",
                    "name": "贵州茅台",
                    "flow_direction": "流入",
                    "net_inflow": 1e8,
                }
            ]
        }
        bundle = {"flow_divergence": {"data": {"items": []}}}

        async def _fake_expert(role_id, user, provider):  # noqa: ANN001
            if role_id == "data_analyst":
                return {"role_id": role_id, "opinions": [], "summary": "", "error": "fail"}
            return {
                "role_id": role_id,
                "opinions": [{"symbol": "600519", "rating": "bullish", "score": 70, "rationale": "ok", "cites": []}],
                "summary": f"{role_id} ok",
            }

        with (
            patch("server.trading.auto_consult._load_symbol_news", new=AsyncMock(return_value={"600519": []})),
            patch("server.trading.auto_consult._call_one_expert", side_effect=_fake_expert),
            patch("server.core.model_provider.ModelProvider", return_value=MagicMock()),
        ):
            consult = await run_expert_consult(pool, bundle)
        self.assertEqual(len(consult["experts"]), 4)
        self.assertIn("600519", consult["by_symbol"])
        self.assertIn("technical_analyst", consult["summaries"])
        self.assertEqual(consult["experts"][2].get("error"), "fail")

    async def test_llm_decide_includes_expert_block(self) -> None:
        from server.trading import auto_trade as at

        captured: dict[str, Any] = {}

        async def _fake_llm_json(prompt, schema, **_kw):  # noqa: ANN001
            captured["schema"] = schema
            captured["messages"] = prompt
            return StrategyManagerDecision(
                summary="hold",
                actions=[],
            )

        consult = {
            "summaries": {"technical_analyst": "偏强"},
            "by_symbol": {"600519": {"technical_analyst": {"rating": "bullish"}}},
            "experts": [],
        }

        with (
            patch("server.core.llm_json.llm_json", new=AsyncMock(side_effect=_fake_llm_json)),
            patch(
                "server.research.composite.enrich_prediction_market_fields",
                return_value={"_coverage": {"total": 0}},
            ),
        ):
            await at.llm_decide(
                {
                    "account": {"cash": 1, "total_assets": 1, "cumulative_pnl": 0},
                    "positions": [],
                    "expert_consult": consult,
                },
                {"current_return_pct": 0, "target_return_pct": 10, "time_progress": 0, "days_remaining": 90, "daily_return_needed_pct": 0},
                {"items": [{"symbol": "600519", "score": 0.978, "rank": 1, "latest_close": 1500, "support_ma5": 1480, "industry": "白酒", "name": "茅台", "flow_direction": "无数据"}]},
            )

        user = captured["messages"][1]["content"]
        system = captured["messages"][0]["content"]
        self.assertEqual(captured["schema"].__name__, "StrategyManagerDecision")
        self.assertIn("【专家会诊】", user)
        self.assertIn("technical_analyst: 偏强", user)
        self.assertIn("score=0.978", user)
        self.assertIn("综合专家意见", system)


class TestRiskReviewIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_veto_skips_trades(self) -> None:
        decision = {
            "summary": "买",
            "actions": [{"symbol": "600519", "side": "buy", "quantity_pct": 20, "rationale": "x" * 60}],
        }
        review = {"decision": "veto", "reason": "引用错误", "flags": []}
        out = apply_risk_veto(decision, review)
        self.assertEqual(out["actions"][0]["side"], "hold")
        self.assertIn("引用错误", out["actions"][0]["rationale"])

    async def test_run_auto_trade_wires_consult_and_veto(self) -> None:
        from server.trading import auto_trade as at

        consult = {"experts": [], "by_symbol": {}, "summaries": {"technical_analyst": "ok"}}
        llm_decision = {
            "summary": "试探",
            "actions": [{"symbol": "600519", "side": "buy", "quantity_pct": 10, "rationale": "x" * 60}],
        }

        with (
            patch.object(at.acfg, "get_auto_config", new=AsyncMock(return_value={"enabled": True, "min_interval_minutes": 0, "max_daily_orders": 0, "max_positions": 4, "max_position_pct": 40, "qty_pct_min": 5, "stop_loss_pct": -8, "take_profit_pct": 15, "mechanical_top_k": 4})),
            patch("server.plugins.akshare_bridge.is_cn_a_session", return_value=True),
            patch.object(at, "_latest_auto_log_created_at", new=AsyncMock(return_value=None)),
            patch.object(at, "collect_market_bundle", new=AsyncMock(return_value={"account": {"cash": 10000, "total_assets": 10000}, "positions": [], "rank_by_composite": {"data": {"long": []}}, "capital_flow_rank": {"data": {}}, "flow_divergence": {"data": {}}})),
            patch("server.trading.candidate_pool.build_candidate_pool", return_value={"symbols": ["600519"], "items": [{"symbol": "600519", "score": 0.5, "rank": 1, "latest_close": 10, "support_ma5": 9.8, "flow_direction": "无数据"}], "count": 1, "meta": {}}),
            patch.object(at.te, "ensure_mechanical_account", new=AsyncMock()),
            patch("server.trading.mechanical.run_mechanical_rebalance", new=AsyncMock(return_value={"executed": [], "top_k": 4})),
            patch.object(at, "_load_quotes", new=AsyncMock(return_value={"600519": {"name": "测试", "last": 10.0, "prev_close": 10.0, "change_pct": 0, "volume": 1e6, "suspended": False}})),
            patch.object(at, "_load_last_decision", new=AsyncMock(return_value=None)),
            patch("server.trading.auto_consult.run_expert_consult", new=AsyncMock(return_value=consult)),
            patch.object(at, "llm_decide", new=AsyncMock(return_value=llm_decision)),
            patch("server.trading.auto_consult.review_decision", new=AsyncMock(return_value={"decision": "veto", "reason": "测试否决", "flags": []})),
            patch.object(at.te, "list_orders", new=AsyncMock(return_value=[])),
            patch.object(at.acfg, "maybe_close_round_on_progress", new=AsyncMock(side_effect=lambda c, **_k: c)),
            patch.object(at.acfg, "progress_snapshot", return_value={"current_return_pct": 0, "target_return_pct": 10, "return_progress": 0, "time_progress": 0, "days_remaining": 90}),
            patch.object(at, "_persist_log", new=AsyncMock(return_value="log1")) as persist,
            patch.object(at, "_save_decision_card", new=AsyncMock(return_value="card1")),
            patch.object(at.te, "place_order", new=AsyncMock()) as place,
        ):
            result = await at.run_auto_trade(force=True)

        self.assertTrue(result.get("ok"))
        place.assert_not_called()
        self.assertEqual(result["decision"]["actions"][0]["side"], "hold")
        persist.assert_awaited()
        meta = persist.call_args.kwargs.get("meta_extra") or {}
        self.assertIn("expert_consult", meta)
        self.assertEqual(meta["risk_review"]["decision"], "veto")

    async def test_risk_officer_unavailable_fail_closed(self) -> None:
        from server.core.llm_schemas import RiskOfficerOutput
        from server.trading.auto_consult import apply_risk_gate

        decision = {
            "summary": "买",
            "actions": [{"symbol": "600519", "side": "buy", "quantity_pct": 20, "rationale": "x" * 60}],
        }
        review = {
            "decision": "unavailable",
            "status": RISK_STATUS_UNAVAILABLE,
            "reason": "timeout",
            "error_code": "llm_unavailable",
        }
        out = apply_risk_gate(decision, review)
        self.assertEqual(out["actions"][0]["side"], "hold")
        self.assertIn("fail-closed", out["actions"][0]["rationale"])
        self.assertEqual(risk_review_label(review), "风控不可用")

    async def test_review_decision_timeout_fail_closed(self) -> None:
        async def _slow(*_a, **_k):
            await asyncio.sleep(2)
            return RiskOfficerOutput(verdict="approve")

        with patch("server.trading.auto_consult.llm_json", new=AsyncMock(side_effect=_slow)):
            review = await review_decision(
                {"summary": "x", "actions": []},
                {},
                bundle={"account": {}},
                progress={},
                candidate_pool={"count": 0},
                timeout_s=0.05,
            )
        self.assertEqual(review["status"], RISK_STATUS_UNAVAILABLE)
        self.assertEqual(review["decision"], "unavailable")


if __name__ == "__main__":
    unittest.main()
