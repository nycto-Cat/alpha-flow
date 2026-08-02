"""ICIR guard + factor weight cap/normalization tests."""

from __future__ import annotations

import os
import unittest

from server.research.factor_weights import (
    apply_base_cap,
    apply_final_caps,
    apply_max_share_cap,
    base_weight_from_metrics,
    normalize_final_weights,
    normalize_final_weights_with_cap,
)
from server.research.icir_guard import guard_icir, metrics_from_ic_series


class IcirGuardTests(unittest.TestCase):
    def test_constant_ic_series_blocks_zero_variance(self) -> None:
        series = [{"date": "2026-01-01", "ic": 0.05}] * 10
        m = metrics_from_ic_series(series)
        self.assertIsNone(m["icir"])
        self.assertEqual(m["icir_guard"]["icir_blocked"], "zero_variance")

    def test_outlier_icir_blocked(self) -> None:
        icir, guard = guard_icir(mean=5.0, std=0.01)
        self.assertIsNone(icir)
        self.assertEqual(guard["icir_blocked"], "outlier")
        self.assertAlmostEqual(guard["icir_raw"], 500.0)

    def test_normal_icir_passes(self) -> None:
        icir, guard = guard_icir(mean=0.05, std=0.02)
        self.assertIsNotNone(icir)
        self.assertEqual(guard, {})
        assert icir is not None
        self.assertAlmostEqual(icir, 2.5)


class WeightCapTests(unittest.TestCase):
    def test_base_cap(self) -> None:
        os.environ["ALPHAFLOW_FACTOR_WEIGHT_BASE_CAP"] = "5"
        os.environ["ALPHAFLOW_FACTOR_WEIGHT_ABS_CAP"] = "10"
        from server.config import get_settings

        get_settings.cache_clear()
        detail: dict = {}
        capped = apply_base_cap(12.0, detail)
        self.assertAlmostEqual(capped, 5.0)
        self.assertAlmostEqual(detail["base_capped"], 12.0)

    def test_final_abs_and_rel_cap(self) -> None:
        os.environ["ALPHAFLOW_FACTOR_WEIGHT_BASE_CAP"] = "5"
        os.environ["ALPHAFLOW_FACTOR_WEIGHT_ABS_CAP"] = "10"
        from server.config import get_settings

        get_settings.cache_clear()
        final, flags = apply_final_caps(raw_final=15.0, prev_final=6.0)
        self.assertLessEqual(final, 10.0)
        self.assertLessEqual(final, 12.0)
        self.assertTrue(flags.get("abs_capped"))

    def test_blocked_icir_excluded_from_base(self) -> None:
        base, n, _ = base_weight_from_metrics(
            icirs=[2.0, 1.0],
            ics=[0.05, 0.04],
            ic_win_rates=[0.55, 0.52],
        )
        self.assertEqual(n, 2)
        self.assertLess(base, 5.0)


class NormalizeTests(unittest.TestCase):
    def test_normalize_sums_to_one(self) -> None:
        raw = [708.16, 2.0, 1.0, 0.5]
        norm = normalize_final_weights(raw)
        self.assertAlmostEqual(sum(norm), 1.0, places=9)
        self.assertAlmostEqual(norm[0], 708.16 / sum(raw), places=9)

    def test_max_share_cap_after_normalize(self) -> None:
        raw = [708.16, 2.0, 1.0, 0.5, 0.5, 0.5, 0.5, 0.5]
        capped = normalize_final_weights_with_cap(raw, max_share=0.15)
        self.assertAlmostEqual(sum(capped), 1.0, places=9)
        self.assertLessEqual(max(capped), 0.15 + 1e-9)


if __name__ == "__main__":
    unittest.main()
