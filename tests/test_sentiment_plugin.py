"""Tests for market_sentiment plugin."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd

from server.plugins.sentiment_plugin import (
    MarketSentimentPlugin,
    query_lhb,
    query_sentiment,
)


def _item(
    *,
    title: str,
    body: str = "",
    source: str = "rss:test",
    source_type: str = "news",
    data_asof: datetime | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        title=title,
        body=body,
        source=source,
        source_type=source_type,
        data_asof=data_asof or datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc),
    )


class SentimentPluginTests(unittest.TestCase):
    def test_query_sentiment_empty(self) -> None:
        with patch(
            "server.plugins.sentiment_plugin._run_async",
            return_value=[],
        ):
            result = query_sentiment(symbol="600000", days=7)
        self.assertEqual(result.data["news_count"], 0)
        self.assertIn("无本地舆情", result.summary)
        self.assertEqual(result.source, "plugin.market_sentiment")

    def test_query_sentiment_polarity(self) -> None:
        rows = [
            _item(title="公司中标重大合同", body="预增"),
            _item(title="股东减持公告", body=""),
        ]
        with patch(
            "server.plugins.sentiment_plugin._run_async",
            return_value=rows,
        ):
            result = query_sentiment(symbol="600000")
        self.assertEqual(result.data["news_count"], 2)
        self.assertEqual(result.data["pos_hits"], 1)
        self.assertEqual(result.data["neg_hits"], 1)
        self.assertEqual(result.data["sentiment_score"], 0.0)
        self.assertIn("极性得分", result.summary)
        self.assertEqual(len(result.data["headlines"]), 2)

    def test_query_sentiment_neutral_no_score_zero(self) -> None:
        rows = [_item(title="日常经营简报", body="无特殊事项")]
        with patch(
            "server.plugins.sentiment_plugin._run_async",
            return_value=rows,
        ):
            result = query_sentiment(symbol="600000")
        self.assertIsNone(result.data["sentiment_score"])
        self.assertNotEqual(result.data["sentiment_score"], 0)

    def test_query_lhb_empty_day(self) -> None:
        with patch(
            "server.plugins.sentiment_plugin._fetch_lhb_daily",
            return_value=pd.DataFrame(),
        ):
            result = query_lhb(date="20260201")
        self.assertTrue(result.data["ok"])
        self.assertEqual(result.data["total"], 0)
        self.assertIn("无龙虎榜数据", result.summary)

    def test_query_lhb_network_error(self) -> None:
        with patch(
            "server.plugins.sentiment_plugin._fetch_lhb_daily",
            side_effect=ConnectionError("timeout"),
        ):
            result = query_lhb(symbol="600000", date="20250228")
        self.assertFalse(result.data["ok"])
        self.assertIn("数据源不可用", result.summary)
        self.assertEqual(result.source, "akshare.lhb.sina")

    def test_query_lhb_symbol_filter(self) -> None:
        df = pd.DataFrame(
            [
                {"股票代码": "600000", "指标": "日涨幅偏离值达7%"},
                {"股票代码": "000001", "指标": "换手率达20%"},
            ]
        )
        with patch(
            "server.plugins.sentiment_plugin._fetch_lhb_daily",
            return_value=df,
        ):
            result = query_lhb(symbol="600000", date="20250228")
        self.assertTrue(result.data["ok"])
        self.assertEqual(len(result.data["rows"]), 1)
        self.assertIn("600000", result.summary)
        self.assertIn("上榜 1 次", result.summary)

    def test_plugin_spec_active(self) -> None:
        plugin = MarketSentimentPlugin()
        self.assertEqual(plugin.spec.status, "active")
        names = {t.name for t in plugin.tools()}
        self.assertEqual(names, {"query_sentiment", "query_lhb"})

    def test_healthcheck_requires_rows(self) -> None:
        plugin = MarketSentimentPlugin()
        with patch(
            "server.plugins.sentiment_plugin._knowledge_count_sync",
            return_value=0,
        ):
            self.assertFalse(plugin.healthcheck())
        with patch(
            "server.plugins.sentiment_plugin._knowledge_count_sync",
            return_value=3,
        ):
            self.assertTrue(plugin.healthcheck())

    def test_freshness_down_when_empty(self) -> None:
        plugin = MarketSentimentPlugin()
        with patch(
            "server.plugins.sentiment_plugin._max_news_ingested_at_sync",
            return_value=None,
        ):
            fr = plugin.freshness()
        self.assertEqual(fr.status, "down")
        self.assertIn("无数据", fr.detail)

    def test_freshness_sync_no_inline_bridge_error(self) -> None:
        """Direct sync freshness() must not hit loopref inline-bridge guard."""
        plugin = MarketSentimentPlugin()
        recent = datetime.now(timezone.utc) - timedelta(hours=2)
        with patch(
            "server.plugins.sentiment_plugin._max_news_ingested_at_sync",
            return_value=recent,
        ):
            fr = plugin.freshness()
        self.assertEqual(fr.status, "fresh")
        self.assertNotIn("内联桥接", fr.detail or "")
        self.assertIn("最新新闻", fr.detail or "")


if __name__ == "__main__":
    unittest.main()
