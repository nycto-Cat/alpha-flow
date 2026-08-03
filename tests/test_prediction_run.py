"""Tests for T+1 prediction run mutex."""

from __future__ import annotations

import asyncio
import unittest

from server.research.prediction_run import (
    PredictionRunConflict,
    prediction_run_guard,
    prediction_run_status,
)


class PredictionRunGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        from server.research import prediction_run as pr

        pr._PRED_RUN_STATE.update(
            running=False,
            started_at=None,
            finished_at=None,
            trigger=None,
            last_ok=None,
            last_message=None,
        )

    def test_conflict_when_locked(self) -> None:
        async def _run() -> None:
            async with prediction_run_guard("manual"):
                status = prediction_run_status()
                self.assertTrue(status["running"])
                self.assertEqual(status["trigger"], "manual")
                with self.assertRaises(PredictionRunConflict):
                    async with prediction_run_guard("scheduler"):
                        pass

        asyncio.run(_run())

    def test_status_serializes_datetimes(self) -> None:
        async def _run() -> None:
            async with prediction_run_guard("manual"):
                status = prediction_run_status()
                self.assertIn("2026", status["started_at"])
                self.assertNotIn("+00:00", status["started_at"])

        asyncio.run(_run())
        status = prediction_run_status()
        self.assertFalse(status["running"])
        self.assertIsInstance(status.get("finished_at"), str)
        self.assertNotIn("+00:00", status.get("finished_at") or "")


if __name__ == "__main__":
    unittest.main()
