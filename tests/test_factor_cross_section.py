"""Tests for factor cross-section storage and composite batch load."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

from server.research.composite import rank_by_composite
from server.research.factor_cross_section import (
    extract_day_cross_section,
    load_factor_cross_sections_for_day,
    normalize_universe,
)


class TestFactorCrossSectionHelpers(unittest.TestCase):
    def test_normalize_universe(self) -> None:
        self.assertEqual(normalize_universe("CSI300"), "csi300")
        self.assertEqual(normalize_universe(None), "csi300")

    def test_extract_day_cross_section(self) -> None:
        panels = {
            "f1": {"2026-07-28": {"600519": 1.0, "000001": 2.0}},
            "f2": {"2026-07-27": {"600519": 3.0}},
        }
        out = extract_day_cross_section(panels, trade_date=date(2026, 7, 28))
        self.assertEqual(out["f1"]["600519"], 1.0)
        self.assertEqual(out["f2"], {})


class TestCompositeBatchLoad(unittest.TestCase):
    def test_rank_by_composite_uses_batch_cross_section(self) -> None:
        factors = [
            {
                "id": "fid1",
                "name": "test",
                "formula": "Rank($close, 10)",
                "universe": "CSI300",
                "weight": 1.0,
                "ic": 0.05,
                "icir": 0.5,
                "flip": False,
                "weight_source": "learned",
            }
        ]
        fake_cs = {"fid1": {f"60{i:04d}": float(i) for i in range(20)}}

        with (
            patch("server.research.composite.assert_qlib_fresh_for_prediction", return_value=(True, "ok", date(2026, 7, 28))),
            patch("server.research.composite._load_valid_factors_sync", return_value=factors),
            patch(
                "server.research.factor_cross_section.load_factor_cross_sections_for_day",
                return_value=fake_cs,
            ) as batch_mock,
        ):
            result = rank_by_composite(as_of=date(2026, 7, 28))

        batch_mock.assert_called_once()
        self.assertTrue(result.get("ok"))
        self.assertGreater(len(result.get("long") or []), 0)

    def test_load_for_day_falls_back_to_preload(self) -> None:
        factors = [{"id": "f1", "name": "x", "formula": "Rank($close,5)", "universe": "CSI300"}]
        with (
            patch(
                "server.research.factor_cross_section.load_cross_sections_from_db_sync",
                return_value={"f1": {}},
            ),
            patch(
                "server.research.factor_cross_section.compute_cross_sections_via_preload",
                return_value={"f1": {"2026-07-28": {"600519": 1.5}}},
            ),
        ):
            out = load_factor_cross_sections_for_day(
                factors, trade_date=date(2026, 7, 28), universe="csi300"
            )
        self.assertEqual(out["f1"]["600519"], 1.5)


if __name__ == "__main__":
    unittest.main()
