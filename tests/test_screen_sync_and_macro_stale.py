"""screen_stocks sync path + macro staleness warnings."""

from __future__ import annotations

import ast
import inspect
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from server.plugins.akshare_bridge import build_summary, collect_stale_indicators


class TestScreenToolNoCrossLoop(unittest.TestCase):
    def test_screen_tool_source_has_no_asyncio_run(self) -> None:
        path = Path(__file__).resolve().parents[1] / "server" / "market" / "screen_tool.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        src = path.read_text(encoding="utf-8")
        self.assertNotIn("asyncio.run", src)
        self.assertNotIn("screen_async", src)
        imports = [
            n.module
            for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom)
        ]
        self.assertIn("server.market.screen_sync", imports)

    def test_screen_stocks_calls_screen_sync_not_async(self) -> None:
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
        with patch("server.market.screen_tool.screen_sync", return_value=fake) as m:
            tr = screen_stocks(pe_max=20, top_n=10)
        m.assert_called_once()
        self.assertEqual(m.call_args.kwargs.get("top_n"), 10)
        self.assertIn("命中 1", tr.summary)
        self.assertNotIn("loop", tr.summary.lower())
        self.assertEqual(tr.data.get("hit_count"), 1)

    def test_screen_sync_callable_without_running_loop(self) -> None:
        """Pure-thread style: screen_sync must not require a running event loop."""
        from server.market import screen_sync as mod

        self.assertFalse(inspect.iscoroutinefunction(mod.screen_sync))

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
            patch.object(mod, "_list_snapshot_sync", return_value=list_result) as lst,
            patch.object(mod, "strip_unsupported_filters", side_effect=lambda f, **_: (f, [])),
        ):
            out = mod.screen_sync({"pe_max": 20}, top_n=10)
        lst.assert_called_once()
        self.assertEqual(out["hit_count"], 1)
        self.assertEqual(out["returned"], 1)
        self.assertIn("matched_rules", out["items"][0])


class TestMacroStaleWarning(unittest.TestCase):
    def test_fifteen_month_old_series_warns(self) -> None:
        today = date(2026, 7, 22)
        old = (today - timedelta(days=15 * 30)).isoformat()  # ~15 months
        data = {
            "cpi_yoy": {
                "label": "CPI同比",
                "series": [{"date": old, "value": 2.1}],
                "source": "akshare.cpi_yoy",
            }
        }
        stale = collect_stale_indicators(data, today=today)
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["indicator"], "cpi_yoy")
        self.assertGreaterEqual(stale[0]["lag_months"], 14)
        summary = build_summary(data, stale_indicators=stale)
        self.assertIn("⚠️ 宏观数据滞后", summary)
        self.assertIn("请谨慎用于当前周期判断", summary)
        self.assertIn(stale[0]["latest_date"], summary)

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
        summary = build_summary(data, stale_indicators=stale)
        self.assertNotIn("⚠️", summary)


if __name__ == "__main__":
    unittest.main()
