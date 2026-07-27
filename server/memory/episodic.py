"""Episodic memory — session summarize → PG + Milvus + graph + working memory."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.config import get_settings
from server.core.embedding import EmbeddingProvider
from server.core.model_provider import ModelProvider, ModelProviderError
from server.memory import graph as kg
from server.memory import working
from server.storage.db import get_session_factory
from server.storage.milvus import upsert_vectors
from server.storage.models import ChatMessage, ChatSession, EpisodicMemory


def _guess_symbols(text: str) -> list[str]:
    found = re.findall(r"\b(\d{6})\b", text or "")
    out: list[str] = []
    for s in found:
        if s not in out:
            out.append(s)
    return out


async def summarize_session(session_id: str) -> dict[str, Any] | None:
    settings = get_settings()
    if not settings.memory_episodic:
        return None

    factory = get_session_factory()
    title = "会话"
    prior_summary: str | None = None
    async with factory() as db:
        sess = await db.get(ChatSession, session_id)
        if sess is None:
            return None
        title = sess.title or "会话"
        prior_summary = sess.summary
        msgs = (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_id)
                .order_by(ChatMessage.seq.asc())
            )
        ).scalars().all()
        transcript = "\n".join(
            f"{m.role}/{m.agent_role or '-'}: {m.content[:500]}" for m in msgs[-40:]
        )

    symbols = _guess_symbols(transcript)
    viewpoints: list[str] = []
    todos: list[str] = []
    summary = ""

    try:
        data = await ModelProvider(settings).complete_json(
            [
                {
                    "role": "system",
                    "content": (
                        "你是会话总结器。只输出 JSON："
                        '{"summary":"...","symbols":["600519"],"viewpoints":["..."],"todos":["..."]}'
                    ),
                },
                {"role": "user", "content": f"标题：{title}\n\n对话：\n{transcript[:6000]}"},
            ],
            temperature=0.1,
            max_tokens=800,
        )
        summary = str(data.get("summary") or "").strip()
        symbols = list(dict.fromkeys([*symbols, *[str(s) for s in (data.get("symbols") or [])]]))
        viewpoints = [str(v) for v in (data.get("viewpoints") or [])][:8]
        todos = [str(t) for t in (data.get("todos") or [])][:8]
    except (ModelProviderError, Exception):  # noqa: BLE001
        summary = prior_summary or transcript[:400] or "（空会话）"

    if not summary:
        summary = f"会话「{title}」涉及标的：{', '.join(symbols) or '无'}。"

    eid = uuid4().hex
    milvus_id = f"episodic:{eid}"
    created = datetime.now(timezone.utc)

    async with factory() as db:
        row = EpisodicMemory(
            id=eid,
            session_id=session_id,
            title=title,
            summary=summary,
            symbols=symbols,
            viewpoints=viewpoints,
            todos=todos,
            milvus_id=milvus_id,
            meta={},
            created_at=created,
        )
        db.add(row)
        await db.commit()

    emb = await EmbeddingProvider(settings).embed_one(summary)
    upsert_vectors(
        [
            {
                "id": milvus_id,
                "embedding": emb,
                "text": summary[:8000],
                "source": f"episodic:{session_id}",
                "data_asof": created.isoformat(),
                "symbols": ",".join(symbols),
                "meta_json": json.dumps(
                    {"kind": "episodic", "session_id": session_id}, ensure_ascii=False
                ),
            }
        ],
        settings=settings,
    )

    kg.extract_and_write_from_text(
        summary + "\n" + " ".join(viewpoints),
        symbols=symbols,
        source=f"episodic:{session_id}",
        title=title,
    )
    await working.touch_entities(
        [(f"公司_{s}", "Company") for s in symbols],
        session_id=session_id,
    )
    # 自选仅允许：用户手动加自选，或对话中明确要求「加入自选」后由工具写入。
    # 禁止会话摘要/标的抽取自动 upsert_watchlist。

    from server.knowledge.ingest import ingest_document

    await ingest_document(
        title=f"会话摘要：{title}",
        body=summary,
        source=f"episodic:{session_id}",
        source_type="session",
        data_asof=created,
        symbols=symbols,
        meta={"episodic_id": eid, "viewpoints": viewpoints, "todos": todos},
    )

    return {
        "id": eid,
        "session_id": session_id,
        "title": title,
        "summary": summary,
        "symbols": symbols,
        "viewpoints": viewpoints,
        "todos": todos,
        "created_at": created.isoformat(),
    }


async def list_episodic(*, limit: int = 50) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(EpisodicMemory).order_by(EpisodicMemory.created_at.desc()).limit(limit)
            )
        ).scalars().all()
        return [
            {
                "id": r.id,
                "session_id": r.session_id,
                "title": r.title,
                "summary": r.summary,
                "symbols": r.symbols,
                "viewpoints": r.viewpoints,
                "todos": r.todos,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]


async def delete_episodic(eid: str) -> bool:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(EpisodicMemory, eid)
        if row is None:
            return False
        await db.delete(row)
        await db.commit()
        return True
