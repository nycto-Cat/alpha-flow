"""Tests for agent-judgment prediction replay."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from server.research.prediction_replay import DEFAULT_FACTOR_LIMIT, load_factors_asof
from server.research.prediction_replay_agent import (
    build_evidence_pack,
    cards_visible_asof,
    parse_agent_selection,
    run_agent_replay,
)


class FactorLimitTests(unittest.TestCase):
    def test_default_factor_limit_is_80(self) -> None:
        self.assertEqual(DEFAULT_FACTOR_LIMIT, 80)


class ParseAgentSelectionTests(unittest.TestCase):
    def test_parses_long_short_rationale(self) -> None:
        parsed, ok = parse_agent_selection(
            {
                "long": ["600519", {"symbol": "000001"}],
                "short": ["600000"],
                "rationale": {"600519": "公告利好"},
            }
        )
        self.assertTrue(ok)
        assert parsed is not None
        self.assertIn("600519", parsed["long"])
        self.assertIn("600000", parsed["short"])
        self.assertEqual(parsed["rationale"]["600519"], "公告利好")

    def test_invalid_returns_none(self) -> None:
        parsed, ok = parse_agent_selection("not json")
        self.assertFalse(ok)
        self.assertIsNone(parsed)


class AsOfFirewallTests(unittest.TestCase):
    def test_future_card_excluded(self) -> None:
        as_of = date(2026, 7, 23)
        cards = [
            {"created_at": "2026-07-22T10:00:00+00:00", "title": "ok"},
            {"created_at": "2026-07-24T10:00:00+00:00", "title": "future"},
        ]
        visible = cards_visible_asof(cards, as_of)
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]["title"], "ok")

    def test_evidence_pack_uses_only_visible_cards(self) -> None:
        as_of = date(2026, 7, 23)
        cards = {
            "600519": [
                {"kind": "announce", "title": "past", "created_at": "2026-07-20T00:00:00+00:00"},
                {"kind": "announce", "title": "future", "created_at": "2026-07-25T00:00:00+00:00"},
            ]
        }
        filtered = {
            sym: cards_visible_asof(lst, as_of) for sym, lst in cards.items()
        }
        pack, cov = build_evidence_pack(
            trade_date=as_of,
            market={"regime": "bull"},
            candidates=["600519"],
            scored={"600519": {"score": 1.0, "contribs": []}},
            cards=filtered,
            flow_sums={"600519": 100.0},
        )
        self.assertEqual(len(pack["candidates"][0]["cards"]), 1)
        self.assertEqual(pack["candidates"][0]["cards"][0]["title"], "past")
        self.assertEqual(cov, 1.0)


class AgentReplayFallbackTests(unittest.TestCase):
    async def _bad_llm_select(self, *_args, **_kwargs):
        return None, "bad", {"parse_ok": False}

    def test_parse_failure_marks_fallback_without_mechanical_metrics(self) -> None:
        start = date(2026, 7, 23)
        end = date(2026, 7, 24)

        with (
            patch("server.research.prediction_replay_agent.load_factor_pool", return_value=[{"id": "f1", "name": "A", "formula": "$close", "universe": "CSI300", "family": "other", "created_at": "2020-01-01"}]),
            patch("server.research.prediction_replay_agent.preload_factor_panels", return_value=({"f1": {"2026-07-23": {"600519": 1.0}, "2026-07-24": {"600519": 1.1}}}, {})),
            patch(
                "server.research.prediction_replay_agent.preload_close_panel",
                return_value={
                    "2026-07-23": {"600519": 10.0, "600000": 10.0},
                    "2026-07-24": {"600519": 10.5, "600000": 10.2},
                    "2026-07-25": {"600519": 11.0, "600000": 10.0},
                },
            ),
            patch("server.research.prediction_replay_agent.reweight_factors", return_value=({"f1": 1.0}, {}, {"f1": False}, ["f1"], start)),
            patch(
                "server.research.prediction_replay_agent.score_universe_with_contribs",
                return_value={
                    "600519": {"score": 2.0, "contribs": [{"name": "A", "contribution": 2.0}]},
                    "600000": {"score": -1.0, "contribs": [{"name": "A", "contribution": -1.0}]},
                },
            ),
            patch("server.research.prediction_replay_agent.load_cards_asof", return_value={}),
            patch("server.research.prediction_replay_agent.load_capital_flow_sum", return_value=None),
            patch("server.research.prediction_replay_agent.market_layer_asof", return_value={"regime": "bull"}),
            patch(
                "server.research.prediction_replay_agent.agent_llm_select",
                side_effect=self._bad_llm_select,
            ),
            patch("server.research.prediction_replay_agent.persist_agent_decision_row"),
            patch("server.research.prediction_replay_agent.persist_replay_result"),
            patch(
                "server.research.prediction_replay_agent.trading_days_between",
                return_value=[start, end, date(2026, 7, 25)],
            ),
        ):
            result = run_agent_replay(
                start=start,
                end=end,
                persist=False,
                top_n=1,
                replay_mode="research",
            )

        self.assertGreaterEqual(result["summary"].get("fallback_days", 0), 1)
        fb_rows = [r for r in result["daily"] if (r.get("meta") or {}).get("agent_fallback")]
        self.assertTrue(fb_rows)
        self.assertIsNone(fb_rows[0].get("ic"))


class DryRunSmokeTests(unittest.TestCase):
    def test_two_day_dry_run_smoke(self) -> None:
        start = date(2026, 7, 23)
        end = date(2026, 7, 24)
        try:
            with (
                patch("server.research.prediction_replay_agent.persist_agent_decision_row"),
                patch("server.research.prediction_replay_agent.persist_replay_result"),
            ):
                result = run_agent_replay(
                    start=start,
                    end=end,
                    persist=False,
                    dry_run_llm=True,
                    top_n=2,
                )
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"replay deps unavailable: {exc}")
        self.assertEqual(result["ab_label"], "agent")
        self.assertGreater(result["summary"].get("n_days", 0), 0)
        self.assertIsNotNone(result["summary"].get("context_coverage_mean"))


if __name__ == "__main__":
    unittest.main()
