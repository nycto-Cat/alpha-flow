"""Supply-chain extract: evidence gate, quality→status, conflict resolution."""

from __future__ import annotations

import unittest

from server.knowledge.supply_chain_extract import (
    decide_quality_conflict,
    normalize_fact,
)


class NormalizeFactTests(unittest.TestCase):
    def test_drop_without_evidence_text(self) -> None:
        out = normalize_fact(
            {
                "direction": "supply",
                "counterparty": "长鑫存储",
                "relation_type": "封测代工",
                "quality": "official",
            },
            symbol="002156",
            default_quality="official",
        )
        self.assertIsNone(out)

    def test_drop_blank_evidence(self) -> None:
        out = normalize_fact(
            {
                "direction": "supply",
                "counterparty": "长鑫存储",
                "evidence_text": "   ",
                "quality": "official",
            },
            symbol="002156",
            default_quality="official",
        )
        self.assertIsNone(out)

    def test_official_auto_confirmed(self) -> None:
        out = normalize_fact(
            {
                "direction": "supply",
                "counterparty": "长鑫存储",
                "relation_type": "封测代工",
                "share_of_counterparty": "60%~70%",
                "evidence_text": "公司为长鑫存储提供封测服务，约占其采购的60%~70%。",
                "quality": "official",
                "source": "announcement:年报",
            },
            symbol="002156",
            default_quality="research_est",
        )
        assert out is not None
        self.assertEqual(out["status"], "confirmed")
        self.assertAlmostEqual(out["confidence"], 0.95)
        self.assertEqual(out["quality"], "official")
        self.assertEqual(out["symbol"], "002156")

    def test_research_est_pending(self) -> None:
        out = normalize_fact(
            {
                "direction": "supply",
                "counterparty": "长鑫存储",
                "evidence_text": "据测算，通富微电为长鑫重要封测供应商。",
                "quality": "research_est",
            },
            symbol="002156",
            default_quality="research_est",
        )
        assert out is not None
        self.assertEqual(out["status"], "pending")
        self.assertAlmostEqual(out["confidence"], 0.6)

    def test_company_qa_confirmed(self) -> None:
        out = normalize_fact(
            {
                "direction": "supply",
                "counterparty": "长鑫存储",
                "evidence_text": "答：公司与长鑫存储有业务合作。",
                "quality": "company_qa",
            },
            symbol="002156",
            default_quality="company_qa",
        )
        assert out is not None
        self.assertEqual(out["status"], "confirmed")
        self.assertAlmostEqual(out["confidence"], 0.85)


class ConflictTests(unittest.TestCase):
    def test_higher_quality_supersedes_lower(self) -> None:
        action, idxs = decide_quality_conflict(
            "official",
            "年报原文：封测份额约60%。",
            [("research_est", "研报估算约五成")],
        )
        self.assertEqual(action, "insert")
        self.assertEqual(idxs, [0])

    def test_lower_quality_rejected(self) -> None:
        action, idxs = decide_quality_conflict(
            "research_est",
            "研报估算约五成",
            [("official", "年报原文：封测份额约60%。")],
        )
        self.assertEqual(action, "skip")
        self.assertEqual(idxs, [])

    def test_identical_evidence_skipped(self) -> None:
        evidence = "公司为长鑫提供封测。"
        action, idxs = decide_quality_conflict(
            "official",
            evidence,
            [("official", evidence)],
        )
        self.assertEqual(action, "skip")
        self.assertEqual(idxs, [])

    def test_same_rank_different_evidence_merges(self) -> None:
        action, idxs = decide_quality_conflict(
            "research_est",
            "产品已进入阿里、腾讯供应链",
            [("research_est", "主要客户涵盖阿里云、字节跳动")],
        )
        self.assertEqual(action, "merge")
        self.assertEqual(idxs, [0])


class AliasTests(unittest.TestCase):
    def test_normalize_counterparty_alias(self) -> None:
        from server.knowledge.supply_chain_extract import normalize_counterparty

        self.assertEqual(normalize_counterparty("阿里"), "阿里云")
        self.assertEqual(normalize_counterparty("字节"), "字节跳动")
        self.assertEqual(normalize_counterparty("腾讯"), "腾讯")


if __name__ == "__main__":
    unittest.main()
