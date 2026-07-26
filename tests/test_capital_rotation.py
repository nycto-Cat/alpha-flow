"""Tests for capital rotation inference (snapshot / pairs / streaks)."""

from __future__ import annotations

import unittest
from datetime import date, timedelta

import pandas as pd

from server.research.capital_rotation import (
    CORRELATION_THRESHOLD,
    INFERENCE_NOTE,
    build_pairs_from_panel,
    build_snapshot_from_totals,
    build_streaks_from_panel,
    classify_rotation_context,
    pair_recent_status,
)


class TestContextLabel(unittest.TestCase):
    def test_rotation_when_balanced_and_external_not_exit(self) -> None:
        self.assertEqual(
            classify_rotation_context(inflow_sum=100, outflow_abs=100, external_label="观望"),
            "轮动",
        )

    def test_all_outflow_is_exit(self) -> None:
        self.assertEqual(
            classify_rotation_context(inflow_sum=0, outflow_abs=200, external_label="观望"),
            "整体离场",
        )

    def test_all_inflow_is_enter(self) -> None:
        self.assertEqual(
            classify_rotation_context(inflow_sum=200, outflow_abs=0, external_label="观望"),
            "整体入场",
        )


class TestSnapshot(unittest.TestCase):
    def test_snapshot_marks_rotation(self) -> None:
        totals = {"行业A": -80.0, "行业B": 90.0, "行业C": 10.0, "行业D": -20.0}
        data = build_snapshot_from_totals(
            totals,
            days=5,
            market_net=0.0,
            external_label="观望",
        )
        self.assertEqual(data["context_label"], "轮动")
        self.assertTrue(data["inference"])
        self.assertIn(INFERENCE_NOTE, data["inference_note"])
        self.assertEqual(data["top_outflow"][0]["scope_key"], "行业A")
        self.assertEqual(data["top_inflow"][0]["scope_key"], "行业B")

    def test_snapshot_all_outflow_exit(self) -> None:
        totals = {"行业A": -50.0, "行业B": -30.0, "行业C": -10.0}
        data = build_snapshot_from_totals(
            totals,
            days=1,
            market_net=-90.0,
            external_label="观望",
        )
        self.assertEqual(data["context_label"], "整体离场")
        self.assertEqual(len(data["top_inflow"]), 0)
        self.assertGreaterEqual(len(data["top_outflow"]), 3)


class TestPairs(unittest.TestCase):
    def test_detects_negative_correlation(self) -> None:
        n = 40
        idx = [date(2026, 1, 1) + timedelta(days=i) for i in range(n)]
        # Perfect negative: B = -A
        a = [float(i % 7 - 3) for i in range(n)]
        b = [-x for x in a]
        c = [1.0] * n  # uncorrelated constant-ish (zero var filtered)
        d = [float((i * 3) % 5 - 2) for i in range(n)]
        panel = pd.DataFrame({"A": a, "B": b, "D": d}, index=idx)
        # Ensure D is not strongly negative with A
        result = build_pairs_from_panel(panel, top_n=5, threshold=CORRELATION_THRESHOLD)
        self.assertTrue(result["ok"])
        self.assertTrue(result["pairs"])
        best = result["pairs"][0]
        keys = {best["a"], best["b"]}
        self.assertEqual(keys, {"A", "B"})
        # Match pandas hand calc
        hand = float(panel[["A", "B"]].corr().loc["A", "B"])
        self.assertAlmostEqual(best["correlation"], hand, places=10)
        self.assertLess(best["correlation"], -0.2)

    def test_recent_status_labels(self) -> None:
        self.assertEqual(pair_recent_status(-10, 20), "A出B进")
        self.assertEqual(pair_recent_status(10, -20), "A进B出")
        self.assertEqual(pair_recent_status(10, 5), "同向")
        self.assertEqual(pair_recent_status(-10, -5), "同向")


class TestStreaks(unittest.TestCase):
    def test_ongoing_rotation_streaks(self) -> None:
        idx = [date(2026, 7, 1) + timedelta(days=i) for i in range(6)]
        # A: last 4 days outflow; B: last 4 days inflow
        panel = pd.DataFrame(
            {
                "行业A": [10, -1, -2, -3, -4, -5],
                "行业B": [-10, 1, 2, 3, 4, 5],
                "行业C": [1, -1, 1, -1, 1, -1],
            },
            index=idx,
        )
        data = build_streaks_from_panel(panel, min_streak=3)
        out_keys = {x["scope_key"] for x in data["outflows"]}
        in_keys = {x["scope_key"] for x in data["inflows"]}
        self.assertIn("行业A", out_keys)
        self.assertIn("行业B", in_keys)
        self.assertTrue(any(p["from"] == "行业A" and p["to"] == "行业B" for p in data["rotating"]))
        a = next(x for x in data["outflows"] if x["scope_key"] == "行业A")
        self.assertGreaterEqual(a["streak"], 3)


if __name__ == "__main__":
    unittest.main()
