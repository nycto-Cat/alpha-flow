"""Tests for agent prediction PIT snapshots and settlement."""

from __future__ import annotations

import unittest
import unittest.mock
from contextlib import contextmanager
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from server.research.agent_predictions import (
    sanitize_top_factors,
    settle_predictions,
    top_factors_from_contribs,
)
from server.research.pit_snapshot import assert_pit_dates, trading_days_on_or_before


class TopFactorsTests(unittest.TestCase):
    def test_contribution_mapping_and_top3(self) -> None:
        contribs = [
            {"name": "A", "z": 1.2, "contrib": 0.36, "weight": 0.3},
            {"name": "B", "z": -0.5, "contrib": -0.10, "weight": 0.2},
            {"name": "C", "z": 0.8, "contrib": 0.16, "weight": 0.2},
            {"name": "D", "z": 0.1, "contrib": 0.01, "weight": 0.1},
        ]
        tops = top_factors_from_contribs(contribs)
        self.assertEqual(len(tops), 3)
        self.assertEqual(tops[0]["name"], "A")
        self.assertAlmostEqual(float(tops[0]["contribution"]), 0.36)
        self.assertAlmostEqual(float(tops[0]["value"]), 1.2)

    def test_filters_non_finite(self) -> None:
        contribs = [
            {"name": "NaN", "z": float("nan"), "contrib": 0.5},
            {"name": "Ok", "z": 1.0, "contrib": 0.3},
            {"name": "Inf", "z": float("inf"), "contrib": 0.2},
        ]
        tops = top_factors_from_contribs(contribs)
        self.assertEqual(len(tops), 1)
        self.assertEqual(tops[0]["name"], "Ok")

    def test_sanitize_stored_top_factors(self) -> None:
        stored = [
            {"name": "A", "value": float("nan"), "contribution": 0.1},
            {"name": "B", "value": 1.2, "contribution": 0.36},
        ]
        cleaned = sanitize_top_factors(stored)
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["name"], "B")


class Support5dWindowTests(unittest.TestCase):
    def test_weekday_fallback_excludes_weekends(self) -> None:
        ref = date(2026, 8, 3)
        days = trading_days_on_or_before(ref, 5)
        self.assertEqual(len(days), 5)
        self.assertTrue(all(d.weekday() < 5 for d in days))
        self.assertEqual(days[-1], ref)

    def test_insufficient_days_annotated_in_support_meta(self) -> None:
        from server.research.pit_snapshot import support_5d_pit

        with (
            patch("server.research.pit_snapshot.trading_days_on_or_before", return_value=[date(2026, 8, 3)]),
            patch("server.research.pit_snapshot._qlib_lows", return_value={}),
            patch("server.storage.db_sync.sync_session") as mock_sess,
        ):
            db = MagicMock()
            mock_sess.return_value.__enter__.return_value = db
            db.execute.return_value.all.return_value = [(date(2026, 8, 3), 10.0)]
            val, meta = support_5d_pit("600519", date(2026, 8, 3))
        self.assertEqual(val, 10.0)
        self.assertTrue(meta.get("support_5d_insufficient"))


class PitDisciplineTests(unittest.TestCase):
    def test_assert_pit_dates_raises_on_future(self) -> None:
        with self.assertRaises(ValueError):
            assert_pit_dates(date(2026, 8, 1), [date(2026, 8, 2)])

    def test_price_uses_on_or_before_predict_date(self) -> None:
        from server.research.pit_snapshot import price_at_predict_pit

        predict = date(2026, 7, 31)
        with patch("server.storage.db_sync.sync_session") as mock_sess:
            db = MagicMock()
            mock_sess.return_value.__enter__.return_value = db
            row = MagicMock()
            row.trade_date = date(2026, 7, 30)
            row.close = 99.5
            db.execute.return_value.scalar_one_or_none.return_value = row
            px, meta = price_at_predict_pit("600519", predict)
        self.assertEqual(px, 99.5)
        assert_pit_dates(predict, [row.trade_date])
        self.assertLessEqual(row.trade_date, predict)
        self.assertEqual(meta.get("price_trade_date"), "2026-07-30")


class PersistMeanAbsIcirTests(unittest.IsolatedAsyncioTestCase):
    async def test_persist_writes_mean_abs_icir_meta(self) -> None:
        from server.research.agent_predictions import persist_agent_predictions

        captured: list[dict] = []

        def capture_add(obj: Any) -> None:
            captured.append(
                {
                    "meta": dict(obj.meta or {}),
                    "symbol": obj.symbol,
                }
            )

        mock_db = MagicMock()
        mock_db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None)))
        mock_db.add = capture_add
        mock_db.commit = AsyncMock()

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

        result = {
            "ok": True,
            "date": "2026-08-01",
            "target_date": "2026-08-04",
            "mean_abs_icir": 0.42,
            "regime": "bull",
            "long": [
                {
                    "symbol": "600519",
                    "name": "茅台",
                    "score": 2.0,
                    "rank": 1,
                    "side": "long",
                    "contributions": [{"name": "A", "z": 1.0, "contrib": 0.3, "weight": 0.3}],
                }
            ],
            "short": [],
        }

        with (
            patch("server.research.agent_predictions.get_session_factory", return_value=mock_factory),
            patch("server.research.agent_predictions.price_at_predict_pit", return_value=(100.0, {})),
            patch("server.research.agent_predictions.support_5d_pit", return_value=(99.0, {})),
        ):
            out = await persist_agent_predictions(result)

        self.assertEqual(out["saved"], 1)
        self.assertEqual(len(captured), 1)
        self.assertAlmostEqual(float(captured[0]["meta"]["mean_abs_icir"]), 0.42)


