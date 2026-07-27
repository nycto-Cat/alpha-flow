"""Chat session persistence service (PostgreSQL)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from server.core.model_provider import ModelProvider, ModelProviderError
from server.core.stream import EventType
from server.storage.db import get_session_factory
from server.storage.models import ChatMessage, ChatSession


def _new_id() -> str:
    return uuid4().hex


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _heuristic_title(message: str) -> str:
    text = " ".join(message.strip().split())
    if not text:
        return "新会话"
    return text if len(text) <= 36 else text[:36] + "…"


async def ensure_session(
    session_id: str,
    *,
    title: str | None = None,
    refresh_title: bool = False,
) -> ChatSession:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(ChatSession, session_id)
        if row is not None:
            if refresh_title and title and row.title != title:
                row.title = title
                await db.commit()
                await db.refresh(row)
            return row
        row = ChatSession(
            id=session_id,
            title=title or "新会话",
            summary=None,
            status="active",
            meta={},
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row


async def next_seq(db: AsyncSession, session_id: str) -> int:
    result = await db.execute(
        select(func.coalesce(func.max(ChatMessage.seq), 0)).where(
            ChatMessage.session_id == session_id
        )
    )
    return int(result.scalar_one()) + 1


async def add_message(
    session_id: str,
    *,
    role: str,
    content: str = "",
    agent_role: str | None = None,
    event_type: str | None = None,
    payload: dict[str, Any] | None = None,
) -> ChatMessage:
    factory = get_session_factory()
    async with factory() as db:
        # touch session
        sess = await db.get(ChatSession, session_id)
        if sess is None:
            sess = ChatSession(id=session_id, title="新会话", status="active", meta={})
            db.add(sess)
            await db.flush()
        seq = await next_seq(db, session_id)
        msg = ChatMessage(
            id=_new_id(),
            session_id=session_id,
            seq=seq,
            role=role,
            agent_role=agent_role,
            content=content,
            event_type=event_type,
            payload=payload or {},
        )
        db.add(msg)
        sess.updated_at = _utcnow()
        await db.commit()
        await db.refresh(msg)
        return msg


async def list_sessions(*, q: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(ChatSession).where(ChatSession.status == "active")
        if q:
            like = f"%{q.strip()}%"
            stmt = stmt.where(
                or_(ChatSession.title.ilike(like), ChatSession.summary.ilike(like))
            )
        stmt = stmt.order_by(ChatSession.updated_at.desc()).limit(limit)
        rows = (await db.execute(stmt)).scalars().all()
        return [_session_brief(r) for r in rows]


async def get_session_detail(
    session_id: str,
    *,
    include_superseded: bool = False,
) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        sess = await db.get(ChatSession, session_id)
        if sess is None:
            return None
        msgs = (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_id)
                .order_by(ChatMessage.seq.asc())
            )
        ).scalars().all()
        out: list[dict[str, Any]] = []
        for m in msgs:
            payload = m.payload or {}
            if not include_superseded and payload.get("superseded") is True:
                continue
            out.append(_message_dict(m))
        return {
            **_session_brief(sess),
            "messages": out,
        }


async def mark_superseded_after_last_user(session_id: str) -> int:
    """Soft-delete messages after the latest user turn (regenerate). Returns marked count."""
    factory = get_session_factory()
    async with factory() as db:
        anchor = (
            await db.execute(
                select(ChatMessage)
                .where(
                    ChatMessage.session_id == session_id,
                    ChatMessage.role == "user",
                )
                .order_by(ChatMessage.seq.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if anchor is None:
            return 0
        rows = (
            await db.execute(
                select(ChatMessage).where(
                    ChatMessage.session_id == session_id,
                    ChatMessage.seq > anchor.seq,
                )
            )
        ).scalars().all()
        now_iso = _utcnow().isoformat()
        marked = 0
        for row in rows:
            payload = dict(row.payload or {})
            if payload.get("superseded") is True:
                continue
            payload["superseded"] = True
            payload["superseded_at"] = now_iso
            row.payload = payload
            flag_modified(row, "payload")
            marked += 1
        if marked:
            await db.commit()
        return marked


async def delete_session(session_id: str) -> bool:
    factory = get_session_factory()
    async with factory() as db:
        sess = await db.get(ChatSession, session_id)
        if sess is None:
            return False
        sess.status = "archived"
        sess.updated_at = _utcnow()
        await db.commit()
        return True


async def bulk_delete_sessions(*, title_contains: str) -> int:
    """Archive active sessions whose title contains the given substring (case-insensitive)."""
    needle = (title_contains or "").strip()
    if not needle:
        return 0
    factory = get_session_factory()
    async with factory() as db:
        like = f"%{needle}%"
        rows = (
            await db.execute(
                select(ChatSession).where(
                    ChatSession.status == "active",
                    ChatSession.title.ilike(like),
                )
            )
        ).scalars().all()
        count = 0
        now = _utcnow()
        for sess in rows:
            sess.status = "archived"
            sess.updated_at = now
            count += 1
        await db.commit()
        return count


async def update_title(session_id: str, title: str) -> None:
    factory = get_session_factory()
    async with factory() as db:
        sess = await db.get(ChatSession, session_id)
        if sess is None:
            return
        sess.title = title[:256]
        sess.updated_at = _utcnow()
        await db.commit()


async def update_summary(session_id: str, summary: str) -> None:
    factory = get_session_factory()
    async with factory() as db:
        sess = await db.get(ChatSession, session_id)
        if sess is None:
            return
        sess.summary = summary[:2000]
        sess.updated_at = _utcnow()
        await db.commit()


async def auto_title_for_session(session_id: str, user_message: str) -> str:
    """Generate short title; fall back to heuristic if LLM fails."""
    factory = get_session_factory()
    async with factory() as db:
        sess = await db.get(ChatSession, session_id)
        if sess is None:
            return _heuristic_title(user_message)
        if sess.title and sess.title != "新会话":
            return sess.title

    title = _heuristic_title(user_message)
    try:
        provider = ModelProvider()
        raw = await provider.complete_text(
            [
                {
                    "role": "system",
                    "content": (
                        "为金融研究会话生成标题。规则：最多16个汉字；只输出标题本身；"
                        "不要解释、不要引号、不要荐股措辞。"
                    ),
                },
                {"role": "user", "content": f"用户消息：{user_message[:500]}\n标题："},
            ],
            temperature=0.2,
            max_tokens=32,
            prefer_content=True,
        )
        cleaned = " ".join(raw.strip().split()).strip("「」\"'：: ")
        # Reject leaked instructions / empty
        bad = ("不要", "规则", "标题", "输出", "汉字", "system", "assistant")
        if cleaned and len(cleaned) <= 24 and not any(b in cleaned for b in bad):
            title = cleaned[:16]
    except (ModelProviderError, Exception):  # noqa: BLE001
        pass

    await update_title(session_id, title)
    return title


def event_to_persistable(event: dict[str, Any]) -> tuple[str, str, str | None, dict[str, Any]] | None:
    """Map stream event → (role, content, event_type, payload) or None to skip."""
    etype = event.get("type")
    payload = event.get("payload") or {}
    if etype == EventType.TOKEN.value:
        return None  # tokens accumulate into assistant message separately
    if etype == EventType.SESSION_START.value:
        return "event", "", etype, payload
    if etype == EventType.PLAN.value:
        return "event", "", etype, payload
    if etype == EventType.TOOL_CALL.value:
        name = payload.get("name", "")
        return "tool", f"调用 {name}", etype, payload
    if etype == EventType.TOOL_RESULT.value:
        return "tool", str(payload.get("summary") or ""), etype, payload
    if etype == EventType.STAGE_CONCLUSION.value:
        return "assistant", str(payload.get("partial_summary") or ""), etype, payload
    if etype == EventType.ROLE_START.value:
        return "event", "", etype, payload
    if etype == EventType.ROLE_END.value:
        return "event", "", etype, payload
    if etype == EventType.RISK_GATE.value:
        return "event", "", etype, payload
    if etype == EventType.ERROR.value:
        return "system", str(payload.get("message") or "error"), etype, payload
    if etype == EventType.DONE.value:
        return "event", "", etype, payload
    return "event", "", str(etype), payload


def _session_brief(sess: ChatSession) -> dict[str, Any]:
    return {
        "id": sess.id,
        "title": sess.title,
        "summary": sess.summary,
        "status": sess.status,
        "created_at": sess.created_at.isoformat() if sess.created_at else None,
        "updated_at": sess.updated_at.isoformat() if sess.updated_at else None,
        "meta": sess.meta or {},
    }


def _message_dict(msg: ChatMessage) -> dict[str, Any]:
    return {
        "id": msg.id,
        "session_id": msg.session_id,
        "seq": msg.seq,
        "role": msg.role,
        "agent_role": msg.agent_role,
        "content": msg.content,
        "event_type": msg.event_type,
        "payload": msg.payload or {},
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
    }
