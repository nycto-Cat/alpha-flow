"""Hybrid retriever: Milvus + PG tsvector + Neo4j expansion + time decay."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text

from server.config import get_settings
from server.core.embedding import EmbeddingProvider
from server.memory import graph as kg
from server.storage.db import get_session_factory
from server.storage.milvus import search_vectors
from server.storage.models import AnalysisCard, KnowledgeItem


def _parse_asof(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def time_decay(asof: datetime | None, *, half_life_hours: float = 72.0) -> float:
    if asof is None:
        return 0.5
    if asof.tzinfo is None:
        asof = asof.replace(tzinfo=timezone.utc)
    age_h = max(0.0, (datetime.now(timezone.utc) - asof).total_seconds() / 3600.0)
    return 0.5 ** (age_h / half_life_hours)


async def retrieve(
    query: str,
    *,
    top_k: int = 8,
) -> list[dict[str, Any]]:
    settings = get_settings()
    query = (query or "").strip()
    if not query:
        return []

    emb = await EmbeddingProvider(settings).embed_one(query)
    vector_hits = search_vectors(emb, top_k=top_k * 2, settings=settings)

    # PG FTS
    fts_hits: list[dict[str, Any]] = []
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT id, title, body, source, source_type, data_asof, symbols,
                           ts_rank(search_tsv, plainto_tsquery('simple', :q)) AS rank
                    FROM knowledge_items
                    WHERE search_tsv @@ plainto_tsquery('simple', :q)
                       OR title ILIKE :like OR body ILIKE :like
                    ORDER BY rank DESC NULLS LAST, ingested_at DESC
                    LIMIT :lim
                    """
                ),
                {"q": query, "like": f"%{query}%", "lim": top_k * 2},
            )
        ).mappings().all()
        for r in rows:
            fts_hits.append(
                {
                    "id": f"fts:{r['id']}",
                    "text": f"{r['title']}\n{(r['body'] or '')[:500]}",
                    "source": r["source"],
                    "data_asof": r["data_asof"].isoformat() if r["data_asof"] else "",
                    "symbols": ",".join(r["symbols"] or []),
                    "score": float(r["rank"] or 0.1),
                    "channel": "fts",
                }
            )

        # also match analysis cards by symbol
        symbols = re.findall(r"\b(\d{6})\b", query)
        for sym in symbols:
            cards = (
                await db.execute(
                    select(AnalysisCard)
                    .where(AnalysisCard.symbol == sym)
                    .order_by(AnalysisCard.created_at.desc())
                    .limit(5)
                )
            ).scalars().all()
            for c in cards:
                fts_hits.append(
                    {
                        "id": f"card:{c.id}",
                        "text": f"{c.title}\n{c.view}\n" + "\n".join(c.evidence or []),
                        "source": f"analysis_card:{c.created_by}",
                        "data_asof": c.created_at.isoformat() if c.created_at else "",
                        "symbols": c.symbol or "",
                        "score": 1.0,
                        "channel": "card",
                        "card_id": c.id,
                        "evidence": c.evidence,
                    }
                )

    # Graph expansion
    graph_hits: list[dict[str, Any]] = []
    ents = kg.search_entities(query, limit=5)
    for ent in ents:
        nb = kg.neighborhood(ent["name"], limit=20)
        for edge in nb.get("edges") or []:
            graph_hits.append(
                {
                    "id": f"graph:{edge['id']}",
                    "text": (
                        f"图谱：{ent['name']} -[{edge['type']}]-> "
                        f"关联实体（1度）"
                    ),
                    "source": "neo4j",
                    "data_asof": datetime.now(timezone.utc).isoformat(),
                    "symbols": "",
                    "score": 0.6,
                    "channel": "graph",
                    "rel_type": edge["type"],
                }
            )

    fused: dict[str, dict[str, Any]] = {}

    def _add(item: dict[str, Any], base: float) -> None:
        asof = _parse_asof(str(item.get("data_asof") or ""))
        decay = time_decay(asof)
        score = base * decay
        key = str(item.get("id"))
        prev = fused.get(key)
        if prev is None or score > float(prev.get("score") or 0):
            fused[key] = {
                **item,
                "score": score,
                "source": item.get("source"),
                "data_asof": item.get("data_asof"),
            }

    for h in vector_hits:
        # milvus cosine distance: lower is better for some metrics; convert
        raw = float(h.get("score") or 0)
        sim = 1.0 / (1.0 + abs(raw)) if raw > 1 else max(raw, 0.01)
        meta = {}
        try:
            meta = json.loads(h.get("meta_json") or "{}")
        except json.JSONDecodeError:
            meta = {}
        _add(
            {
                "id": h.get("id"),
                "text": h.get("text"),
                "source": h.get("source"),
                "data_asof": h.get("data_asof"),
                "symbols": h.get("symbols"),
                "channel": "vector",
                "meta": meta,
            },
            sim,
        )

    for h in fts_hits:
        _add(h, 0.5 + float(h.get("score") or 0))

    for h in graph_hits:
        _add(h, float(h.get("score") or 0.4))

    ranked = sorted(fused.values(), key=lambda x: float(x.get("score") or 0), reverse=True)
    # Force citation fields — analysis cards carry real card_id for anti-fabrication
    out: list[dict[str, Any]] = []
    for item in ranked[:top_k]:
        card_id = str(item.get("card_id") or "").strip().lower()
        source = str(item.get("source") or "")
        asof = item.get("data_asof")
        channel = str(item.get("channel") or "")
        if card_id and (channel == "card" or source.startswith("analysis_card:")):
            citation = f"[{source}, {asof}, 卡片ID:{card_id}]"
        else:
            citation = f"[{source}, {asof}]"
        out.append({**item, "citation": citation, "card_id": card_id or item.get("card_id")})
    return out


_INJECTED_CARD_ID_RE = re.compile(r"卡片ID:([0-9a-fA-F]{32})")


def extract_injected_card_ids(context: str) -> list[str]:
    """Card IDs that were injected into LLM context (authoritative allow-list)."""
    seen: list[str] = []
    for m in _INJECTED_CARD_ID_RE.finditer(context or ""):
        cid = m.group(1).lower()
        if cid not in seen:
            seen.append(cid)
    return seen


async def format_context_for_llm(query: str, *, top_k: int = 6) -> str:
    hits = await retrieve(query, top_k=top_k)
    if not hits:
        return ""
    lines = [
        "【混合检索上下文（必须引用 source + data_asof）】",
        "引用分析卡片时必须使用上下文中给出的卡片ID，禁止编造或改写 ID；"
        "无卡片ID的引用一律用 [来源, 时间] 格式。",
    ]
    for i, h in enumerate(hits, 1):
        lines.append(f"{i}. {h.get('citation')} {str(h.get('text') or '')[:400]}")
    return "\n".join(lines)
