"""Tests for replay LLM decision layer and as-of firewall."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from server.trading.llm_decision_parse import parse_llm_decision
from server.trading.replay_llm import (
    assert_context_firewall,
    knowledge_contamination_risk,
    llm_decision_to_targets,
    parse_knowledge_cutoff,
)
from server.trading.signal_replay import SimPortfolio, SimPosition


class TestKnowledgeCutoff(unittest.TestCase):
    def test_contamination_before_cutoff(self) -> None:
        cutoff = parse_knowledge_cutoff()
        self.assertTrue(knowledge_contamination_risk(date(2024, 1, 1)))
        self.assertFalse(knowledge_contamination_risk(cutoff))


class TestContextFirewall(unittest.TestCase):
    def test_rejects_future_news(self) -> None:
        as_of = date(2026, 1, 15)
        bundle = {
            "trade_date": as_of.isoformat(),
            "rank_by_composite": {"data": {"as_of": as_of.isoformat()}},
            "capital_flow_rank": {"data": {"end": as_of.isoformat()}},
            "news_asof": {"600519": [{"publish_time": "2026-02-01T00:00:00+00:00"}]},
        }
        with self.assertRaises(ValueError):
            assert_context_firewall(bundle, as_of)

    def test_accepts_pit_context(self) -> None:
        as_of = date(2026, 1, 15)
        bundle = {
            "trade_date": as_of.isoformat(),
            "rank_by_composite": {"data": {"as_of": as_of.isoformat()}},
            "capital_flow_rank": {"data": {"end": as_of.isoformat()}},
            "news_asof": {"600519": [{"publish_time": "2026-01-10T00:00:00+00:00"}]},
        }
        assert_context_firewall(bundle, as_of)


class TestLlmTargets(unittest.TestCase):
    def test_failure_holds_only(self) -> None:
        pf = SimPortfolio(cash=500_000.0)
        pf.positions["600519"] = SimPosition(quantity=100, cost=10.0)
        pool = {"symbols": ["600519", "000001"], "items": [{"symbol": "600519", "score": 1}]}
        targets, stats = llm_decision_to_targets(
            {"actions": []},
            candidate_pool=pool,
            portfolio=pf,
            prices={"600519": 11.0},
            trade_date=date(2026, 7, 1),
            top_k=4,
            max_position_pct=40,
            mechanical_targets=["600519", "000001"],
            llm_failed=True,
        )
        self.assertEqual(targets, ["600519"])
        self.assertTrue(stats.get("llm_failure"))

    def test_chinese_buy_side_executes(self) -> None:
        pf = SimPortfolio(cash=500_000.0)
        pool = {
            "symbols": ["600522", "600584"],
            "items": [
                {"symbol": "600584", "score": 1.0},
                {"symbol": "600522", "score": 0.5},
            ],
        }
        decision = {
            "summary": "建仓中天科技",
            "actions": [
                {
                    "symbol": "600522",
                    "side": "买入",
                    "quantity_pct": 20,
                    "rationale": "首次建仓20%，买入100股需2770元",
                }
            ],
        }
        decision, _parse_meta = parse_llm_decision(decision)
        targets, stats = llm_decision_to_targets(
            decision,
            candidate_pool=pool,
            portfolio=pf,
            prices={"600522": 27.7, "600584": 10.0},
            trade_date=date(2026, 5, 11),
            top_k=4,
            max_position_pct=40,
            mechanical_targets=["600584"],
            llm_failed=False,
        )
        self.assertIn("600522", targets)
        self.assertEqual(stats.get("llm_buys"), 1)
        self.assertEqual(stats.get("llm_chosen_symbols"), ["600522"])
        self.assertEqual(stats.get("pool_rejected"), 0)
        self.assertEqual(stats.get("llm_rejected_items"), [])

    def test_parse_failed_holds_only(self) -> None:
        pf = SimPortfolio(cash=500_000.0)
        pool = {"symbols": ["600519"], "items": [{"symbol": "600519", "score": 1}]}
        decision = {"summary": "bad", "actions": [], "_parse_failed": True}
        targets, stats = llm_decision_to_targets(
            decision,
            candidate_pool=pool,
            portfolio=pf,
            prices={"600519": 11.0},
            trade_date=date(2026, 7, 1),
            top_k=4,
            max_position_pct=40,
            mechanical_targets=["600519"],
            llm_failed=False,
            parse_failed=True,
        )
        self.assertEqual(targets, [])
        self.assertTrue(stats.get("parse_failed"))


class TestMechanicalRegression(unittest.IsolatedAsyncioTestCase):
    async def test_mechanical_default_unchanged(self) -> None:
        from server.trading import signal_replay as sr

        pool = {
            "symbols": ["600519", "000001"],
            "items": [
                {"symbol": "600519", "score": 0.9},
                {"symbol": "000001", "score": 0.8},
            ],
            "count": 2,
        }
        with (
            patch.object(sr, "trading_days_between", return_value=[date(2026, 7, 1)]),
            patch.object(sr, "build_market_bundle_asof", new=AsyncMock(return_value={})),
            patch("server.trading.signal_replay.build_candidate_pool", return_value=pool),
            patch.object(sr, "_load_closes", new=AsyncMock(return_value={"600519": {"2026-07-01": 10.0}})),
            patch.object(sr, "_load_index_closes", new=AsyncMock(return_value={})),
            patch.object(sr, "persist_signal_replay", new=AsyncMock(return_value="x")),
        ):
            r = await sr.run_signal_replay(
                start=date(2026, 7, 1),
                end=date(2026, 7, 1),
                persist=False,
                decision_mode="mechanical",
            )
        self.assertEqual(r["params"].get("decision_mode"), "mechanical")
        self.assertNotIn("llm_stats", r.get("summary") or {})


if __name__ == "__main__":
    unittest.main()
