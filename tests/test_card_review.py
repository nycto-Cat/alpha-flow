"""Unit tests for card review hit policy (stdlib unittest — no pytest required)."""

from __future__ import annotations

import unittest
from datetime import date

from server.memory.card_review import (
    build_review_result,
    extract_evidence_price,
    is_demo_polluted,
    judge_verdict,
    normalize_view,
    pct_change,
)


class TestViewNormalize(unittest.TestCase):
    def test_bull_bear_neutral(self) -> None:
        self.assertEqual(normalize_view("看多"), "bull")
        self.assertEqual(normalize_view("偏空减持"), "bear")
        self.assertEqual(normalize_view("关注"), "neutral")
        self.assertEqual(normalize_view("中性"), "neutral")


class TestDemoPollution(unittest.TestCase):
    def test_demo_source(self) -> None:
        ev = ["[alphaflow.demo.query_quote, 2026-01-01] 600519 最新价 100"]
        self.assertTrue(is_demo_polluted(ev))

    def test_real_source(self) -> None:
        ev = ["[plugin.akshare_bridge.query_quote, 2026-01-01] 600519 最新价 100"]
        self.assertFalse(is_demo_polluted(ev))


class TestEvidencePrice(unittest.TestCase):
    def test_parse_latest(self) -> None:
        ev = ["[src, 2026-01-02] 茅台 最新价 1680.5，涨跌幅 1.2%"]
        self.assertEqual(extract_evidence_price(ev), 1680.5)


class TestJudgeCases(unittest.TestCase):
    """Three constructed cases: clear up / down / flat."""

    def test_bull_up_hit(self) -> None:
        # +5% for 看多 → hit
        pct = pct_change(100.0, 105.0)
        verdict, hit, reason = judge_verdict("看多", pct)
        self.assertEqual(verdict, "hit")
        self.assertTrue(hit)
        self.assertIn("命中", reason)

    def test_bull_down_miss(self) -> None:
        # -5% for 看多 → miss
        pct = pct_change(100.0, 95.0)
        verdict, hit, reason = judge_verdict("看多", pct)
        self.assertEqual(verdict, "miss")
        self.assertFalse(hit)
        self.assertIn("未命中", reason)

    def test_bull_flat_neutral_unverified(self) -> None:
        # +1% for 看多 → neutral_unverified
        pct = pct_change(100.0, 101.0)
        verdict, hit, reason = judge_verdict("看多", pct)
        self.assertEqual(verdict, "neutral_unverified")
        self.assertIsNone(hit)
        self.assertIn("中性未验证", reason)

    def test_bear_down_hit(self) -> None:
        pct = pct_change(100.0, 90.0)
        verdict, hit, _ = judge_verdict("看空", pct)
        self.assertEqual(verdict, "hit")
        self.assertTrue(hit)

    def test_neutral_flat_hit(self) -> None:
        pct = pct_change(100.0, 100.5)
        verdict, hit, _ = judge_verdict("中性", pct)
        self.assertEqual(verdict, "hit")
        self.assertTrue(hit)

    def test_neutral_move_miss(self) -> None:
        pct = pct_change(100.0, 110.0)
        verdict, hit, _ = judge_verdict("关注", pct)
        self.assertEqual(verdict, "miss")
        self.assertFalse(hit)


class TestBuildReviewResult(unittest.TestCase):
    def test_full_payload(self) -> None:
        rr = build_review_result(
            view="看多",
            baseline_price=10.0,
            baseline_date=date(2024, 1, 2),
            baseline_source="evidence",
            review_price=10.5,
            review_date=date(2024, 1, 10),
        )
        self.assertTrue(rr["hit"])
        self.assertEqual(rr["verdict"], "hit")
        self.assertEqual(rr["baseline_price"], 10.0)
        self.assertEqual(rr["review_price"], 10.5)
        self.assertAlmostEqual(rr["pct_change"], 0.05)
        self.assertEqual(rr["review_source"], "stock_daily.close")
        self.assertIn("命中", rr["reason"])


if __name__ == "__main__":
    unittest.main()
