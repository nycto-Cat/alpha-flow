"""Auto knowledge ingest pipeline (plan §4.7)."""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import func, select, text

from server.config import get_settings
from server.core.embedding import EmbeddingProvider
from server.knowledge.chunker import chunk_text
from server.memory import graph as kg
from server.storage.db import get_session_factory
from server.storage.milvus import delete_vectors, upsert_vectors
from server.storage.models import IngestJob, KnowledgeChunk, KnowledgeItem

logger = logging.getLogger(__name__)

SourceType = Literal["rss", "announcement", "report", "session", "card", "tool"]

DEMO_RSS_PREFIX = "rss:demo:"


def is_demo_knowledge_source(source: str | None) -> bool:
    return str(source or "").startswith(DEMO_RSS_PREFIX)


def content_hash(body: str, source: str) -> str:
    raw = f"{source}\n{body}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


async def ingest_document(
    *,
    title: str,
    body: str,
    source: str,
    source_type: SourceType,
    data_asof: datetime | None = None,
    symbols: list[str] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dedup → PG (+tsvector) → chunk → embed → Milvus → Neo4j entities."""
    settings = get_settings()
    if not settings.knowledge_auto_ingest and source_type not in ("report", "card", "session"):
        # uploads/cards/session still allowed for M4 acceptance even if flag off? plan says auto.
        pass

    if not source:
        raise ValueError("source is required")
    data_asof = data_asof or datetime.now(timezone.utc)
    if data_asof.tzinfo is None:
        data_asof = data_asof.replace(tzinfo=timezone.utc)
    symbols = [s.strip().upper() for s in (symbols or []) if s and s.strip()]
    body = (body or "").strip()
    title = (title or source)[:512]
    h = content_hash(body, source)

    factory = get_session_factory()
    async with factory() as db:
        existing = (
            await db.execute(select(KnowledgeItem).where(KnowledgeItem.content_hash == h))
        ).scalar_one_or_none()
        if existing is not None:
            return {
                "id": existing.id,
                "deduped": True,
                "source": existing.source,
                "source_type": existing.source_type,
                "title": existing.title,
            }

        item_id = uuid4().hex
        item = KnowledgeItem(
            id=item_id,
            content_hash=h,
            source=source,
            source_type=source_type,
            title=title,
            body=body,
            data_asof=data_asof,
            ingested_at=datetime.now(timezone.utc),
            symbols=symbols,
            meta=dict(meta or {}),
            status="active",
        )
        db.add(item)
        await db.flush()

        pieces = chunk_text(body)
        if not pieces:
            pieces = [title]
        emb_provider = EmbeddingProvider(settings)
        vectors = await emb_provider.embed(pieces)
        milvus_rows: list[dict[str, Any]] = []
        for i, (piece, vec) in enumerate(zip(pieces, vectors, strict=True)):
            cid = uuid4().hex
            mid = f"chunk:{cid}"
            db.add(
                KnowledgeChunk(
                    id=cid,
                    item_id=item_id,
                    chunk_index=i,
                    text=piece,
                    milvus_id=mid,
                )
            )
            milvus_rows.append(
                {
                    "id": mid,
                    "embedding": vec,
                    "text": piece[:8000],
                    "source": source,
                    "data_asof": data_asof.isoformat(),
                    "symbols": ",".join(symbols),
                    "meta_json": __import__("json").dumps(
                        {
                            "kind": "chunk",
                            "item_id": item_id,
                            "source_type": source_type,
                            "title": title,
                            "chunk_index": i,
                        },
                        ensure_ascii=False,
                    ),
                }
            )
        await db.commit()

    upsert_vectors(milvus_rows, settings=settings)
    graph_stats = kg.extract_and_write_from_text(
        f"{title}\n{body}",
        symbols=symbols,
        source=source,
        title=title,
    )
    return {
        "id": item_id,
        "deduped": False,
        "source": source,
        "source_type": source_type,
        "title": title,
        "chunks": len(milvus_rows),
        "symbols": symbols,
        "data_asof": data_asof.isoformat(),
        "ingested_at": datetime.now(timezone.utc).isoformat(),
        "graph": graph_stats,
    }


async def enqueue_ingest(
    source_type: SourceType,
    payload: dict[str, Any],
) -> str:
    jid = uuid4().hex
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            IngestJob(
                id=jid,
                source_type=source_type,
                payload=payload,
                status="pending",
                attempts=0,
            )
        )
        await db.commit()
    return jid


async def process_ingest_job(job_id: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        job = await db.get(IngestJob, job_id)
        if job is None:
            raise ValueError("job not found")
        job.status = "running"
        job.attempts = int(job.attempts or 0) + 1
        await db.commit()
        payload = dict(job.payload or {})
        source_type = job.source_type  # type: ignore[assignment]
        attempts = job.attempts

    try:
        result = await ingest_document(
            title=str(payload.get("title") or payload.get("source") or "untitled"),
            body=str(payload.get("body") or ""),
            source=str(payload.get("source") or f"{source_type}:{job_id}"),
            source_type=source_type,  # type: ignore[arg-type]
            data_asof=_parse_dt(payload.get("data_asof")),
            symbols=list(payload.get("symbols") or []),
            meta=dict(payload.get("meta") or {}),
        )
        async with factory() as db:
            job = await db.get(IngestJob, job_id)
            if job:
                job.status = "done"
                job.last_error = None
                await db.commit()
        return result
    except Exception as exc:  # noqa: BLE001
        logger.exception("ingest job %s failed", job_id)
        async with factory() as db:
            job = await db.get(IngestJob, job_id)
            if job:
                job.last_error = str(exc)
                if attempts >= 5:
                    job.status = "dead"
                    job.next_retry_at = None
                else:
                    job.status = "failed"
                    job.next_retry_at = datetime.now(timezone.utc) + timedelta(
                        seconds=min(3600, 2**attempts * 5)
                    )
                await db.commit()
        raise


async def retry_due_jobs(*, limit: int = 20) -> int:
    now = datetime.now(timezone.utc)
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(IngestJob)
                .where(
                    IngestJob.status == "failed",
                    IngestJob.next_retry_at.is_not(None),
                    IngestJob.next_retry_at <= now,
                )
                .limit(limit)
            )
        ).scalars().all()
        ids = [r.id for r in rows]
    ok = 0
    for jid in ids:
        try:
            await process_ingest_job(jid)
            ok += 1
        except Exception:  # noqa: BLE001
            continue
    return ok


async def ingest_stats() -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        by_source_raw = (
            await db.execute(
                select(
                    KnowledgeItem.source_type,
                    func.count(KnowledgeItem.id),
                    func.max(KnowledgeItem.ingested_at),
                )
                .where(~KnowledgeItem.source.startswith(DEMO_RSS_PREFIX))
                .group_by(KnowledgeItem.source_type)
            )
        ).all()
        demo_rss = (
            await db.execute(
                select(
                    func.count(KnowledgeItem.id),
                    func.max(KnowledgeItem.ingested_at),
                ).where(KnowledgeItem.source.startswith(DEMO_RSS_PREFIX))
            )
        ).one()
        failed = (
            await db.execute(
                select(func.count()).select_from(IngestJob).where(
                    IngestJob.status.in_(("failed", "dead"))
                )
            )
        ).scalar_one()
        pending = (
            await db.execute(
                select(func.count()).select_from(IngestJob).where(IngestJob.status == "pending")
            )
        ).scalar_one()
        recent = (
            await db.execute(
                select(KnowledgeItem).order_by(KnowledgeItem.ingested_at.desc()).limit(15)
            )
        ).scalars().all()
        dead = (
            await db.execute(
                select(IngestJob)
                .where(IngestJob.status.in_(("failed", "dead")))
                .order_by(IngestJob.updated_at.desc())
                .limit(10)
            )
        ).scalars().all()

    by_source = [
        {
            "source_type": row[0],
            "count": int(row[1]),
            "last_ingested_at": row[2].isoformat() if row[2] else None,
        }
        for row in by_source_raw
    ]
    demo_count = int(demo_rss[0] or 0)
    return {
        "by_source": by_source,
        "demo_rss_count": demo_count,
        "demo_rss": {
            "count": demo_count,
            "last_ingested_at": demo_rss[1].isoformat() if demo_rss[1] else None,
        },
        "failed_jobs": int(failed or 0),
        "pending_jobs": int(pending or 0),
        "recent": [
            {
                "id": r.id,
                "title": r.title,
                "source": r.source,
                "source_type": r.source_type,
                "symbols": r.symbols,
                "data_asof": r.data_asof.isoformat() if r.data_asof else None,
                "ingested_at": r.ingested_at.isoformat() if r.ingested_at else None,
                "is_demo": is_demo_knowledge_source(r.source),
            }
            for r in recent
        ],
        "dead_letters": [
            {
                "id": j.id,
                "source_type": j.source_type,
                "status": j.status,
                "attempts": j.attempts,
                "last_error": j.last_error,
                "next_retry_at": j.next_retry_at.isoformat() if j.next_retry_at else None,
            }
            for j in dead
        ],
    }


def _item_to_dict(r: KnowledgeItem, *, include_body: bool = True) -> dict[str, Any]:
    src = r.source or ""
    out: dict[str, Any] = {
        "id": r.id,
        "title": r.title,
        "source": src,
        "source_type": r.source_type,
        "symbols": list(r.symbols or []),
        "data_asof": r.data_asof.isoformat() if r.data_asof else None,
        "ingested_at": r.ingested_at.isoformat() if r.ingested_at else None,
        "content_hash": r.content_hash,
        "is_demo": is_demo_knowledge_source(src),
        "source_url": _source_url(src),
        "excerpt": (r.body or "")[:240],
        "meta": dict(r.meta or {}),
    }
    if include_body:
        out["body"] = r.body or ""
    return out


def _source_url(source: str) -> str | None:
    """Extract clickable URL from source tag (rss:https://… / rss:demo:https://…)."""
    s = (source or "").strip()
    if s.startswith(DEMO_RSS_PREFIX):
        rest = s[len(DEMO_RSS_PREFIX) :]
        return rest if rest.startswith("http") else None
    if s.startswith("rss:") and not s.startswith("rss:fail:"):
        rest = s[4:]
        return rest if rest.startswith("http") else None
    if s.startswith("http://") or s.startswith("https://"):
        return s
    return None


async def list_knowledge(
    *,
    source_type: str | None = None,
    q: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        if q:
            if source_type:
                sql = """
                    SELECT id, title, body, source, source_type, data_asof, symbols,
                           ingested_at, content_hash, meta
                    FROM knowledge_items
                    WHERE source_type = :stype
                      AND (
                        search_tsv @@ plainto_tsquery('simple', :q)
                        OR title ILIKE :like
                        OR body ILIKE :like
                      )
                    ORDER BY ingested_at DESC
                    LIMIT :lim
                """
                params = {"stype": source_type, "q": q, "like": f"%{q}%", "lim": limit}
            else:
                sql = """
                    SELECT id, title, body, source, source_type, data_asof, symbols,
                           ingested_at, content_hash, meta
                    FROM knowledge_items
                    WHERE search_tsv @@ plainto_tsquery('simple', :q)
                       OR title ILIKE :like
                       OR body ILIKE :like
                    ORDER BY ingested_at DESC
                    LIMIT :lim
                """
                params = {"q": q, "like": f"%{q}%", "lim": limit}
            rows = (await db.execute(text(sql), params)).mappings().all()
            items: list[dict[str, Any]] = []
            for r in rows:
                src = r["source"] or ""
                items.append(
                    {
                        "id": r["id"],
                        "title": r["title"],
                        "body": r["body"] or "",
                        "source": src,
                        "source_type": r["source_type"],
                        "symbols": list(r["symbols"] or []),
                        "data_asof": r["data_asof"].isoformat() if r["data_asof"] else None,
                        "ingested_at": r["ingested_at"].isoformat() if r["ingested_at"] else None,
                        "content_hash": r["content_hash"],
                        "is_demo": is_demo_knowledge_source(src),
                        "source_url": _source_url(src),
                        "excerpt": (r["body"] or "")[:240],
                        "meta": dict(r["meta"] or {}),
                    }
                )
            return items

        stmt = select(KnowledgeItem).order_by(KnowledgeItem.ingested_at.desc()).limit(limit)
        if source_type:
            stmt = stmt.where(KnowledgeItem.source_type == source_type)
        rows = (await db.execute(stmt)).scalars().all()
        return [_item_to_dict(r) for r in rows]


async def get_knowledge_item(item_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(KnowledgeItem, item_id)
        if row is None:
            return None
        return _item_to_dict(row)


async def delete_demo_rss_items() -> dict[str, Any]:
    """Delete all knowledge rows with source LIKE 'rss:demo:%' + Milvus + Neo4j edges."""
    factory = get_session_factory()
    milvus_ids: list[str] = []
    sources: list[str] = []
    item_ids: list[str] = []
    async with factory() as db:
        rows = (
            await db.execute(
                select(KnowledgeItem).where(KnowledgeItem.source.startswith(DEMO_RSS_PREFIX))
            )
        ).scalars().all()
        if not rows:
            return {"deleted": 0, "milvus": 0, "graph": {"relationships": 0, "events": 0}}
        item_ids = [r.id for r in rows]
        sources = [r.source for r in rows]
        chunks = (
            await db.execute(
                select(KnowledgeChunk).where(KnowledgeChunk.item_id.in_(item_ids))
            )
        ).scalars().all()
        for ch in chunks:
            if ch.milvus_id:
                milvus_ids.append(ch.milvus_id)
        for r in rows:
            await db.delete(r)
        await db.commit()

    milvus_n = delete_vectors(milvus_ids)
    graph_stats = kg.delete_mentioned_in_by_source_prefix(DEMO_RSS_PREFIX)
    # Also try per-source cleanup for exact Event names
    for src in sources:
        try:
            extra = kg.delete_mentioned_in_by_source_prefix(src)
            graph_stats["relationships"] += int(extra.get("relationships") or 0)
            graph_stats["events"] += int(extra.get("events") or 0)
        except Exception:  # noqa: BLE001
            continue
    return {
        "deleted": len(item_ids),
        "ids": item_ids,
        "milvus": milvus_n,
        "graph": graph_stats,
    }


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
