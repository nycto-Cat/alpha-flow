"""Tests for monitor lifecycle and recovery classification."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from server.scheduler.monitor_checks import CheckResult
from server.scheduler.recovery import (
    FAILURE_PERSISTENT,
    FAILURE_TRANSIENT,
    classify_failure,
    process_job_failure,
)
from server.scheduler.monitors import tick_monitor


class TestClassifyFailure(unittest.TestCase):
    def test_transient_timeout(self) -> None:
        self.assertEqual(classify_failure(message="connection reset by peer"), FAILURE_TRANSIENT)

    def test_persistent_parse(self) -> None:
        self.assertEqual(classify_failure(message="parse error in data"), FAILURE_PERSISTENT)


class TestMonitorLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_success_marks_done_and_runs_action(self) -> None:
        mon = MagicMock()
        mon.id = "m1"
        mon.status = "active"
        mon.check_type = "quote_source_alive"
        mon.params = {}
        mon.attempts = 0
        mon.max_attempts = 3
        mon.check_interval_sec = 60
        mon.timeout_at = None
        mon.recovery_policy = "create_recovery_issue"
        mon.on_success_action = {"type": "run_handler", "handler": "custom", "job_id": "j1"}
        mon.name = "test"

        with (
            patch("server.scheduler.monitors.get_session_factory") as gf,
            patch("server.scheduler.monitors.run_check", new=AsyncMock(return_value=CheckResult(ok=True, detail={}, message="ok"))),
            patch("server.scheduler.monitors._execute_on_success_action", new=AsyncMock(return_value={"ok": True})) as action,
            patch("server.scheduler.monitors.update_monitor_progress", new=AsyncMock()),
        ):
            factory = MagicMock()
            db = AsyncMock()
            db.get = AsyncMock(return_value=mon)
            db.commit = AsyncMock()
            factory.return_value.__aenter__ = AsyncMock(return_value=db)
            factory.return_value.__aexit__ = AsyncMock(return_value=False)
            gf.return_value = factory

            out = await tick_monitor("m1")
            self.assertEqual(out.get("status"), "done")
            action.assert_awaited()

    async def test_failure_increments_attempts(self) -> None:
        mon = MagicMock()
        mon.id = "m2"
        mon.status = "active"
        mon.check_type = "minute_bars_ready"
        mon.params = {}
        mon.attempts = 1
        mon.max_attempts = 5
        mon.check_interval_sec = 300
        mon.timeout_at = None
        mon.recovery_policy = "create_recovery_issue"
        mon.on_success_action = {}
        mon.name = "mb"

        with (
            patch("server.scheduler.monitors.get_session_factory") as gf,
            patch(
                "server.scheduler.monitors.run_check",
                new=AsyncMock(return_value=CheckResult(ok=False, detail={}, message="not ready")),
            ),
        ):
            factory = MagicMock()
            db = AsyncMock()
            db.get = AsyncMock(return_value=mon)
            db.commit = AsyncMock()
            factory.return_value.__aenter__ = AsyncMock(return_value=db)
            factory.return_value.__aexit__ = AsyncMock(return_value=False)
            gf.return_value = factory

            out = await tick_monitor("m2")
            self.assertEqual(out.get("status"), "retry")
            self.assertEqual(mon.attempts, 2)


class TestRecoveryThreeWay(unittest.IsolatedAsyncioTestCase):
    async def test_transient_schedules_retry(self) -> None:
        with (
            patch("server.scheduler.recovery._load_job_recovery", new=AsyncMock(return_value={})),
            patch("server.scheduler.recovery._save_job_recovery", new=AsyncMock()) as save,
        ):
            out = await process_job_failure("job1", "capital_flow", "connection timeout")
            self.assertEqual(out["action"], "scheduled_retry")
            self.assertEqual(out["failure_class"], FAILURE_TRANSIENT)
            save.assert_awaited()

    async def test_persistent_creates_issue(self) -> None:
        with (
            patch("server.scheduler.recovery._load_job_recovery", new=AsyncMock(return_value={})),
            patch("server.scheduler.recovery.create_recovery_issue", new=AsyncMock(return_value="iss1")) as create,
            patch("server.scheduler.recovery.clear_job_recovery", new=AsyncMock()),
        ):
            out = await process_job_failure("job1", "capital_flow", "parse error invalid data")
            self.assertEqual(out["action"], "recovery_issue")
            self.assertEqual(out["failure_class"], FAILURE_PERSISTENT)
            create.assert_awaited()


class TestMinuteBarsReadyProbe(unittest.IsolatedAsyncioTestCase):
    async def test_probe_structure(self) -> None:
        from datetime import date

        from server.market.minute_bars import probe_minute_bars_ready

        with (
            patch("server.market.minute_bars.list_universe_symbols", new=AsyncMock(return_value=["600519"])),
            patch("server.market.minute_bars.fetch_minute_bars_daily", return_value=([], "minute.tx")),
            patch("server.market.minute_bars.asyncio.to_thread", new=AsyncMock(return_value=([], "minute.tx"))),
        ):
            detail = await probe_minute_bars_ready(trade_date=date(2026, 7, 30), sample_size=1, min_bars=1)
            self.assertIn("ready", detail)
            self.assertIn("trade_date", detail)


class TestRecordCostEventFailOpen(unittest.TestCase):
    """Ensure monitor check import chain does not break existing tests."""

    def test_classify_unknown(self) -> None:
        self.assertEqual(classify_failure(message="something weird"), "unknown")


if __name__ == "__main__":
    unittest.main()
