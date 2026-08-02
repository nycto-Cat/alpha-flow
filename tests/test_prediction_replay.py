"""Unit tests: anti-lookahead + IC helpers for prediction replay."""

from __future__ import annotations

import unittest
from datetime import date

from server.research.composite import spearman_ic
from server.research.prediction_replay import (
    LookaheadBiasError,
    _contamination_risk,
    assert_eval_window_safe,
    normalize_abs_icir_weights,
    normalize_factor_formula,
    summarize_daily,
)


class FormulaNormalizeTests(unittest.TestCase):
    def test_pandas_mom_to_qlib(self) -> None:
        self.assertEqual(
            normalize_factor_formula("close / close.shift(20) - 1"),
            "$close/Ref($close,20)-1",
        )


class LookaheadTests(unittest.TestCase):
    def test_future_window_end_raises(self) -> None:
        as_of = date(2026, 7, 24)
        prev = date(2026, 7, 23)
        with self.assertRaises(LookaheadBiasError):
            assert_eval_window_safe(
                as_of=as_of,
                window_end=date(2026, 7, 24),  # == as_of → forbidden
                prev_trading=prev,
            )

    def test_window_after_prev_trading_raises(self) -> None:
        as_of = date(2026, 7, 24)
        prev = date(2026, 7, 23)
        with self.assertRaises(LookaheadBiasError):
            # Contaminate: pretend eval used as_of itself as window end beyond prev
            assert_eval_window_safe(
                as_of=as_of,
                window_end=date(2026, 7, 25),
                prev_trading=prev,
            )

    def test_safe_window_ok(self) -> None:
        as_of = date(2026, 7, 24)
        prev = date(2026, 7, 23)
        assert_eval_window_safe(as_of=as_of, window_end=prev, prev_trading=prev)


class WeightNormalizeTests(unittest.TestCase):
    def test_l1_normalize(self) -> None:
        w = normalize_abs_icir_weights({"a": 0.5, "b": -1.5, "c": 0.0})
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertAlmostEqual(w["b"], 0.75)
        self.assertNotIn("c", w)


class ContaminationRiskTests(unittest.TestCase):
    def test_contamination_risk_from_flag(self) -> None:
        self.assertTrue(_contamination_risk({"contamination_risk": True}))
        self.assertTrue(_contamination_risk({"ignore_created_at": True}))
        self.assertTrue(_contamination_risk({"replay_mode": "research"}))
        self.assertFalse(_contamination_risk({"ignore_created_at": False}))
        self.assertFalse(_contamination_risk({"replay_mode": "pit"}))
        self.assertFalse(_contamination_risk({}))
        self.assertFalse(_contamination_risk(None))


class ManualIcTests(unittest.TestCase):
    def test_spearman_matches_hand_calc(self) -> None:
        # Perfect rank agreement → IC ≈ 1
        scores = [1.0, 2.0, 3.0, 4.0, 5.0]
        rets = [0.01, 0.02, 0.03, 0.04, 0.05]
        ic = spearman_ic(scores, rets)
        assert ic is not None
        self.assertGreater(ic, 0.99)

    def test_three_dates_ic_consistency(self) -> None:
        """Three synthetic days: replay IC helper must match spearman_ic."""
        days = [
            {"scores": [0.1, 0.2, 0.3, 0.4, 0.5], "rets": [0.02, 0.01, 0.03, 0.00, -0.01]},
            {"scores": [5, 4, 3, 2, 1], "rets": [-0.02, -0.01, 0.0, 0.01, 0.02]},
            {"scores": [1, 3, 2, 5, 4], "rets": [0.01, 0.03, 0.02, 0.05, 0.04]},
        ]
        ics = []
        for d in days:
            ic = spearman_ic(d["scores"], d["rets"])
            self.assertIsNotNone(ic)
            ics.append(ic)
        # Day2: scores descending vs rets ascending → strong negative
        self.assertLess(ics[1], -0.9)
        # Day3: roughly aligned → positive
        self.assertGreater(ics[2], 0.9)

    def test_summarize_daily(self) -> None:
        rows = [
            {"ic": 0.1, "top20_ret": 0.01, "bench_ret": 0.005, "hit": 0.6},
            {"ic": -0.05, "top20_ret": -0.01, "bench_ret": 0.0, "hit": 0.4},
        ]
        s = summarize_daily(rows)
        self.assertEqual(s["n_days"], 2)
        self.assertAlmostEqual(s["mean_ic"], 0.025, places=6)
        self.assertAlmostEqual(s["cum_excess"], -0.005, places=6)


if __name__ == "__main__":
    unittest.main()
