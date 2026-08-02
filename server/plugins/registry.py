"""Plugin registry — load all plugins and sync tools into core.tools."""

from __future__ import annotations

import logging
import os
from typing import Any

from server.config import get_settings
from server.plugins.base import AlphaFlowPlugin, FreshnessReport
from server.plugins.akshare_bridge import AkshareBridgePlugin
from server.plugins.backtest_engine import BacktestEnginePlugin
from server.plugins.factor_toolkit import FactorToolkitPlugin
from server.plugins.notifier import NotifierPlugin
from server.plugins.qlib_bridge import QlibBridgePlugin
from server.plugins.rss_news import RssNewsPlugin
from server.plugins.stubs import (
    BrokerGatewayPlugin,
    MarketSentimentPlugin,
    PaperTradingPlugin,
    ValuationPlugin,
)
from server.plugins.announcement_crawler import AnnouncementCrawlerPlugin
from server.plugins.classification import ClassificationPlugin
from server.plugins.capital_flow_plugin import CapitalFlowPlugin
from server.plugins.supply_chain_plugin import SupplyChainPlugin
from server.plugins.tech_indicators import TechIndicatorsPlugin

logger = logging.getLogger(__name__)

_PLUGINS: list[AlphaFlowPlugin] | None = None


def _build_plugins() -> list[AlphaFlowPlugin]:
    return [
        AkshareBridgePlugin(),
        AnnouncementCrawlerPlugin(),
        ClassificationPlugin(),
        CapitalFlowPlugin(),
        SupplyChainPlugin(),
        RssNewsPlugin(),
        MarketSentimentPlugin(),
        TechIndicatorsPlugin(),
        QlibBridgePlugin(),  # research dataset (compute) — not realtime quote
        FactorToolkitPlugin(),
        ValuationPlugin(),
        BacktestEnginePlugin(),
        PaperTradingPlugin(),
        BrokerGatewayPlugin(),
        NotifierPlugin(),
    ]


def get_plugins(*, force: bool = False) -> list[AlphaFlowPlugin]:
    global _PLUGINS
    if _PLUGINS is None or force:
        from server.core.tools import sync_demo_tools

        sync_demo_tools()
        _PLUGINS = _build_plugins()
        sync_tools_from_plugins(_PLUGINS)
    return _PLUGINS


def get_plugin(name: str) -> AlphaFlowPlugin | None:
    for p in get_plugins():
        if p.spec.name == name:
            return p
    return None


def sync_tools_from_plugins(plugins: list[AlphaFlowPlugin] | None = None) -> None:
    """Register plugin handlers + OpenAI schemas into server.core.tools."""
    from server.core import tools as tools_mod

    tools_mod.sync_demo_tools()
    plugins = plugins or get_plugins()
    for p in plugins:
        if not p.spec.enabled_by_default and p.spec.status == "planned":
            # Still register handlers so stubs are callable, but that's OK
            pass
        for name, handler in p.handlers().items():
            tools_mod.TOOL_HANDLERS[name] = handler
        # Merge schemas (replace same name)
        existing = {
            s["function"]["name"]: i
            for i, s in enumerate(tools_mod.OPENAI_TOOL_SCHEMAS)
            if s.get("function", {}).get("name")
        }
        for schema in p.openai_tool_schemas():
            fname = schema["function"]["name"]
            if fname in existing:
                tools_mod.OPENAI_TOOL_SCHEMAS[existing[fname]] = schema
            else:
                tools_mod.OPENAI_TOOL_SCHEMAS.append(schema)
                existing[fname] = len(tools_mod.OPENAI_TOOL_SCHEMAS) - 1
        from server.core.tool_scopes import register_tool_scope

        for tool in p.tools():
            register_tool_scope(tool.name, tool.scope)
    logger.info("plugin tools synced (%d plugins)", len(plugins))


