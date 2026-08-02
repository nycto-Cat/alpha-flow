"""Tests for t1_prediction card → agent_predictions migration mapping."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

from server.research.migrate_predictions_from_cards import (
    build_rationale,
    card_to_prediction_row,
    review_to_settle,
)


def _sample_card(**overrides):
    meta = {
        "kind": "t1_prediction",
        "prediction_date": "2026-07-29",
        "target_date": "2026-07-30",
        "side": "short",
        "score": -584.382485,
        "rank": 10,
        "horizon": 1,
        "name": "测试股",
    }
    meta.update(overrides.get("meta") or {})
    review = overrides.get("review_result")
    card = MagicMock()
    card.id = overrides.get("id", "card-1")
    card.symbol = overrides.get("symbol", "600930")
    card.title = overrides.get("title", "T+1预测 看空 测试股 @2026-07-29")
    card.view = overrides.get("view", "看空")
    card.confidence = overrides.get("confidence", 0.77)
    card.evidence = overrides.get("evidence", ["line1", "line2"])
    card.meta = meta
    card.review_result = review
    card.created_at = datetime(2026, 7, 29, 12, 0, tzinfo=timezone.utc)
    return card


class ReviewMappingTests(unittest.TestCase):
    def test_review_maps_pct_change_and_hit(self) -> None:
        review = {
            "pct_change": -0.002364,
            "hit": True,
            "reviewed_at": "2026-07-31T12:43:31.966200+00:00",
        }
        ret, hit, settled = review_to_settle(review)
        self.assertAlmostEqual(ret or 0.0, -0.002364)
        self.assertTrue(hit)
        self.assertIsNotNone(settled)

    def test_missing_review_returns_none(self) -> None:
        ret, hit, settled = review_to_settle(None)
        self.assertIsNone(ret)
        self.assertIsNone(hit)
        self.assertIsNone(settled)


class CardMappingTests(unittest.TestCase):
    def test_maps_core_fields(self) -> None:
        card = _sample_card(
            review_result={
                "pct_change": 0.048366,
                "hit": False,
                "reviewed_at": "2026-07-31T12:43:31.966200+00:00",
            }
        )
        row = card_to_prediction_row(card)
        assert row is not None
        self.assertEqual(row["predict_date"], date(2026, 7, 29))
        self.assertEqual(row["symbol"], "600930")
        self.assertEqual(row["direction"], "short")
        self.assertEqual(row["source"], "composite")
        self.assertEqual(row["top_factors"], [])
        self.assertAlmostEqual(float(row["score"] or 0), -584.382485)
        self.assertAlmostEqual(float(row["ret_t1"] or 0), 0.048366)
        self.assertFalse(row["hit_t1"])

    def test_skips_missing_predict_date(self) -> None:
        card = _sample_card(meta={"prediction_date": None})
        self.assertIsNone(card_to_prediction_row(card))

    def test_rationale_from_evidence(self) -> None:
        card = _sample_card()
        self.assertEqual(build_rationale(card), "line1\nline2")


class PitAttachmentTests(unittest.TestCase):
    def test_attach_pit_uses_on_or_before_predict_date(self) -> None:
        from server.research.migrate_predictions_from_cards import attach_pit_snapshots

        row = {
            "predict_date": date(2026, 7, 31),
            "symbol": "600519",
            "meta": {},
        }
        with (
            patch(
                "server.research.migrate_predictions_from_cards.price_at_predict_pit",
                return_value=(100.0, {"price_trade_date": "2026-07-31"}),
            ),
            patch(
                "server.research.migrate_predictions_from_cards.support_5d_pit",
                return_value=(95.0, {"support_5d_source": "qlib.low_min"}),
            ),
        ):
            out = attach_pit_snapshots(row)
        self.assertEqual(out["price_at_predict"], 100.0)
        self.assertEqual(out["support_5d"], 95.0)


if __name__ == "__main__":
    unittest.main()
