"""Main-loop bridge for sync tools + screen_stocks / macro stale warnings."""

from __future__ import annotations

import asyncio
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from server.core import loopref
from server.plugins.akshare_bridge import build_summary, collect_stale_indicators


class TestLooprefBridge(unittest.TestCase):
    def tearDown(self) -> None:
        loopref.set_main_loop(None)

    def test_cli_path_asyncio_run_when_no_main_loop(self) -> None:
        loopref.set_main_loop(None)
        seen: list[str] = []

        async def _work() -> str:
            seen.append("ran")
            return "ok"

        out = loopref.run_coro_on_main(lambda: _work(), label="test")
        self.assertEqual(out, "ok")
        self.assertEqual(seen, ["ran"])

    def test_worker_bridges_to_registered_main_loop(self) -> None:
        async def _host() -> None:
            loop = asyncio.get_running_loop()
            loopref.set_main_loop(loop)
            marker: list[int] = []

            async def _on_main() -> str:
                marker.append(id(asyncio.get_running_loop()))
                return "bridged"

            def _worker() -> str:
                return loopref.run_coro_on_main(lambda: _on_main(), timeout=10, label="bridge")

            # Must keep the main loop pumping — never block it on fut.result.
            result = await asyncio.to_thread(_worker)
            self.assertEqual(result, "bridged")
            self.assertEqual(marker, [id(loop)])

        asyncio.run(_host())

    def test_inline_on_main_raises_deadlock_guard(self) -> None:
        async def _host() -> None:
            loopref.set_main_loop(asyncio.get_running_loop())

            async def _noop() -> int:
                return 1

            with self.assertRaises(RuntimeError) as ctx:
                loopref.run_coro_on_main(lambda: _noop(), label="deadlock")
            self.assertIn("死锁", str(ctx.exception))

        asyncio.run(_host())


class TestScreenStocksBridge(unittest.TestCase):
    def tearDown(self) -> None:
        loopref.set_main_loop(None)

    def test_screen_stocks_cli_branch_no_main_loop(self) -> None:
        from server.market.screen_tool import screen_stocks

        fake = {
            "items": [
                {
                    "symbol": "000001",
                    "name": "平安银行",
                    "change_pct": 1.2,
                    "total_market_cap_yi": 2000,
                    "pe": 5.0,
                }
            ],
            "hit_count": 1,
            "snapshot_time": "2026-07-22T15:00:00+08:00",
            "source": "akshare.spot_em",
            "data_label": "最近收盘数据",
            "degraded_note": None,
        }
        loopref.set_main_loop(None)
        with patch("server.market.snapshots.screen_async", return_value=fake) as m:
            # screen_async is awaited; patch as AsyncMock-like via side_effect
            async def _fake(*_a, **_k):
                return fake

            m.side_effect = _fake
            tr = screen_stocks(pe_max=20, top_n=10)
        self.assertIn("命中 1", tr.summary)
        self.assertNotIn("different loop", tr.summary.lower())
        self.assertEqual(tr.data.get("hit_count"), 1)

    def test_screen_stocks_from_worker_with_main_loop(self) -> None:
        from server.market.screen_tool import screen_stocks

        fake = {
            "items": [{"symbol": "600000", "name": "浦发", "change_pct": 0.5, "pe": 6}],
            "hit_count": 3,
            "snapshot_time": "2026-07-22T15:00:00+08:00",
            "source": "akshare.spot_em",
            "data_label": "最近收盘数据",
            "degraded_note": None,
        }

        async def _host() -> None:
            loopref.set_main_loop(asyncio.get_running_loop())

            async def _fake(*_a, **_k):
                return fake

            with patch("server.market.snapshots.screen_async", side_effect=_fake):
                tr = await asyncio.to_thread(screen_stocks, pe_max=20, top_n=10)
            self.assertEqual(tr.data.get("hit_count"), 3)
            self.assertIn("命中 3", tr.summary)

        asyncio.run(_host())


class TestScreenSyncStillCallable(unittest.TestCase):
    def test_screen_sync_pure_thread(self) -> None:
        from server.market import screen_sync as mod

        meta = {
            "count": 1,
            "snapshot_time": "2026-07-22T15:00:00+08:00",
            "source": "akshare.spot_em",
            "session_active": False,
            "data_label": "最近收盘数据",
            "capabilities": {},
        }
        list_result = {
            "items": [{"symbol": "600000", "name": "浦发银行", "change_pct": 0.5, "pe": 6}],
            "total": 1,
            "snapshot_time": meta["snapshot_time"],
            "source": meta["source"],
            "session_active": False,
            "data_label": meta["data_label"],
            "view_mode": "live",
            "as_of": None,
            "capabilities": {},
            "field_notes": [],
            "filters_ignored": [],
        }
        with (
            patch.object(mod, "_snapshot_meta_sync", return_value=meta),
            patch.object(mod, "_list_snapshot_sync", return_value=list_result),
            patch.object(mod, "strip_unsupported_filters", side_effect=lambda f, **_: (f, [])),
        ):
            out = mod.screen_sync({"pe_max": 20}, top_n=10)
        self.assertEqual(out["hit_count"], 1)


class TestMacroStaleWarning(unittest.TestCase):
    def test_fifteen_month_old_series_warns(self) -> None:
        today = date(2026, 7, 22)
        old = (today - timedelta(days=15 * 30)).isoformat()
        data = {
            "cpi_yoy": {
                "label": "CPI同比",
                "series": [{"date": old, "value": 2.1}],
                "source": "akshare.cpi_yoy",
            }
        }
        stale = collect_stale_indicators(data, today=today)
        self.assertEqual(len(stale), 1)
        summary = build_summary(data, stale_indicators=stale)
        self.assertIn("⚠️ 宏观数据滞后", summary)
        self.assertIn("请谨慎用于当前周期判断", summary)

    def test_fresh_series_no_stale(self) -> None:
        today = date(2026, 7, 22)
        recent = (today - timedelta(days=20)).isoformat()
        data = {
            "pmi_manufacturing": {
                "label": "制造业PMI",
                "series": [{"date": recent, "value": 50.1}],
            }
        }
        stale = collect_stale_indicators(data, today=today)
        self.assertEqual(stale, [])
        self.assertNotIn("⚠️", build_summary(data, stale_indicators=stale))


if __name__ == "__main__":
    unittest.main()
