"""T+1 prediction confidence should not saturate at a single value."""

from __future__ import annotations

import unittest

from server.research.composite import prediction_confidence


class TestPredictionConfidence(unittest.TestCase):
    def test_rank_differentiates(self) -> None:
        top, note_top = prediction_confidence(score=2.0, rank=1, book_size=20, mean_abs_icir=0.5)
        mid, _ = prediction_confidence(score=2.0, rank=10, book_size=20, mean_abs_icir=0.5)
        bottom, _ = prediction_confidence(score=2.0, rank=20, book_size=20, mean_abs_icir=0.5)
        self.assertGreater(top, mid)
        self.assertGreater(mid, bottom)
        self.assertLessEqual(top, 0.90)
        self.assertGreaterEqual(bottom, 0.35)
        self.assertIn("T+1合成", note_top)

    def test_score_saturates_softly(self) -> None:
        low, _ = prediction_confidence(score=0.2, rank=5, book_size=20, mean_abs_icir=0.0)
        high, _ = prediction_confidence(score=8.0, rank=5, book_size=20, mean_abs_icir=0.0)
        huge, _ = prediction_confidence(score=80.0, rank=5, book_size=20, mean_abs_icir=0.0)
        self.assertGreater(high, low)
        # Soft cap: extreme scores converge; mid-rank must not all sit on legacy 0.85
        self.assertLess(huge - high, 0.05)
        self.assertNotEqual(high, 0.85)
        self.assertLess(high, 0.90)


if __name__ == "__main__":
    unittest.main()