def _env_map() -> dict[str, str]:
    settings = get_settings()
    # Expose settings-backed keys for missing_env checks
    mapping = dict(os.environ)
    mapping.setdefault("QLIB_DATA_DIR", settings.qlib_data_dir or "")
    mapping.setdefault("BROKER_API_KEY", os.environ.get("BROKER_API_KEY", ""))
    mapping.setdefault("BROKER_API_SECRET", os.environ.get("BROKER_API_SECRET", ""))
    return mapping


def plugin_public_dict(p: AlphaFlowPlugin) -> dict[str, Any]:
    env = _env_map()
    missing = p.missing_env(env)
    healthy: bool | None
    try:
        healthy = p.healthcheck()
    except Exception:  # noqa: BLE001
        healthy = False
    # freshness after healthcheck so active plugins can refresh scrape timestamps
    fr = p.freshness()
    return {
        "name": p.spec.name,
        "version": p.spec.version,
        "category": p.spec.category,
        "description": p.spec.description,
        "status": p.spec.status,
        "env_keys": p.spec.env_keys,
        "missing_env": missing,
        "enabled_by_default": p.spec.enabled_by_default,
        "tools": [t.model_dump() for t in p.tools()],
        "health": healthy,
        "freshness": fr.model_dump(mode="json"),
    }


def list_plugins_public() -> list[dict[str, Any]]:
    return [plugin_public_dict(p) for p in get_plugins()]


def collect_freshness() -> list[FreshnessReport]:
    return [p.freshness() for p in get_plugins()]


def freshness_by_category() -> dict[str, dict[str, Any]]:
    """Aggregate for Dashboard bar: quote/news/announcement/fundamental/compute(qlib)."""
    settings = get_settings()
    labels = {
        "quote": "行情",
        "news": "资讯",
        "announcement": "公告",
        "fundamental": "基本面",
        "compute": "研究数据",
    }
    thresholds = {
        "quote": settings.freshness_quote_min,
        "news": settings.freshness_news_min,
        "announcement": settings.freshness_news_min,
        "fundamental": settings.freshness_quote_min,
        "compute": 0,  # trading-day dataset — gap-based, not minute-age
    }
    buckets: dict[str, list[FreshnessReport]] = {
        "quote": [],
        "news": [],
        "announcement": [],
        "fundamental": [],
        "compute": [],
    }
    for fr in collect_freshness():
        if fr.category == "compute":
            # Top bar only surfaces qlib research dataset (not other compute plugins)
            if fr.source == "plugin.qlib_bridge":
                buckets["compute"].append(fr)
        elif fr.category in buckets:
            buckets[fr.category].append(fr)

    out: dict[str, dict[str, Any]] = {}
    for cat, reports in buckets.items():
        thr = thresholds[cat]
        trading_day = cat == "compute"
        if not reports:
            out[cat] = {
                "category": cat,
                "status": "down",
                "age_minutes": None,
                "last_data_asof": None,
                "label": labels[cat],
                "threshold_min": thr,
            }
            continue
        # Prefer worst status among reports
        statuses = [r.status for r in reports]
        if "down" in statuses:
            status = "down"
        elif "stale" in statuses:
            status = "stale"
        elif all(s == "n/a" for s in statuses):
            status = "down"
        else:
            status = "fresh"
        ages = [r.age_minutes() for r in reports if r.age_minutes() is not None]
        age = max(ages) if ages else None
        if (
            not trading_day
            and age is not None
            and age > thr
            and status == "fresh"
        ):
            status = "stale"
        asofs = [r.last_data_asof for r in reports if r.last_data_asof]
        last_asof = max(asofs) if asofs else None
        detail = next((r.detail for r in reports if r.detail), None)
        out[cat] = {
            "category": cat,
            "status": status,
            "age_minutes": None if trading_day else (round(age, 1) if age is not None else None),
            "last_data_asof": last_asof.isoformat() if last_asof else None,
            "label": labels[cat],
            "threshold_min": thr,
            "sources": [r.source for r in reports],
            "detail": detail,
        }
    return out
