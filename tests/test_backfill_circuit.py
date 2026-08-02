"""Batch circuit breaker + failover message readability tests."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from server.market.errors import NoDataError, NoDataEverywhere, is_connection_class_failure
from server.market.failover import SourceSpec, failover_status, reset_failover_state, run_chain
from server.market.stock_daily_backfill import (
    _open_batch_circuit,
    _try_circuit_recovery,
    load_checkpoint,
    run_backfill,
    save_checkpoint,
)


class ConnectionFailureClassificationTests(unittest.TestCase):
    def test_no_data_everywhere_not_connection(self) -> None:
        exc = NoDataEverywhere("k", symbol="000001", no_data_sources=["em"])
        self.assertFalse(is_connection_class_failure(exc))

    def test_runtime_all_sources_connection(self) -> None:
        msg = "stock_daily 全部数据源失败：akshare.kline.em: ConnectionError: reset"
        self.assertTrue(is_connection_class_failure(msg=msg))


class FailoverMessageTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_failover_state()

    def tearDown(self) -> None:
        reset_failover_state()

    def test_cooling_sources_in_failure_message(self) -> None:
        key = "msg_test"
        calls = {"n": 0}

        def _boom():
            raise ConnectionError("reset")

        def _empty():
            raise NoDataError("empty", symbol="x", window="w", source="sina")

        # Trip sina/tx into cooldown first
        for _ in range(3):
            try:
                run_chain(
                    key,
                    [
                        SourceSpec("em", "akshare.kline.em", 1.0, _empty),
                        SourceSpec("sina", "akshare.kline.sina", 1.0, _boom),
                        SourceSpec("tx", "akshare.kline.tx", 1.0, _boom),
                    ],
                    per_source_cooldown=True,
                    fail_threshold=1,
                    cooldown_s=3600,
                )
            except (RuntimeError, NoDataEverywhere):
                pass

        st = failover_status(key)
        self.assertTrue(st["sources"]["sina"]["skipped"] or st["sources"]["tx"]["skipped"])

        with self.assertRaises(RuntimeError) as ctx:
            run_chain(
                key,
                [
                    SourceSpec("em", "akshare.kline.em", 1.0, _boom),
                    SourceSpec("sina", "akshare.kline.sina", 1.0, _empty),
                    SourceSpec("tx", "akshare.kline.tx", 1.0, _empty),
                ],
                per_source_cooldown=True,
                fail_threshold=1,
                cooldown_s=3600,
            )
        msg = str(ctx.exception)
        self.assertIn("全部数据源失败", msg)
        self.assertIn("akshare.kline.em", msg)
        self.assertIn("ConnectionError", msg)
        self.assertIn("熔断中", msg)


class PrimaryProbeThrottleTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_failover_state()

    def tearDown(self) -> None:
        reset_failover_state()

    def test_shared_probe_throttled_after_failures(self) -> None:
        shared = "stock_daily_backfill:qfq:primary_probe"
        key = "per_symbol:000001"

        def _empty():
            raise NoDataError("empty", symbol="000001", window="w", source="x")

        def _boom():
            raise ConnectionError("down")

        # Trip em on per-symbol key
        for _ in range(3):
            try:
                run_chain(
                    key,
                    [
                        SourceSpec("em", "akshare.kline.em", 1.0, _boom),
                        SourceSpec("sina", "akshare.kline.sina", 1.0, _empty),
                        SourceSpec("tx", "akshare.kline.tx", 1.0, _empty),
                    ],
                    per_source_cooldown=True,
                    fail_threshold=1,
                    cooldown_s=3600,
                    primary_probe_shared_key=shared,
                )
            except RuntimeError:
                pass

        st = failover_status(shared)
        self.assertGreaterEqual(st["sources"]["em"]["fail_count"], 1)

        calls = {"probe": 0}

        def _em_probe():
            calls["probe"] += 1
            raise ConnectionError("still down")

        # Second symbol: em cooling → probe blocked by shared throttle if within window
        with self.assertRaises(RuntimeError):
            run_chain(
                "per_symbol:000002",
                [
                    SourceSpec("em", "akshare.kline.em", 1.0, _em_probe),
                    SourceSpec("sina", "akshare.kline.sina", 1.0, _empty),
                    SourceSpec("tx", "akshare.kline.tx", 1.0, _empty),
                ],
                per_source_cooldown=True,
                fail_threshold=1,
                cooldown_s=3600,
                primary_probe_shared_key=shared,
            )
        # em may be attempted as probe at most once per shared throttle window
        self.assertLessEqual(calls["probe"], 2)


class BatchCircuitBreakerTests(unittest.TestCase):
    def test_consecutive_connection_failures_trip_circuit(self) -> None:
        os.environ["BACKFILL_CIRCUIT_CONSEC_FAILS"] = "5"
        from server.config import get_settings

        get_settings.cache_clear()

        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "cp.json"
            save_checkpoint({"done": [], "failed": {}, "source_counts": {}}, cp)

            conn_err = RuntimeError(
                "stock_daily_backfill:000401:qfq 全部数据源失败："
                "akshare.kline.em: ConnectionError: reset"
            )

            def _fetch_fail(*_a, **_k):
                raise conn_err

            alerts: list[str] = []

            def _capture_alert(**kwargs):
                alerts.append(kwargs.get("title", ""))
                return None

            with (
                patch("server.market.stock_daily_backfill.resolve_universe", return_value=[f"{i:06d}" for i in range(401, 420)]),
                patch("server.market.stock_daily_backfill.trade_dates_sina", return_value=[datetime(2026, 7, 31).date()]),
                patch("server.market.stock_daily_backfill.load_snapshot_meta_map_sync", return_value={}),
                patch("server.market.stock_daily_backfill.preload_active_no_data_skips", return_value=set()),
                patch("server.market.stock_daily_backfill._fetch_one", side_effect=_fetch_fail),
                patch("server.market.stock_daily_backfill._publish_alert_sync", side_effect=_capture_alert),
                patch("server.market.stock_daily_backfill._try_circuit_recovery", return_value=(True, None)),
            ):
                result = run_backfill(
                    universe="all",
                    workers=1,
                    checkpoint_path=cp,
                    reset_checkpoint=True,
                    progress_every=1000,
                    start="2026-07-01",
                    end="2026-07-31",
                )

            self.assertTrue(result.get("circuit_open"))
            ck = load_checkpoint(cp)
            self.assertIn("circuit_open", ck)
            self.assertTrue(any("熔断" in t for t in alerts))
            # Should not process all 19 symbols once circuit opens at 5
            self.assertLess(result.get("failed", 99), 19)

    def test_no_data_does_not_trip_circuit(self) -> None:
        os.environ["BACKFILL_CIRCUIT_CONSEC_FAILS"] = "3"
        from server.config import get_settings

        get_settings.cache_clear()

        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "cp.json"

            def _no_data(*_a, **_k):
                return {
                    "symbol": "x",
                    "ok": True,
                    "skipped_no_data": True,
                    "rows": 0,
                    "reason": "no_data",
                }

            with (
                patch("server.market.stock_daily_backfill.resolve_universe", return_value=["000401", "000402", "000403"]),
                patch("server.market.stock_daily_backfill.trade_dates_sina", return_value=[datetime(2026, 7, 31).date()]),
                patch("server.market.stock_daily_backfill.load_snapshot_meta_map_sync", return_value={}),
                patch("server.market.stock_daily_backfill.preload_active_no_data_skips", return_value=set()),
                patch("server.market.stock_daily_backfill._fetch_one", side_effect=_no_data),
                patch("server.market.stock_daily_backfill._try_circuit_recovery", return_value=(True, None)),
                patch("server.market.stock_daily_backfill._publish_alert_sync"),
            ):
                result = run_backfill(
                    universe="all",
                    workers=1,
                    checkpoint_path=cp,
                    reset_checkpoint=True,
                    progress_every=100,
                    start="2026-07-01",
                    end="2026-07-31",
                )

            ck = load_checkpoint(cp)
            self.assertNotIn("circuit_open", ck)
            self.assertFalse(result.get("circuit_open"))

    def test_circuit_recovery_after_wait(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "cp.json"
            opened = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()
            save_checkpoint(
                {
                    "done": [],
                    "failed": {},
                    "source_counts": {},
                    "circuit_open": {"opened_at": opened, "probe_fail_count": 0},
                },
                cp,
            )
            ckpt = load_checkpoint(cp)

            with patch(
                "server.market.stock_daily_backfill._fetch_one",
                return_value={"ok": True, "rows": 1, "source": "em", "source_label": "东财"},
            ):
                with patch("server.market.stock_daily_backfill._publish_alert_sync"):
                    proceed, reason = _try_circuit_recovery(
                        ckpt,
                        cp_path=cp,
                        start_s="2026-07-01",
                        end_s="2026-07-31",
                        trade_date_set={datetime(2026, 7, 31).date()},
                        snap_meta={},
                        pending=["000401"],
                    )
            self.assertTrue(proceed)
            self.assertIsNone(reason)
            self.assertNotIn("circuit_open", load_checkpoint(cp))


if __name__ == "__main__":
    unittest.main()
