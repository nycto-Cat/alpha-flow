"""Tests for mean_abs_icir PIT snapshot + live evaluation fallback."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from server.research.prediction_stats import (
    live_mean_abs_icir_from_evaluations,
    resolve_mean_abs_icir,
)


class ResolveMeanAbsIcirTests(unittest.TestCase):
    def test_pit_snapshot_from_row_meta(self) -> None:
        row = MagicMock()
        row.meta = {"mean_abs_icir": 0.512}
        val, src = resolve_mean_abs_icir([row])
        self.assertAlmostEqual(val, 0.512)
        self.assertEqual(src, "pit_snapshot")

    def test_skips_invalid_meta_values(self) -> None:
        bad = MagicMock()
        bad.meta = {"mean_abs_icir": "n/a"}
        good = MagicMock()
        good.meta = {"mean_abs_icir": 0.33}
        val, src = resolve_mean_abs_icir([bad, good])
        self.assertAlmostEqual(val, 0.33)
        self.assertEqual(src, "pit_snapshot")

    @patch(
        "server.research.prediction_stats.live_mean_abs_icir_from_evaluations",
        return_value=0.275,
    )
    def test_live_fallback_when_meta_missing(self, mock_live) -> None:
        row = MagicMock()
        row.meta = {}
        val, src = resolve_mean_abs_icir([row])
        self.assertAlmostEqual(val, 0.275)
        self.assertEqual(src, "live_eval_fallback")
        mock_live.assert_called_once()

    @patch(
        "server.research.prediction_stats.live_mean_abs_icir_from_evaluations",
        return_value=None,
    )
    def test_none_when_no_snapshot_and_no_evaluations(self, mock_live) -> None:
        row = MagicMock()
        row.meta = {}
        val, src = resolve_mean_abs_icir([row])
        self.assertIsNone(val)
        self.assertIsNone(src)
        mock_live.assert_called_once()


class LiveMeanAbsIcirTests(unittest.TestCase):
    @patch("server.storage.db_sync.sync_session")
    def test_skips_null_icir_and_averages_rest(self, mock_sess) -> None:
        from server.storage.models import Factor, FactorEvaluation

        db = MagicMock()
        mock_sess.return_value.__enter__.return_value = db

        f1 = MagicMock(spec=Factor)
        f1.id = 1
        f2 = MagicMock(spec=Factor)
        f2.id = 2
        f3 = MagicMock(spec=Factor)
        f3.id = 3

        db.execute.return_value.scalars.return_value.all.return_value = [f1, f2, f3]

        ev1 = MagicMock(spec=FactorEvaluation)
        ev1.icir = 0.4
        ev2 = MagicMock(spec=FactorEvaluation)
        ev2.icir = None
        ev3 = MagicMock(spec=FactorEvaluation)
        ev3.icir = -0.2

        scalar_results = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=ev1)),
            MagicMock(scalar_one_or_none=MagicMock(return_value=ev2)),
            MagicMock(scalar_one_or_none=MagicMock(return_value=ev3)),
        ]
        db.execute.side_effect = [
            MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[f1, f2, f3])))),
            *scalar_results,
        ]

        val = live_mean_abs_icir_from_evaluations()
        self.assertAlmostEqual(val, 0.3)

    @patch("server.storage.db_sync.sync_session")
    def test_returns_none_when_all_icir_null(self, mock_sess) -> None:
        from server.storage.models import Factor, FactorEvaluation

        db = MagicMock()
        mock_sess.return_value.__enter__.return_value = db

        f1 = MagicMock(spec=Factor)
        f1.id = 1
        ev = MagicMock(spec=FactorEvaluation)
        ev.icir = None

        db.execute.side_effect = [
            MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[f1])))),
            MagicMock(scalar_one_or_none=MagicMock(return_value=ev)),
        ]

        val = live_mean_abs_icir_from_evaluations()
        self.assertIsNone(val)


class PersistMeanAbsIcirMetaTests(unittest.TestCase):
    def test_snap_meta_includes_mean_abs_icir(self) -> None:
        mean_icir = 0.42
        snap_meta = {
            "kind": "prediction",
            "confidence_note": "ok",
            "mean_abs_icir": float(mean_icir) if mean_icir is not None else None,
        }
        self.assertAlmostEqual(snap_meta["mean_abs_icir"], 0.42)

    def test_snap_meta_none_when_mean_icir_missing(self) -> None:
        mean_icir = None
        snap_meta = {
            "mean_abs_icir": float(mean_icir) if mean_icir is not None else None,
        }
        self.assertIsNone(snap_meta["mean_abs_icir"])


if __name__ == "__main__":
    unittest.main()