class SettleTests(unittest.IsolatedAsyncioTestCase):
    @contextmanager
    def _settle_mocks(self, t1_date: date, price: float, *, fb: str | None = None):
        with (
            patch(
                "server.research.agent_predictions.stock_daily_coverage",
                new=AsyncMock(return_value={"ok": True, "ratio": 0.9, "trade_date": t1_date.isoformat()}),
            ),
            patch(
                "server.research.agent_predictions._resolve_settle_price",
                new=AsyncMock(return_value=(t1_date, price, fb)),
            ),
        ):
            yield

    async def test_settle_row_writes_ret_t1(self) -> None:
        from server.research.agent_predictions import _settle_row

        row = MagicMock()
        row.symbol = "600519"
        row.predict_date = date(2026, 7, 1)
        row.target_date = date(2026, 7, 2)
        row.direction = "long"
        row.price_at_predict = 100.0
        row.ret_t1 = None
        row.ret_t5 = None
        row.meta = {}

        db = MagicMock()
        cov: dict[str, dict] = {}
        deferred: dict[str, str] = {}
        with self._settle_mocks(date(2026, 7, 2), 102.0):
            changed = await _settle_row(
                db,
                row,
                as_of=date(2026, 7, 5),
                deferred_dates=deferred,
                coverage_cache=cov,
            )
        self.assertTrue(changed)
        self.assertAlmostEqual(float(row.ret_t1), 0.02)
        self.assertTrue(row.hit_t1)

    async def test_settle_defers_when_archive_not_ready(self) -> None:
        from server.research.agent_predictions import _settle_row

        row = MagicMock()
        row.symbol = "600519"
        row.predict_date = date(2026, 7, 31)
        row.target_date = date(2026, 8, 3)
        row.direction = "long"
        row.price_at_predict = 100.0
        row.ret_t1 = None
        row.ret_t5 = None
        row.meta = {}

        db = MagicMock()
        deferred: dict[str, str] = {}
        cov: dict[str, dict] = {}
        with patch(
            "server.research.agent_predictions.stock_daily_coverage",
            new=AsyncMock(return_value={"ok": False, "ratio": 0.1, "trade_date": "2026-08-03"}),
        ):
            changed = await _settle_row(
                db,
                row,
                as_of=date(2026, 8, 3),
                deferred_dates=deferred,
                coverage_cache=cov,
            )
        self.assertFalse(changed)
        self.assertIn("2026-08-03", deferred)

    async def test_settle_fallback_requires_price_after_predict_date(self) -> None:
        from server.research.agent_predictions import _eod_close_fallback

        db = MagicMock()
        row_obj = MagicMock()
        row_obj.trade_date = date(2026, 7, 30)
        row_obj.close = 99.0
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = row_obj
        db.execute = AsyncMock(return_value=mock_result)
        td, px = await _eod_close_fallback(db, "600519", date(2026, 8, 3), after_date=date(2026, 7, 31))
        self.assertEqual(td, date(2026, 7, 30))
        self.assertEqual(px, 99.0)

    async def test_settle_row_idempotent_when_ret_t1_set(self) -> None:
        from server.research.agent_predictions import _settle_row

        row = MagicMock()
        row.symbol = "600519"
        row.predict_date = date(2026, 7, 1)
        row.target_date = date(2026, 7, 2)
        row.direction = "long"
        row.price_at_predict = 100.0
        row.ret_t1 = 0.02
        row.hit_t1 = True
        row.ret_t5 = None
        row.meta = {}

        db = MagicMock()
        cov: dict[str, dict] = {}
        deferred: dict[str, str] = {}
        with self._settle_mocks(date(2026, 7, 8), 98.0):
            changed = await _settle_row(
                db,
                row,
                as_of=date(2026, 7, 10),
                deferred_dates=deferred,
                coverage_cache=cov,
            )
        self.assertTrue(changed)
        self.assertIsNotNone(row.ret_t5)

    async def test_settle_counts_missing_baseline(self) -> None:
        row = MagicMock()
        row.symbol = "600519"
        row.predict_date = date(2026, 7, 1)
        row.price_at_predict = None

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [row]
        mock_db = MagicMock()
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_db.commit = AsyncMock()

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch("server.research.agent_predictions.get_session_factory", return_value=mock_factory):
            result = await settle_predictions(as_of=date(2026, 7, 10), limit=10)

        self.assertEqual(result["skipped_no_baseline"], 1)
        self.assertIn("600519@2026-07-01", result["skipped_symbols"])

    async def test_backfill_fills_baseline(self) -> None:
        from server.research.agent_predictions import backfill_missing_baselines

        row = MagicMock()
        row.symbol = "600519"
        row.predict_date = date(2026, 7, 1)
        row.price_at_predict = None
        row.meta = {}

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [row]
        mock_db = MagicMock()
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_db.commit = AsyncMock()

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("server.research.agent_predictions.get_session_factory", return_value=mock_factory),
            patch(
                "server.research.agent_predictions.price_at_predict_pit",
                return_value=(99.5, {"price_trade_date": "2026-06-30"}),
            ),
        ):
            result = await backfill_missing_baselines(dry_run=False)

        self.assertEqual(result["filled"], 1)
        self.assertEqual(row.price_at_predict, 99.5)


if __name__ == "__main__":
    unittest.main()
