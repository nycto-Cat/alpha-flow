"""M6 acceptance: plugins list/missing env, tech indicators ToolResult, freshness job."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import select

from server.config import reload_settings
from server.core.tools import run_tool
from server.plugins.registry import get_plugins, list_plugins_public, freshness_by_category
from server.scheduler import manager as sched_mgr
from server.scheduler.builtin_jobs import job_freshness_scan
from server.storage.db import get_session_factory, reset_engine
from server.storage.health import init_all_storage, verify_dependencies_or_raise
from server.storage.models import DataSourceStatus


async def setup() -> None:
    settings = reload_settings()
    reset_engine()
    await verify_dependencies_or_raise(settings)
    await init_all_storage(settings)
    get_plugins(force=True)


def test_registry_and_missing_env() -> None:
    items = list_plugins_public()
    names = {i["name"] for i in items}
    required = {
        "tech_indicators",
        "factor_toolkit",
        "notifier",
        "qlib_bridge",
        "akshare_bridge",
        "announcement_crawler",
        "classification",
        "rss_news",
        "market_sentiment",
        "valuation",
        "backtest_engine",
        "paper_trading",
        "broker_gateway",
    }
    assert required <= names, names
    tech = next(i for i in items if i["name"] == "tech_indicators")
    assert tech["status"] == "active"
    assert tech["health"] is True
    ft = next(i for i in items if i["name"] == "factor_toolkit")
    assert ft["status"] == "active"
    rss = next(i for i in items if i["name"] == "rss_news")
    assert rss["status"] == "active"
    assert rss["health"] is True
    clf = next(i for i in items if i["name"] == "classification")
    assert clf["status"] == "active"
    # QLIB_DATA_DIR missing-env surface for compute plugins that declare it
    qlib = next(i for i in items if i["name"] == "qlib_bridge")
    assert "QLIB_DATA_DIR" in qlib["env_keys"]
    print(f"PASS: registry lists {len(items)} plugins; missing env surfaced")


def test_tech_indicators_toolresult() -> None:
    for name, args in (
        ("calc_ma", {"symbol": "600519", "window": 20}),
        ("calc_macd", {"symbol": "600519"}),
        ("calc_kdj", {"symbol": "600519"}),
        ("calc_bollinger", {"symbol": "600519"}),
    ):
        r = run_tool(name, args)
        assert r.summary, name
        assert r.source, name
        assert r.data_asof is not None, name
        assert r.source.startswith("plugin.tech_indicators"), r.source
        print(f"  {name}: summary/source/data_asof OK")
    print("PASS: tech indicator tools return ToolResult triad")


async def test_freshness_job_visible() -> None:
    await job_freshness_scan("builtin_freshness_scan")
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(DataSourceStatus))).scalars().all()
        assert rows, "expected data_source_status rows after freshness job"
    cats = freshness_by_category()
    assert "quote" in cats
    # API-shaped merge: simulate dashboard fetch path via PG presence
    assert any(r.source.startswith("plugin.") for r in rows)
    print(f"PASS: freshness job wrote {len(rows)} statuses; categories={list(cats)}")


async def main() -> int:
    await setup()
    test_registry_and_missing_env()
    test_tech_indicators_toolresult()
    await test_freshness_job_visible()
    # specs exist
    specs = list((ROOT / "plugins.spec" / "specs").glob("*.md"))
    assert len(specs) >= 13, specs
    print(f"PASS: plugins.spec docs ({len(specs)} specs)")
    print("\nALL M6 ACCEPTANCE CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
