"""Stub / planned plugins (skeleton + healthcheck + freshness)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult, query_financials, query_quote
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stub_result(name: str, message: str, source: str) -> ToolResult:
    return ToolResult(
        data={"status": "stub", "tool": name, "message": message},
        summary=message,
        source=source,
        data_asof=_now(),
    )


class QlibBridgePlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="qlib_bridge",
        version="0.1.0",
        category="data",
        description="行情/数据集桥接（对接已有 Qlib）",
        env_keys=["QLIB_DATA_DIR"],
        status="stub",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="list_instruments",
                description="列出 Qlib 股票池标的（stub）。",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
            Tool(
                name="query_kline",
                description="查询 K 线（stub，当前回落本地演示行情）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "freq": {"type": "string", "default": "day"},
                    },
                    "required": ["symbol"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        def list_instruments(**_kw: Any) -> ToolResult:
            return _stub_result(
                "list_instruments",
                "qlib_bridge stub：请配置 QLIB_DATA_DIR 后接入真实股票池",
                "plugin.qlib_bridge.list_instruments",
            )

        def query_kline(symbol: str = "600519", **_kw: Any) -> ToolResult:
            # Fallback to local demo quote bars while stub
            q = query_quote(symbol)
            return ToolResult(
                data={"symbol": symbol, "bars_preview": (q.data.get("bars") or [])[-5:], "stub": True},
                summary=f"{symbol} K 线 stub（演示末 5 根）：{q.summary}",
                source="plugin.qlib_bridge.query_kline",
                data_asof=q.data_asof,
            )

        return {"list_instruments": list_instruments, "query_kline": query_kline}

    def healthcheck(self) -> bool:
        return True  # skeleton always answers

    def freshness(self) -> FreshnessReport:
        now = _now()
        # Stub serves local demo quote bars — treat as fresh for monitoring demos
        return FreshnessReport(
            source="plugin.qlib_bridge",
            category="quote",
            last_success_at=now,
            last_data_asof=now,
            status="fresh",
            detail="stub：本地演示行情；配置 QLIB_DATA_DIR 后接真实 Qlib",
        )


class TushareBridgePlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="tushare_bridge",
        version="0.0.1",
        category="data",
        description="A股财报/基本面（Tushare）",
        env_keys=["TUSHARE_TOKEN"],
        status="planned",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_indicators",
                description="查询财务指标（planned）。",
                parameters={
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        def query_indicators(symbol: str = "600519", **_kw: Any) -> ToolResult:
            # Temporary local fallback so agents don't hard-fail
            return query_financials(symbol)

        return {"query_indicators": query_indicators}

    def healthcheck(self) -> bool:
        return not bool(self.missing_env())

    def freshness(self) -> FreshnessReport:
        miss = self.missing_env()
        return FreshnessReport(
            source="plugin.tushare_bridge",
            category="fundamental",
            status="down" if miss else "stale",
            detail="缺少 TUSHARE_TOKEN" if miss else "planned：未接生产接口",
        )


class AkshareBridgePlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="akshare_bridge",
        version="0.0.1",
        category="data",
        description="免费行情/宏观补充",
        env_keys=[],
        status="planned",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_macro",
                description="查询宏观指标（planned）。",
                parameters={"type": "object", "properties": {"name": {"type": "string"}}, "required": []},
            ),
            Tool(
                name="query_index",
                description="查询指数行情（planned）。",
                parameters={
                    "type": "object",
                    "properties": {"code": {"type": "string"}},
                    "required": ["code"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        def query_macro(name: str = "CPI", **_kw: Any) -> ToolResult:
            return _stub_result("query_macro", f"akshare planned：宏观 {name} 未接入", "plugin.akshare_bridge")

        def query_index(code: str = "000001", **_kw: Any) -> ToolResult:
            return _stub_result("query_index", f"akshare planned：指数 {code} 未接入", "plugin.akshare_bridge")

        return {"query_macro": query_macro, "query_index": query_index}

    def healthcheck(self) -> bool:
        return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.akshare_bridge",
            category="quote",
            status="down",
            detail="planned",
        )


class AnnouncementCrawlerPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="announcement_crawler",
        version="0.0.1",
        category="data",
        description="交易所公告爬虫（接知识库自动入库）",
        env_keys=[],
        status="planned",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_announcements",
                description="查询标的公告（planned，可走演示入库连接器）。",
                parameters={
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        def query_announcements(symbol: str = "600519", **_kw: Any) -> ToolResult:
            return _stub_result(
                "query_announcements",
                f"announcement_crawler planned：{symbol} 请用知识库公告入库演示",
                "plugin.announcement_crawler",
            )

        return {"query_announcements": query_announcements}

    def healthcheck(self) -> bool:
        return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.announcement_crawler",
            category="announcement",
            status="down",
            detail="planned",
        )


class RssNewsPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="rss_news",
        version="0.0.1",
        category="news",
        description="财经新闻 RSS 聚合",
        env_keys=[],
        status="planned",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="fetch_rss",
                description="抓取 RSS（planned）。",
                parameters={
                    "type": "object",
                    "properties": {"url": {"type": "string"}},
                    "required": ["url"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        def fetch_rss(url: str = "", **_kw: Any) -> ToolResult:
            return _stub_result("fetch_rss", f"rss_news planned：{url or '(empty)'}", "plugin.rss_news")

        return {"fetch_rss": fetch_rss}

    def healthcheck(self) -> bool:
        return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.rss_news",
            category="news",
            status="down",
            detail="planned；入库演示见 knowledge connectors",
        )


class MarketSentimentPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="market_sentiment",
        version="0.0.1",
        category="news",
        description="舆情热度/龙虎榜",
        env_keys=[],
        status="planned",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_sentiment",
                description="查询舆情热度（planned）。",
                parameters={
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        def query_sentiment(symbol: str = "600519", **_kw: Any) -> ToolResult:
            return _stub_result(
                "query_sentiment",
                f"market_sentiment planned：{symbol}",
                "plugin.market_sentiment",
            )

        return {"query_sentiment": query_sentiment}

    def healthcheck(self) -> bool:
        return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.market_sentiment",
            category="news",
            status="down",
            detail="planned",
        )


class ValuationPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="valuation",
        version="0.0.1",
        category="compute",
        description="PE/PB/DCF 估值模型",
        env_keys=[],
        status="planned",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="calc_pe_pb",
                description="PE/PB 估值（planned）。",
                parameters={
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        def calc_pe_pb(symbol: str = "600519", **_kw: Any) -> ToolResult:
            fin = query_financials(symbol)
            return ToolResult(
                data={**fin.data, "planned": True},
                summary=f"valuation planned 回落演示财务：{fin.summary}",
                source="plugin.valuation.calc_pe_pb",
                data_asof=fin.data_asof,
            )

        return {"calc_pe_pb": calc_pe_pb}

    def healthcheck(self) -> bool:
        return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.valuation",
            category="fundamental",
            status="down",
            detail="planned",
        )


class BacktestEnginePlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="backtest_engine",
        version="0.1.0",
        category="compute",
        description="策略回测（基于 Qlib；本期结果模型与导入）",
        env_keys=["QLIB_DATA_DIR"],
        status="stub",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="run_backtest_stub",
                description="回测引擎 stub（返回占位指标）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "symbol": {"type": "string"},
                    },
                    "required": [],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        def run_backtest_stub(name: str = "demo", symbol: str = "600519", **_kw: Any) -> ToolResult:
            now = _now()
            data = {
                "name": name,
                "symbol": symbol,
                "annual_return": 0.0,
                "sharpe": 0.0,
                "max_drawdown": 0.0,
                "stub": True,
            }
            return ToolResult(
                data=data,
                summary=f"回测 stub「{name}」/{symbol}：引擎未接入，指标占位 0",
                source="plugin.backtest_engine.run_backtest_stub",
                data_asof=now,
            )

        return {"run_backtest_stub": run_backtest_stub}

    def healthcheck(self) -> bool:
        return True

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.backtest_engine",
            category="compute",
            last_success_at=_now(),
            status="stale",
            detail="stub：可导入外部结果；引擎待 qlib",
        )


class PaperTradingPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="paper_trading",
        version="0.0.1",
        category="execution",
        description="模拟盘（本地账本，PG 存储）",
        env_keys=[],
        status="planned",
        enabled_by_default=False,
    )

    def tools(self) -> list[Tool]:
        return []

    def handlers(self) -> dict[str, ToolHandler]:
        return {}

    def healthcheck(self) -> bool:
        return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.paper_trading",
            category="execution",
            status="n/a",
            detail="planned，默认禁用",
        )


class BrokerGatewayPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="broker_gateway",
        version="0.0.1",
        category="execution",
        description="真实券商接口（预留，默认禁用）",
        env_keys=["BROKER_API_KEY", "BROKER_API_SECRET"],
        status="planned",
        enabled_by_default=False,
    )

    def tools(self) -> list[Tool]:
        return []

    def handlers(self) -> dict[str, ToolHandler]:
        return {}

    def healthcheck(self) -> bool:
        return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.broker_gateway",
            category="execution",
            status="n/a",
            detail="planned，默认禁用",
        )
