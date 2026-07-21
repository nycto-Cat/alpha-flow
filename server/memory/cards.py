"""Analysis cards → PostgreSQL + Milvus + Neo4j."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.config import get_settings
from server.core.embedding import EmbeddingProvider
from server.memory import graph as kg
from server.storage.db import get_session_factory
from server.storage.milvus import upsert_vectors
from server.storage.models import AnalysisCard, RoleGrowth


def _expires_at() -> datetime:
    days = get_settings().card_expire_days or 5
    return datetime.now(timezone.utc) + timedelta(days=days)


def normalize_evidence(evidence: list[Any], tool_fallback: list[dict[str, Any]] | None = None) -> list[str]:
    """Ensure every evidence line carries [source, data_asof]."""
    out: list[str] = []
    for e in evidence or []:
        if isinstance(e, str):
            if "[" in e and "]" in e:
                out.append(e)
            else:
                out.append(f"[unknown, {datetime.now(timezone.utc).date().isoformat()}] {e}")
        elif isinstance(e, dict):
            src = e.get("source") or "unknown"
            asof = e.get("data_asof") or datetime.now(timezone.utc).isoformat()
            text = e.get("text") or e.get("summary") or str(e)
            out.append(f"[{src}, {asof}] {text}")
    if not out and tool_fallback:
        for t in tool_fallback:
            out.append(
                f"[{t.get('source')}, {t.get('data_asof')}] {t.get('summary') or ''}"
            )
    return out


async def save_card(card: dict[str, Any], *, session_id: str | None = None) -> dict[str, Any]:
    settings = get_settings()
    if not settings.memory_cards:
        return card

    cid = str(card.get("id") or uuid4().hex)
    evidence = normalize_evidence(list(card.get("evidence") or []))
    symbol = card.get("symbol")
    title = str(card.get("title") or f"{symbol or '研究'} 分析卡片")
    view = str(card.get("view") or "关注")
    confidence = float(card.get("confidence") or 0.6)
    created_by = str(card.get("created_by") or "strategy_manager")
    created_at = datetime.now(timezone.utc)
    if card.get("created_at"):
        try:
            created_at = datetime.fromisoformat(str(card["created_at"]).replace("Z", "+00:00"))
        except ValueError:
            pass
    expires = _expires_at()
    milvus_id = f"card:{cid}"

    factory = get_session_factory()
    async with factory() as db:
        row = AnalysisCard(
            id=cid,
            symbol=symbol,
            title=title,
            view=view,
            evidence=evidence,
            confidence=confidence,
            created_by=created_by,
            created_at=created_at,
            expires_at=expires,
            review_result=None,
            milvus_id=milvus_id,
            session_id=session_id,
            meta=dict(card.get("meta") or {}),
        )
        db.add(row)
        # growth counter
        growth = await db.get(RoleGrowth, created_by)
        if growth is None:
            growth = RoleGrowth(role_id=created_by, cards_total=1, cards_hit=0, hit_rate=0.0)
            db.add(growth)
        else:
            growth.cards_total = int(growth.cards_total or 0) + 1
            growth.hit_rate = (
                float(growth.cards_hit or 0) / growth.cards_total if growth.cards_total else 0.0
            )
        await db.commit()

    # vector
    blob = f"{title}\n{view}\n" + "\n".join(evidence)
    emb = await EmbeddingProvider(settings).embed_one(blob)
    upsert_vectors(
        [
            {
                "id": milvus_id,
                "embedding": emb,
                "text": blob[:8000],
                "source": f"analysis_card:{created_by}",
                "data_asof": created_at.isoformat(),
                "symbols": symbol or "",
                "meta_json": json.dumps(
                    {"kind": "card", "card_id": cid, "view": view}, ensure_ascii=False
                ),
            }
        ],
        settings=settings,
    )

    # graph
    if symbol:
        kg.merge_node("Company", f"公司_{symbol}", {"symbol": symbol})
        kg.merge_node("Event", title[:80], {"card_id": cid})
        kg.merge_rel("Company", f"公司_{symbol}", "MENTIONED_IN", "Event", title[:80])

    # also ingest as knowledge item
    from server.knowledge.ingest import ingest_document

    await ingest_document(
        title=title,
        body=blob,
        source=f"analysis_card:{cid}",
        source_type="card",
        data_asof=created_at,
        symbols=[symbol] if symbol else [],
        meta={"card_id": cid, "view": view},
    )

    return {
        "id": cid,
        "symbol": symbol,
        "title": title,
        "view": view,
        "evidence": evidence,
        "confidence": confidence,
        "created_by": created_by,
        "created_at": created_at.isoformat(),
        "expires_at": expires.isoformat(),
        "review_result": None,
        "milvus_id": milvus_id,
        "session_id": session_id,
    }


async def list_cards(
    *,
    symbol: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(AnalysisCard).order_by(AnalysisCard.created_at.desc()).limit(limit)
        if symbol:
            stmt = stmt.where(AnalysisCard.symbol == symbol.strip().upper())
        rows = (await db.execute(stmt)).scalars().all()
        return [_card_dict(r) for r in rows]


async def get_card(card_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(AnalysisCard, card_id)
        return _card_dict(row) if row else None


async def search_cards_by_symbol(symbol: str, *, limit: int = 10) -> list[dict[str, Any]]:
    return await list_cards(symbol=symbol, limit=limit)


def _card_dict(r: AnalysisCard) -> dict[str, Any]:
    hit = None
    if r.review_result and isinstance(r.review_result, dict):
        hit = r.review_result.get("hit")
    return {
        "id": r.id,
        "symbol": r.symbol,
        "title": r.title,
        "view": r.view,
        "evidence": r.evidence,
        "confidence": r.confidence,
        "created_by": r.created_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "expires_at": r.expires_at.isoformat() if r.expires_at else None,
        "review_result": r.review_result,
        "hit": hit,
        "session_id": r.session_id,
    }


async def list_growth() -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(RoleGrowth).order_by(RoleGrowth.role_id))).scalars().all()
        return [
            {
                "role_id": r.role_id,
                "cards_total": r.cards_total,
                "cards_hit": r.cards_hit,
                "hit_rate": r.hit_rate,
                "report": r.report
                or f"{r.role_id} 共产出 {r.cards_total} 张分析卡片，命中率 {r.hit_rate:.0%}。",
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ]
