"""Tests for replay LLM decision layer and as-of firewall."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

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

    def test_pool_rejected_tracks_rationale(self) -> None:
        pf = SimPortfolio(cash=500_000.0)
        pool = {
            "symbols": ["600519", "000001"],
            "items": [
                {"symbol": "600519", "score": 1.0},
                {"symbol": "000001", "score": 0.5},
            ],
        }
        decision = {
            "summary": "市场弱势回避开仓",
            "actions": [{"symbol": "000001", "side": "hold", "rationale": "观望"}],
        }
        targets, stats = llm_decision_to_targets(
            decision,
            candidate_pool=pool,
            portfolio=pf,
            prices={"600519": 10.0, "000001": 8.0},
            trade_date=date(2026, 7, 1),
            top_k=4,
            max_position_pct=40,
            mechanical_targets=["600519"],
            llm_failed=False,
        )
        self.assertNotIn("600519", targets)
        self.assertEqual(stats.get("pool_rejected"), 1)
        items = stats.get("llm_rejected_items") or []
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["symbol"], "600519")
        self.assertIn("市场弱势", items[0]["rationale"])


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
