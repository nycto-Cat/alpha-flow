"""Memory / knowledge REST API (M4)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from server.knowledge.connectors import announcement as ann_conn
from server.knowledge.connectors import rss as rss_conn
from server.knowledge.connectors import upload as upload_conn
from server.knowledge.ingest import (
    delete_demo_rss_items,
    get_knowledge_item,
    ingest_stats,
    list_knowledge,
    retry_due_jobs,
)
from server.memory import cards, episodic, graph as kg, retriever, working

router = APIRouter(prefix="/api", tags=["memory"])


class WatchlistBody(BaseModel):
    symbol: str
    name: str | None = None
    notes: str | None = None


class PositionBody(BaseModel):
    symbol: str
    quantity: float = 0
    cost: float = 0
    notes: str | None = None


class RetrieveBody(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = 8


class RssBody(BaseModel):
    url: str = Field(min_length=1)
    limit: int = 5


class AnnounceBody(BaseModel):
    symbols: list[str] = Field(default_factory=list)


@router.get("/memory/working")
async def api_working() -> dict[str, Any]:
    return await working.snapshot()


class WatchlistBatchBody(BaseModel):
    symbols: list[str] = Field(default_factory=list, min_length=1)


@router.post("/memory/watchlist")
async def api_watchlist_upsert(body: WatchlistBody) -> dict[str, Any]:
    return await working.upsert_watchlist(body.symbol, name=body.name, notes=body.notes)


@router.post("/memory/watchlist/batch")
async def api_watchlist_batch(body: WatchlistBatchBody) -> dict[str, Any]:
    added = 0
    items = []
    for raw in body.symbols[:200]:
        sym = str(raw or "").strip()
        if not sym:
            continue
        row = await working.upsert_watchlist(sym)
        items.append(row)
        added += 1
    return {"ok": True, "added": added, "items": items}


@router.delete("/memory/watchlist/{symbol}")
async def api_watchlist_delete(symbol: str) -> dict[str, Any]:
    ok = await working.delete_watchlist(symbol)
    if not ok:
        raise HTTPException(404, "not found")
    return {"ok": True}


@router.post("/memory/positions")
async def api_position_upsert(body: PositionBody) -> dict[str, Any]:
    return await working.upsert_position(
        body.symbol, quantity=body.quantity, cost=body.cost, notes=body.notes
    )


@router.delete("/memory/positions/{symbol}")
async def api_position_delete(symbol: str) -> dict[str, Any]:
    ok = await working.delete_position(symbol)
    if not ok:
        raise HTTPException(404, "not found")
    return {"ok": True}


@router.get("/memory/cards")
async def api_cards(
    symbol: str | None = None,
    id: str | None = Query(None, description="卡片 ID 前缀匹配，如 0c8b7a7d"),
    q: str | None = Query(None, description="标题 / 股票代码 / 观点关键词"),
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    page: int | None = None,
    page_size: int | None = None,
) -> dict[str, Any]:
    lim = int(page_size if page_size is not None else limit)
    off = int(offset)
    if page is not None and page >= 1:
        off = (page - 1) * lim
    return await cards.list_cards(symbol=symbol, id_prefix=id, q=q, limit=lim, offset=off)


@router.post("/memory/cards/scan-demo")
async def api_scan_demo_cards() -> dict[str, Any]:
    """Mark cards with alphaflow.demo.* evidence as demo_polluted."""
    return await cards.scan_demo_pollution()


@router.delete("/memory/cards/demo-polluted")
async def api_clear_demo_cards() -> dict[str, Any]:
    """One-click clear: delete demo-polluted cards (incl. review_result) and recompute growth."""
    return await cards.clear_demo_polluted_cards()


@router.post("/memory/cards/review")
async def api_review_cards(
    review_again: bool = Query(False, description="Re-run review for due/already-reviewed non-demo cards"),
    limit: int = Query(500, ge=1, le=2000),
) -> dict[str, Any]:
    return await cards.review_due_cards(review_again=review_again, limit=limit)


@router.get("/memory/cards/{card_id}")
async def api_card(card_id: str) -> dict[str, Any]:
    item = await cards.get_card(card_id)
    if not item:
        raise HTTPException(404, "card not found")
    return item


@router.get("/memory/episodic")
async def api_episodic(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    items = await episodic.list_episodic(limit=limit)
    return {"items": items, "count": len(items)}


@router.delete("/memory/episodic/{eid}")
async def api_episodic_delete(eid: str) -> dict[str, Any]:
    ok = await episodic.delete_episodic(eid)
    if not ok:
        raise HTTPException(404, "not found")
    return {"ok": True}


@router.get("/memory/growth")
async def api_growth() -> dict[str, Any]:
    items = await cards.list_growth()
    return {"items": items}


@router.get("/memory/knowledge")
async def api_knowledge(
    source_type: str | None = Query(
        None,
        description="rss|announcement|report|session|card|tool；省略=全部",
    ),
    q: str | None = None,
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    page: int | None = None,
    page_size: int | None = None,
) -> dict[str, Any]:
    st = (source_type or "").strip().lower() or None
    if st in ("all", "*"):
        st = None
    lim = int(page_size if page_size is not None else limit)
    off = int(offset)
    if page is not None and page >= 1:
        off = (page - 1) * lim
    items = await list_knowledge(source_type=st, q=q, limit=lim + off)
    # list_knowledge has no offset yet — slice after fetch (bounded by lim+off)
    total_hint = len(items)
    sliced = items[off : off + lim]
    return {
        "items": sliced,
        "count": len(sliced),
        "total": total_hint if off == 0 and len(items) < lim else max(total_hint, off + len(sliced)),
        "limit": lim,
        "offset": off,
        "source_type": st,
    }


@router.get("/memory/knowledge/stats")
async def api_knowledge_stats() -> dict[str, Any]:
    return await ingest_stats()


@router.delete("/memory/knowledge/demo")
async def api_clear_demo_knowledge() -> dict[str, Any]:
    """Delete all knowledge items with source LIKE 'rss:demo:%' (+ Milvus + Neo4j)."""
    return await delete_demo_rss_items()


@router.get("/memory/knowledge/{item_id}")
async def api_knowledge_item(item_id: str) -> dict[str, Any]:
    if item_id in ("stats", "retry", "rss", "announcements", "upload", "demo"):
        raise HTTPException(404, "not found")
    item = await get_knowledge_item(item_id)
    if item is None:
        raise HTTPException(404, "knowledge item not found")
    return item


@router.post("/memory/knowledge/retry")
async def api_knowledge_retry() -> dict[str, Any]:
    n = await retry_due_jobs()
    return {"retried": n}


@router.post("/memory/knowledge/rss")
async def api_ingest_rss(body: RssBody) -> dict[str, Any]:
    results = await rss_conn.ingest_rss(body.url, limit=body.limit)
    return {"items": results, "count": len(results)}


@router.post("/memory/knowledge/announcements")
async def api_ingest_announcements(body: AnnounceBody) -> dict[str, Any]:
    results = await ann_conn.ingest_announcements(body.symbols or None)
    return {"items": results, "count": len(results)}


@router.post("/memory/knowledge/upload")
async def api_upload_report(
    file: UploadFile = File(...),
    symbols: str = Form(""),
) -> dict[str, Any]:
    data = await file.read()
    syms = [s.strip() for s in symbols.split(",") if s.strip()]
    result = await upload_conn.ingest_upload(file.filename or "upload.txt", data, symbols=syms)
    return result


@router.post("/memory/retrieve")
async def api_retrieve(body: RetrieveBody) -> dict[str, Any]:
    hits = await retriever.retrieve(body.query, top_k=body.top_k)
    return {"items": hits, "count": len(hits)}


@router.get("/memory/graph")
async def api_graph(
    q: str | None = None,
    rel: str | None = Query(default=None, description="comma-separated rel types"),
    limit: int = 60,
) -> dict[str, Any]:
    rels = [r.strip() for r in (rel or "").split(",") if r.strip()] or None
    if q:
        return kg.neighborhood(q, rel_filter=rels, limit=limit)
    return kg.overview(limit=limit, rel_filter=rels)


@router.get("/memory/graph/search")
async def api_graph_search(q: str = Query(min_length=1)) -> dict[str, Any]:
    return {"items": kg.search_entities(q)}


@router.get("/memory/graph/expand/{node_id}")
async def api_graph_expand(node_id: str) -> dict[str, Any]:
    return kg.expand_node(node_id)


@router.get("/memory/graph/path")
async def api_graph_path(a: str = Query(...), b: str = Query(...)) -> dict[str, Any]:
    return kg.shortest_path(a, b)


@router.get("/memory/graph/stats")
async def api_graph_stats() -> dict[str, Any]:
    return kg.stats()
