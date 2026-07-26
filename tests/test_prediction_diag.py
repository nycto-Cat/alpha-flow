"""Unit tests for prediction_stats diag counters (stdlib unittest)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from server.research.prediction_stats import (
    _build_diag_message,
    compute_prediction_diag,
)


def _card(review_result: dict | None) -> SimpleNamespace:
    return SimpleNamespace(review_result=review_result)


class TestComputePredictionDiag(unittest.TestCase):
    def test_counts_match_hand_classification(self) -> None:
        cards = [
            _card({"verdict": "hit", "hit": True}),
            _card({"verdict": "miss", "hit": False}),
            _card({"verdict": "no_price", "hit": None}),
            _card({"verdict": "no_price"}),
            _card({"verdict": "neutral_unverified", "hit": None}),
            _card(None),
            _card({}),
        ]
        # Hand SQL-equivalent classification
        judged = no_price = unreviewed = 0
        for c in cards:
            rr = c.review_result if isinstance(c.review_result, dict) else None
            if not rr:
                unreviewed += 1
                continue
            if str(rr.get("verdict") or "") == "no_price":
                no_price += 1
            elif rr.get("hit") in (True, False):
                judged += 1
            else:
                unreviewed += 1

        diag = compute_prediction_diag(cards, hs300_rows=10, bench_probe_ok=False)
        self.assertEqual(diag["pred_cards"], 7)
        self.assertEqual(diag["judged"], judged)
        self.assertEqual(diag["no_price"], no_price)
        self.assertEqual(diag["unreviewed"], unreviewed)
        self.assertEqual(diag["judged"], 2)
        self.assertEqual(diag["no_price"], 2)
        self.assertEqual(diag["unreviewed"], 3)
        self.assertTrue(diag["bench_missing"])
        # judged>0 → message focuses on HS300 bench gap
        self.assertIn("000300", diag["message"] or "")

    def test_no_price_message_when_all_unjudged(self) -> None:
        cards = [
            _card({"verdict": "no_price"}),
            _card({"verdict": "no_price"}),
            _card(None),
        ]
        diag = compute_prediction_diag(cards, hs300_rows=200, bench_probe_ok=True)
        self.assertEqual(diag["judged"], 0)
        self.assertEqual(diag["no_price"], 2)
        self.assertEqual(diag["unreviewed"], 1)
        self.assertIn("target_date", diag["message"] or "")

    def test_bench_ok_when_dense_and_probe(self) -> None:
        cards = [_card({"verdict": "hit", "hit": True})]
        diag = compute_prediction_diag(cards, hs300_rows=220, bench_probe_ok=True)
        self.assertFalse(diag["bench_missing"])
        self.assertIsNone(diag["message"])

    def test_empty_window_message(self) -> None:
        diag = compute_prediction_diag([], hs300_rows=0, bench_probe_ok=False)
        self.assertEqual(diag["pred_cards"], 0)
        self.assertIn("预测", diag["message"] or "")

    def test_message_builder_unreviewed(self) -> None:
        msg = _build_diag_message(
            {
                "pred_cards": 12,
                "judged": 0,
                "no_price": 0,
                "unreviewed": 12,
                "bench_missing": True,
            }
        )
        self.assertIsNotNone(msg)
        assert msg is not None
        self.assertIn("回检", msg)


if __name__ == "__main__":
    unittest.main()
