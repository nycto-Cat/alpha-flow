"""Unit tests for T+1 composite scoring helpers."""

from __future__ import annotations

import math
import unittest

from server.memory.card_review import build_review_result, judge_t1_direction
from server.research.agent_predictions import (
    sanitize_top_factors,
    top_factors_from_contribs,
)
from server.research.composite import (
    compute_composite_scores,
    drop_redundant_factors,
    spearman_ic,
    winsorize_zscore,
)


class TestWinsorizeZscore(unittest.TestCase):
    def test_basic_z(self) -> None:
        raw = {f"s{i}": float(i) for i in range(10)}
        z = winsorize_zscore(raw)
        self.assertEqual(len(z), 10)
        mean = sum(z.values()) / len(z)
        self.assertAlmostEqual(mean, 0.0, places=5)

    def test_outlier_clipped(self) -> None:
        raw = {f"s{i}": 1.0 for i in range(20)}
        raw["out"] = 1000.0
        z = winsorize_zscore(raw, sigma=3.0)
        self.assertIsNotNone(z)
        assert z is not None
        self.assertLess(abs(z["out"]), 5.0)

    def test_uniform_returns_none(self) -> None:
        raw = {f"s{i}": 2.0 for i in range(10)}
        self.assertIsNone(winsorize_zscore(raw))

    def test_nan_values_excluded(self) -> None:
        raw = {f"s{i}": float(i) for i in range(10)}
        raw["bad"] = float("nan")
        z = winsorize_zscore(raw)
        self.assertIsNotNone(z)
        assert z is not None
        self.assertNotIn("bad", z)


class TestCompositeNanGuard(unittest.TestCase):
    def _meta(self, fid: str, name: str, *, flip: bool = False) -> dict:
        return {
            "id": fid,
            "name": name,
            "flip": flip,
            "ic": 0.05,
            "icir": 0.5,
            "weight_source": "fallback_icir",
        }

    def test_skips_nan_z_and_preserves_finite_scores(self) -> None:
        factor_zs = {
            "f1": {"A": 1.0, "B": 0.0, "C": -1.0},
            "f2": {"A": float("nan"), "B": 1.0, "C": 0.5},
        }
        kept = ["f1", "f2"]
        weights = {"f1": 0.6, "f2": 0.4}
        meta = {"f1": self._meta("f1", "GOOD"), "f2": self._meta("f2", "BAD")}
        scores, contrib_map, skips = compute_composite_scores(factor_zs, kept, weights, meta)
        self.assertAlmostEqual(scores["B"], 0.4)
        self.assertAlmostEqual(scores["C"], -0.6 + 0.2)
        self.assertIn("A", scores)
        self.assertEqual(skips.get("BAD"), 1)
        self.assertTrue(all(math.isfinite(v) for v in scores.values()))
        for parts in contrib_map.values():
            for p in parts:
                self.assertTrue(math.isfinite(p["z"]))
                self.assertTrue(math.isfinite(p["contrib"]))

    def test_finite_path_unchanged_without_nan(self) -> None:
        factor_zs = {
            "f1": {"A": 1.0, "B": 0.0},
            "f2": {"A": 0.5, "B": -0.5},
        }
        kept = ["f1", "f2"]
        weights = {"f1": 0.6, "f2": 0.4}
        meta = {"f1": self._meta("f1", "F1"), "f2": self._meta("f2", "F2")}
        scores_clean, _, _ = compute_composite_scores(factor_zs, kept, weights, meta)
        factor_zs_with_nan = {
            "f1": dict(factor_zs["f1"]),
            "f2": dict(factor_zs["f2"]),
            "f3": {"A": float("nan"), "B": float("nan")},
        }
        kept3 = kept + ["f3"]
        weights3 = {**weights, "f3": 0.2}
        meta3 = {**meta, "f3": self._meta("f3", "F3")}
        scores_guarded, _, skips = compute_composite_scores(factor_zs_with_nan, kept3, weights3, meta3)
        self.assertEqual(scores_clean, scores_guarded)
        self.assertEqual(skips.get("F3"), 2)


class TestDropRedundant(unittest.TestCase):
    def test_high_corr_dropped(self) -> None:
        a = {f"s{i}": float(i) for i in range(20)}
        b = {f"s{i}": float(i) + 0.01 for i in range(20)}  # almost identical → drop
        # orthogonal-ish: alternate pattern
        c = {f"s{i}": float(i % 3) for i in range(20)}
        kept = drop_redundant_factors(
            {"fa": a, "fb": b, "fc": c},
            {"fa": 0.5, "fb": 0.4, "fc": 0.3},
            threshold=0.7,
        )
        self.assertIn("fa", kept)
        self.assertNotIn("fb", kept)
        self.assertIn("fc", kept)


class TestSpearmanIc(unittest.TestCase):
    def test_perfect(self) -> None:
        scores = [1, 2, 3, 4, 5, 6]
        rets = [10, 20, 30, 40, 50, 60]
        ic = spearman_ic(scores, rets)
        self.assertIsNotNone(ic)
        assert ic is not None
        self.assertAlmostEqual(ic, 1.0, places=5)

    def test_too_short(self) -> None:
        self.assertIsNone(spearman_ic([1, 2], [3, 4]))


class TestT1Review(unittest.TestCase):
    def test_bull_hit(self) -> None:
        v, hit, _ = judge_t1_direction("看多", 0.01)
        self.assertEqual(v, "hit")
        self.assertTrue(hit)

    def test_bull_miss(self) -> None:
        v, hit, _ = judge_t1_direction("看多", -0.01)
        self.assertEqual(v, "miss")
        self.assertFalse(hit)

    def test_build_horizon1(self) -> None:
        from datetime import date, datetime, timezone

        rr = build_review_result(
            view="看多",
            baseline_price=10.0,
            baseline_date=date(2026, 7, 21),
            baseline_source="stock_daily.close",
            review_price=10.5,
            review_date=date(2026, 7, 22),
            reviewed_at=datetime(2026, 7, 22, 10, 0, tzinfo=timezone.utc),
            horizon=1,
            score=1.23,
        )
        self.assertTrue(rr["hit"])
        self.assertEqual(rr["horizon"], 1)
        self.assertEqual(rr["prediction_score"], 1.23)
        self.assertEqual(rr["threshold"], 0.0)


if __name__ == "__main__":
    unittest.main()
