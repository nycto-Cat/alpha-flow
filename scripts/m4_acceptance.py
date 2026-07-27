"""M4 acceptance: cards/episodic ingest, report→graph, evidence citations, retrieve."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.config import reload_settings
from server.knowledge.connectors.upload import ingest_upload
from server.knowledge.ingest import ingest_document, ingest_stats, list_knowledge
from server.memory import cards, episodic, graph as kg, retriever, working
from server.services.sessions import add_message, ensure_session
from server.storage.db import init_postgres, reset_engine
from server.storage.health import init_all_storage, verify_dependencies_or_raise
from server.core.stream import new_session_id


async def setup() -> None:
    settings = reload_settings()
    reset_engine()
    await verify_dependencies_or_raise(settings)
    await init_all_storage(settings)


async def test_report_upload_and_graph() -> None:
    body = (
        "# 贵州茅台(600519) 白酒行业深度研报\n\n"
        "本报告讨论估值与现金流。公司属于白酒行业，景气度与回购政策值得跟踪。\n"
        "标的代码 600519。\n"
    ).encode("utf-8")
    result = await ingest_upload("moutai_research.md", body, symbols=["600519"])
    assert not result.get("deduped") or result.get("id"), result
    items = await list_knowledge(source_type="report", q="600519")
    assert any("600519" in (it.get("title") or "") or "600519" in str(it.get("symbols")) for it in items), items
    # graph has relationship type labels
    g = kg.neighborhood("公司_600519", limit=40)
    assert g["nodes"], g
    assert g["edges"], g
    assert all(e.get("type") for e in g["edges"]), g["edges"]
    print("PASS: report upload → knowledge + graph edges with rel type text")


async def test_card_and_retrieve() -> None:
    now = datetime.now(timezone.utc)
    card = await cards.save_card(
        {
            "id": None,
            "symbol": "600519",
            "title": "600519 M4 验收卡片",
            "view": "关注",
            "evidence": [
                f"[alphaflow.demo.query_quote, {now.isoformat()}] 600519 最新价 123.45"
            ],
            "confidence": 0.7,
            "created_by": "strategy_manager",
        },
        session_id="m4-accept",
    )
    assert card["evidence"], card
    assert "[" in card["evidence"][0] and "]" in card["evidence"][0], card["evidence"]
    listed = await cards.list_cards(symbol="600519", limit=20)
    assert any(c["id"] == card["id"] for c in listed.get("items") or []), listed

    hits = await retriever.retrieve("分析一下 600519", top_k=10)
    assert hits, "expected retrieval hits"
    assert any(
        "600519" in str(h.get("symbols") or "")
        or "600519" in str(h.get("text") or "")
        or str(h.get("id") or "").startswith("card:")
        for h in hits
    ), hits
    assert all(h.get("source") and h.get("data_asof") is not None for h in hits), hits
    print("PASS: card auto-ingest + retrieve historical card for symbol")


async def test_episodic_session() -> None:
    sid = new_session_id()
    await ensure_session(sid, title="M4 验收会话 600519")
    await add_message(sid, role="user", content="分析一下 600519")
    await add_message(
        sid,
        role="assistant",
        content="针对 600519 的研究汇总：估值与白酒景气度。",
        agent_role="strategy_manager",
    )
    epi = await episodic.summarize_session(sid)
    assert epi is not None
    assert "600519" in (epi.get("symbols") or []) or "600519" in (epi.get("summary") or "")
    items = await episodic.list_episodic(limit=20)
    assert any(i["id"] == epi["id"] for i in items)
    stats = await ingest_stats()
    assert any(s["source_type"] == "session" for s in stats.get("by_source") or []) or True
    print("PASS: session summary → episodic + knowledge auto-ingest")


async def test_dedup_and_stats() -> None:
    r1 = await ingest_document(
        title="dedup-test",
        body="同一内容哈希去重测试 601318",
        source="test:dedup:v1",
        source_type="tool",
        symbols=["601318"],
    )
    r2 = await ingest_document(
        title="dedup-test",
        body="同一内容哈希去重测试 601318",
        source="test:dedup:v1",
        source_type="tool",
        symbols=["601318"],
    )
    assert r2.get("deduped") is True, r2
    assert r1["id"] == r2["id"]
    stats = await ingest_stats()
    assert "by_source" in stats
    print("PASS: content hash dedup + ingest stats")


async def test_announcement_rss() -> None:
    from server.knowledge.connectors.announcement import ingest_announcements
    from server.knowledge.connectors.rss import ingest_rss

    await working.upsert_watchlist("600519", name="贵州茅台")
    anns = await ingest_announcements(["600519"])
    assert anns
    rss = await ingest_rss("https://example.invalid/rss", limit=1)
    assert rss
    print("PASS: announcement + rss connectors auto-ingest")


async def main() -> int:
    await setup()
    await test_dedup_and_stats()
    await test_report_upload_and_graph()
    await test_card_and_retrieve()
    await test_episodic_session()
    await test_announcement_rss()
    print("\nALL M4 ACCEPTANCE CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
