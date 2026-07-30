"""Tests for LLM decision parsing and side normalization."""

from __future__ import annotations

import unittest

from server.trading.llm_decision_parse import (
    action_rationale_mismatch,
    normalize_action_side,
    parse_llm_decision,
)


class TestNormalizeActionSide(unittest.TestCase):
    def test_english_buy(self) -> None:
        side, ok = normalize_action_side("buy")
        self.assertTrue(ok)
        self.assertEqual(side, "buy")

    def test_chinese_buy_aliases(self) -> None:
        for raw in ("买入", "建仓", "BUY", "开仓"):
            side, ok = normalize_action_side(raw)
            self.assertTrue(ok, raw)
            self.assertEqual(side, "buy", raw)

    def test_reject_and_hold(self) -> None:
        self.assertEqual(normalize_action_side("reject")[0], "reject")
        self.assertEqual(normalize_action_side("观望")[0], "hold")

    def test_unparseable(self) -> None:
        side, ok = normalize_action_side("maybe")
        self.assertFalse(ok)
        self.assertIsNone(side)


class TestParseLlmDecision(unittest.TestCase):
    def test_chinese_buy_parsed(self) -> None:
        raw = {
            "summary": "建仓",
            "actions": [
                {
                    "symbol": "600522",
                    "side": "买入",
                    "quantity_pct": 20,
                    "rationale": "首次建仓20%",
                }
            ],
        }
        decision, meta = parse_llm_decision(raw)
        self.assertFalse(meta.get("parse_error"))
        self.assertEqual(decision["actions"][0]["side"], "buy")
        self.assertEqual(decision["actions"][0]["symbol"], "600522")

    def test_parse_error_on_bad_side(self) -> None:
        raw = {"summary": "x", "actions": [{"symbol": "600519", "side": "maybe", "rationale": "y"}]}
        decision, meta = parse_llm_decision(raw)
        self.assertTrue(meta.get("parse_error"))
        self.assertEqual(decision.get("actions"), [])

    def test_action_rationale_mismatch_detected(self) -> None:
        self.assertEqual(
            action_rationale_mismatch("hold", "首次建仓20%买入100股"),
            "action_rationale_mismatch",
        )
        raw = {
            "actions": [
                {"symbol": "600519", "side": "hold", "rationale": "首次建仓20%买入100股", "quantity_pct": 0}
            ]
        }
        _, meta = parse_llm_decision(raw)
        self.assertEqual(len(meta.get("action_rationale_mismatch") or []), 1)


if __name__ == "__main__":
    unittest.main()
