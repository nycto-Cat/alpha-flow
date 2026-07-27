"""query_news: local KB merge + freshness source_ok vs content age."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

from server.config import Settings
from server.core.freshness_policy import evaluate_tool_freshness
from server.core.tools import ToolResult

CN = ZoneInfo("Asia/Shanghai")


def _old_em_df(days_ago: int = 3) -> pd.DataFrame:
    pub = (datetime.now(CN) - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
    return pd.DataFrame(
        [
            {
                "新闻标题": "东财旧闻测试",
                "发布时间": pub,
                "新闻内容": "三天前的新闻",
                "新闻链接": "https://example.com/em-old",
            }
        ]
    )


class TestQueryNewsKbMerge(unittest.TestCase):
    def setUp(self) -> None:
        import server.plugins.akshare_bridge as bridge

        bridge._EM_NEWS_DEAD = False
        bridge._EM_NEWS_FAIL_COUNT = 0

    def test_kb_merge_prefers_today_local_over_old_em(self) -> None:
        today = datetime.now(CN).replace(microsecond=0)
        today_iso = today.isoformat()
        kb_rows = [
            {
                "title": "本地RSS今日新闻 600519",
                "published_at": today_iso,
                "content": "rss body",
                "url": "https://example.com/rss-today",
                "_kb": True,
            }
        ]

        def fake_run_coro(factory, *, timeout=120, label="async"):  # noqa: ANN001
            if label == "kb_news":
                return kb_rows
            if label == "news_ingest":
                return 0
            if label == "akshare":
                return _old_em_df(3)
            # default: run factory if sync-compatible
            try:
                import asyncio

                return asyncio.run(factory())
            except Exception:
                return factory()

        with (
            patch("server.plugins.akshare_bridge._ak_call", return_value=_old_em_df(3)),
            patch("server.core.loopref.run_coro_on_main", side_effect=fake_run_coro),
            patch(
                "server.market.instrument_registry.resolve_stock",
                return_value={"code": "600519", "name": "贵州茅台", "index_name": None},
            ),
        ):
            from server.plugins import akshare_bridge as bridge

            tr = bridge.query_news("600519", limit=10, skip_ingest=True)

        self.assertTrue(tr.data.get("source_ok"))
        self.assertIn("kb", (tr.source or "").lower())
        titles = [it.get("title") for it in tr.data.get("items") or []]
        self.assertIn("本地RSS今日新闻 600519", titles)
        latest = tr.data.get("latest_item_at") or ""
        self.assertTrue(latest.startswith(today.strftime("%Y-%m-%d")))
        # data_asof = fetched_at ≈ now
        age_s = abs((datetime.now(timezone.utc) - tr.data_asof.astimezone(timezone.utc)).total_seconds())
        self.assertLess(age_s, 120)

    def test_all_external_fail_empty_kb_degraded(self) -> None:
        def fake_run_coro(factory, *, timeout=120, label="async"):  # noqa: ANN001
            if label == "kb_news":
                return []
            if label == "akshare":
                raise RuntimeError("em down")
            raise RuntimeError(f"unexpected {label}")

        with (
            patch(
                "server.plugins.akshare_bridge._ak_call",
                side_effect=RuntimeError("em down"),
            ),
            patch("server.core.loopref.run_coro_on_main", side_effect=fake_run_coro),
            patch(
                "server.market.instrument_registry.resolve_stock",
                return_value={"code": "600519", "name": "贵州茅台", "index_name": None},
            ),
            patch(
                "server.market.cninfo.fetch_sina_bulletins",
                side_effect=RuntimeError("sina down"),
            ),
            patch(
                "server.market.org_map.get_org_map_sync",
                return_value={},
            ),
        ):
            from server.plugins import akshare_bridge as bridge

            tr = bridge.query_news("600519", limit=5, skip_ingest=True)

        self.assertTrue(tr.data.get("degraded"))
        self.assertEqual(tr.data.get("items"), [])
        self.assertNotEqual(tr.data.get("source_ok"), True)


class TestNewsFreshnessPolicy(unittest.TestCase):
    def test_old_content_source_ok_info_not_veto(self) -> None:
        """知识库无该股 + EM 仅有 3 天前新闻：news_content_age=info，无 freshness veto。"""
        now = datetime(2026, 7, 27, 16, 0, tzinfo=CN)
        fri_close = datetime(2026, 7, 27, 15, 0, tzinfo=CN)
        old_item = datetime(2026, 7, 23, 10, 0, tzinfo=CN)
        fetched = now
        settings = Settings(freshness_daily_days=1)
        tr = ToolResult(
            data={
                "items": [{"title": "旧闻", "published_at": old_item.isoformat()}],
                "source_ok": True,
                "fetched_at": fetched.isoformat(),
                "latest_item_at": old_item.isoformat(),
            },
            summary="news",
            source="akshare.news.em",
            data_asof=fetched.astimezone(timezone.utc),
            granularity="daily",
        )
        with patch("server.core.freshness_policy.last_trading_close", return_value=fri_close):
            issues = evaluate_tool_freshness(tr, settings=settings, now=now)
        by_code = {i["code"]: i for i in issues}
        self.assertNotIn("freshness", by_code)
        self.assertIn("news_content_age", by_code)
        self.assertEqual(by_code["news_content_age"]["severity"], "info")

    def test_degraded_without_source_ok_still_vetoes_on_old_asof(self) -> None:
        """外源失败路径（无 source_ok）：仍走 daily，旧 data_asof → freshness veto。"""
        now = datetime(2026, 7, 27, 16, 0, tzinfo=CN)
        fri_close = datetime(2026, 7, 27, 15, 0, tzinfo=CN)
        old_asof = datetime(2026, 7, 23, 15, 0, tzinfo=CN)
        settings = Settings(freshness_daily_days=1)
        tr = ToolResult(
            data={"items": [], "degraded": True},
            summary="degraded",
            source="akshare.news.degraded",
            data_asof=old_asof.astimezone(timezone.utc),
            granularity="daily",
        )
        with patch("server.core.freshness_policy.last_trading_close", return_value=fri_close):
            issues = evaluate_tool_freshness(tr, settings=settings, now=now)
        codes = [i["code"] for i in issues]
        self.assertIn("freshness", codes)
        self.assertTrue(any(i["severity"] == "veto" for i in issues if i["code"] == "freshness"))


class TestEmNewsDeadSkip(unittest.TestCase):
    def setUp(self) -> None:
        import server.plugins.akshare_bridge as bridge

        bridge._EM_NEWS_DEAD = False
        bridge._EM_NEWS_FAIL_COUNT = 0

    def test_em_dead_after_three_failures(self) -> None:
        import server.plugins.akshare_bridge as bridge

        def fail_ak(*_a, **_k):  # noqa: ANN001
            raise RuntimeError("em boom")

        def fake_run_coro(factory, *, timeout=120, label="async"):  # noqa: ANN001
            if label == "kb_news":
                return []
            if label == "akshare":
                raise RuntimeError("em boom")
            return []

        with (
            patch.object(bridge, "_ak_call", side_effect=fail_ak),
            patch("server.core.loopref.run_coro_on_main", side_effect=fake_run_coro),
            patch(
                "server.market.instrument_registry.resolve_stock",
                return_value={"code": "600519", "name": "贵州茅台", "index_name": None},
            ),
            patch("server.market.cninfo.fetch_sina_bulletins", return_value=[]),
            patch("server.market.org_map.get_org_map_sync", return_value={}),
        ):
            for _ in range(3):
                bridge.query_news("600519", limit=3, skip_ingest=True)
        self.assertTrue(bridge._EM_NEWS_DEAD)
        self.assertGreaterEqual(bridge._EM_NEWS_FAIL_COUNT, 3)


if __name__ == "__main__":
    unittest.main()
