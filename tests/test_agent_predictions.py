"""Tests for agent prediction PIT snapshots and settlement."""

from __future__ import annotations

import unittest
import unittest.mock
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

from server.research.agent_predictions import top_factors_from_contribs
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


class SettleTests(unittest.IsolatedAsyncioTestCase):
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

        db = MagicMock()
        with patch(
            "server.research.agent_predictions._eod_close",
            new=AsyncMock(return_value=(date(2026, 7, 2), 102.0)),
        ):
            changed = await _settle_row(db, row, as_of=date(2026, 7, 5))
        self.assertTrue(changed)
        self.assertAlmostEqual(float(row.ret_t1), 0.02)
        self.assertTrue(row.hit_t1)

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

        db = MagicMock()
        with patch(
            "server.research.agent_predictions._eod_close",
            new=AsyncMock(return_value=(date(2026, 7, 8), 98.0)),
        ):
            changed = await _settle_row(db, row, as_of=date(2026, 7, 10))
        self.assertTrue(changed)
        self.assertIsNotNone(row.ret_t5)


if __name__ == "__main__":
    unittest.main()
