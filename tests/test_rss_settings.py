"""Unit tests for RSS feed settings validation and news_ingest empty/partial paths."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

from server.knowledge.rss_settings import (
    DEFAULT_RSSHUB_BASE,
    recommended_feeds,
    validate_rss_config,
)
from server.scheduler import builtin_jobs


class TestValidateRssConfig(unittest.TestCase):
    def test_default_ok(self) -> None:
        cfg = validate_rss_config(
            {
                "rsshub_base": DEFAULT_RSSHUB_BASE,
                "per_feed_limit": 10,
                "feeds": [],
            }
        )
        self.assertEqual(cfg["feeds"], [])
        self.assertEqual(cfg["per_feed_limit"], 10)

    def test_bad_url_rejected(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            validate_rss_config(
                {
                    "rsshub_base": "http://127.0.0.1:1200",
                    "per_feed_limit": 5,
                    "feeds": [{"name": "a", "url": "ftp://x", "enabled": True}],
                }
            )
        self.assertIn("http", str(ctx.exception).lower())

    def test_duplicate_name_rejected(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            validate_rss_config(
                {
                    "rsshub_base": "http://127.0.0.1:1200",
                    "per_feed_limit": 5,
                    "feeds": [
                        {"name": "中新网", "url": "https://a.example/x.xml"},
                        {"name": "中新网", "url": "https://b.example/y.xml"},
                    ],
                }
            )
        self.assertIn("重复", str(ctx.exception))

    def test_too_many_feeds(self) -> None:
        feeds = [
            {"name": f"f{i}", "url": f"https://example.com/{i}.xml", "enabled": True}
            for i in range(51)
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_rss_config(
                {
                    "rsshub_base": "https://rsshub.example",
                    "per_feed_limit": 5,
                    "feeds": feeds,
                }
            )
        self.assertIn("50", str(ctx.exception))

    def test_per_feed_limit_bounds(self) -> None:
        with self.assertRaises(ValueError):
            validate_rss_config(
                {
                    "rsshub_base": "http://127.0.0.1:1200",
                    "per_feed_limit": 0,
                    "feeds": [],
                }
            )
        with self.assertRaises(ValueError):
            validate_rss_config(
                {
                    "rsshub_base": "http://127.0.0.1:1200",
                    "per_feed_limit": 51,
                    "feeds": [],
                }
            )

    def test_bad_rsshub_base(self) -> None:
        with self.assertRaises(ValueError):
            validate_rss_config({"rsshub_base": "not-a-url", "per_feed_limit": 5, "feeds": []})


class TestRecommendedFeeds(unittest.TestCase):
    def test_base_replaced(self) -> None:
        items = recommended_feeds("http://rsshub.local:1200")
        names = {i["name"] for i in items}
        self.assertIn("中新网财经", names)
        self.assertIn("财联社电报", names)
        cls = next(i for i in items if i["name"] == "财联社电报")
        self.assertTrue(cls["url"].startswith("http://rsshub.local:1200/"))
        self.assertNotIn("{BASE}", cls["url"])


class TestJobNewsIngest(unittest.IsolatedAsyncioTestCase):
    async def test_empty_feeds_skips_placeholder(self) -> None:
        publish = AsyncMock(return_value={"ok": True})
        anns = AsyncMock(return_value=[{"ok": True}])
        ingest = AsyncMock()
        with (
            patch("server.knowledge.rss_settings.get_rss_config", new=AsyncMock(
                return_value={
                    "rsshub_base": DEFAULT_RSSHUB_BASE,
                    "per_feed_limit": 10,
                    "feeds": [],
                }
            )),
            patch.object(builtin_jobs.ann_conn, "ingest_announcements", new=anns),
            patch.object(builtin_jobs.rss_conn, "ingest_rss", new=ingest),
            patch.object(builtin_jobs, "publish_proactive", new=publish),
        ):
            await builtin_jobs.job_news_ingest("job_test")
        ingest.assert_not_called()
        publish.assert_awaited_once()
        kwargs = publish.await_args.kwargs
        self.assertIn("未配置订阅源", kwargs.get("title") or "")
        self.assertIn("设置 → 新闻订阅", kwargs.get("body") or "")
        self.assertNotIn("example.invalid", kwargs.get("body") or "")

    async def test_partial_failure_isolated(self) -> None:
        publish = AsyncMock(return_value={"ok": True})
        anns = AsyncMock(return_value=[])
        ok_rows = [{"ok": True, "job_id": "1"}, {"ok": True, "job_id": "2"}]
        fail_rows = [{"ok": False, "error": "timeout"}]

        async def _ingest(url: str, *, limit: int = 10) -> list[dict[str, Any]]:
            if "good" in url:
                return ok_rows
            return fail_rows

        record_ok = AsyncMock()
        record_fail = AsyncMock(return_value=3)

        with (
            patch("server.knowledge.rss_settings.get_rss_config", new=AsyncMock(
                return_value={
                    "rsshub_base": DEFAULT_RSSHUB_BASE,
                    "per_feed_limit": 5,
                    "feeds": [
                        {
                            "name": "好源",
                            "url": "https://good.example/a.xml",
                            "enabled": True,
                            "category": "快讯",
                        },
                        {
                            "name": "坏源",
                            "url": "https://bad.example/b.xml",
                            "enabled": True,
                            "category": "快讯",
                        },
                    ],
                }
            )),
            patch("server.knowledge.rss_settings.record_feed_success", new=record_ok),
            patch("server.knowledge.rss_settings.record_feed_failure", new=record_fail),
            patch.object(builtin_jobs.ann_conn, "ingest_announcements", new=anns),
            patch.object(builtin_jobs.rss_conn, "ingest_rss", new=AsyncMock(side_effect=_ingest)),
            patch.object(builtin_jobs, "publish_proactive", new=publish),
        ):
            await builtin_jobs.job_news_ingest("job_test")

        record_ok.assert_awaited()
        record_fail.assert_awaited()
        body = publish.await_args.kwargs.get("body") or ""
        self.assertIn("好源 成功2/失败0", body)
        self.assertIn("坏源", body)
        self.assertIn("建议检查", body)


if __name__ == "__main__":
    unittest.main()
