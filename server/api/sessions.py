"""Session REST + WebSocket API with PostgreSQL persistence (M2)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from server.core.agent_loop import run_agent_loop
from server.core.orchestrator import DemoMode, run_orchestrator
from server.core.stream import EventType, error_event, new_session_id
from server.memory import cards as cards_mem
from server.memory import episodic as episodic_mem
from server.services.active_runs import active_runs
from server.services.sessions import (
    add_message,
    auto_title_for_session,
    bulk_delete_sessions,
    delete_session,
    ensure_session,
    event_to_persistable,
    get_session_detail,
    list_sessions,
    mark_superseded_after_last_user,
    update_summary,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sessions"])

_HISTORY_LIMIT = 6


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    session_id: str | None = None
    force_loop: bool = False
    regenerate: bool = False
    # M3: multi-role orchestrator is default; set False to use M1 single-agent loop
    orchestrate: bool = True
    demo: DemoMode = None


class SessionCreateRequest(BaseModel):
    title: str | None = None


class BulkDeleteRequest(BaseModel):
    title_contains: str = Field(min_length=1, max_length=128)


@router.get("/api/sessions")
async def api_list_sessions(
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    items = await list_sessions(q=q, limit=limit)
    return {"items": items, "count": len(items)}


@router.post("/api/sessions")
async def api_create_session(body: SessionCreateRequest) -> dict[str, Any]:
    sid = new_session_id()
    sess = await ensure_session(sid, title=body.title or "新会话")
    return {
        "id": sess.id,
        "title": sess.title,
        "summary": sess.summary,
        "status": sess.status,
        "created_at": sess.created_at.isoformat() if sess.created_at else None,
        "updated_at": sess.updated_at.isoformat() if sess.updated_at else None,
    }


@router.post("/api/sessions/bulk_delete")
async def api_bulk_delete_sessions(body: BulkDeleteRequest) -> dict[str, Any]:
    deleted = await bulk_delete_sessions(title_contains=body.title_contains)
    return {"ok": True, "deleted": deleted}


@router.get("/api/sessions/{session_id}")
async def api_get_session(
    session_id: str,
    include_superseded: bool = Query(default=False),
) -> dict[str, Any]:
    detail = await get_session_detail(session_id, include_superseded=include_superseded)
    if detail is None:
        raise HTTPException(status_code=404, detail="session not found")
    return detail


@router.delete("/api/sessions/{session_id}")
async def api_delete_session(session_id: str) -> dict[str, Any]:
    ok = await delete_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="session not found")
    return {"ok": True}


@router.get("/api/sessions/{session_id}/snapshot")
async def api_session_snapshot(session_id: str) -> dict[str, Any]:
    """Reconnect helper: persisted history + in-flight run buffer if any."""
    detail = await get_session_detail(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="session not found")
    run = await active_runs.get(session_id)
    active = None
    if run is not None and run.status == "running":
        active = {
            "status": run.status,
            "events": list(run.events),
            "assistant_buffer": run.assistant_buffer,
        }
    return {"session": detail, "active_run": active}


def _history_from_detail(
    detail: dict[str, Any] | None,
    *,
    regenerate: bool = False,
) -> list[dict[str, str]]:
    """Last N user/assistant turns for intent resolution (skip tool/event/superseded)."""
    msgs = list((detail or {}).get("messages") or [])
    chat: list[dict[str, str]] = []
    for m in msgs:
        payload = m.get("payload") or {}
        if payload.get("superseded") is True:
            continue
        role = str(m.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = str(m.get("content") or "")
        if not content.strip():
            continue
        chat.append({"role": role, "content": content})
    if regenerate:
        last_user_idx: int | None = None
        for i in range(len(chat) - 1, -1, -1):
            if chat[i]["role"] == "user":
                last_user_idx = i
                break
        if last_user_idx is not None:
            chat = chat[:last_user_idx]
    return chat[-_HISTORY_LIMIT:]


async def _persist_run(
    session_id: str,
    user_message: str,
    *,
    regenerate: bool = False,
) -> None:
    await ensure_session(session_id)
    if regenerate:
        await mark_superseded_after_last_user(session_id)
        return
    await add_message(session_id, role="user", content=user_message)
    asyncio.create_task(auto_title_for_session(session_id, user_message))


async def _handle_stream_event(session_id: str, event: dict[str, Any], token_buf: list[str]) -> None:
    await active_runs.append(session_id, event)
    etype = event.get("type")
    payload = event.get("payload") or {}

    if etype == EventType.TOKEN.value:
        phase = payload.get("phase") or "answer"
        if phase in ("answer", "stage_conclusion"):
            token_buf.append(str(payload.get("text") or ""))
        return

    async def _flush_assistant() -> None:
        text = "".join(token_buf).strip()
        token_buf.clear()
        if not text:
            return
        agent = str(payload.get("role") or "agent")
        await add_message(session_id, role="assistant", content=text, agent_role=agent)
        await update_summary(session_id, text[:240])

    if etype in (
        EventType.STAGE_CONCLUSION.value,
        EventType.DONE.value,
        EventType.ERROR.value,
        EventType.ROLE_END.value,
    ):
        await _flush_assistant()

    if etype == EventType.CARD_NEW.value:
        card = payload.get("card") or {}
        await add_message(
            session_id,
            role="event",
            content=str(card.get("title") or "分析卡片"),
            event_type=etype,
            payload=payload,
        )
        try:
            await cards_mem.save_card(card, session_id=session_id)
        except Exception:  # noqa: BLE001
            logger.exception("failed to persist analysis card")
        return

    if etype == EventType.CASE_NEW.value:
        case = payload.get("case") or {}
        await add_message(
            session_id,
            role="event",
            content=f"选股案例 {case.get('symbol') or ''} · {case.get('stance') or ''}",
            event_type=etype,
            payload=payload,
        )
        return

    if etype == EventType.DONE.value:
        status = str(payload.get("status") or "ok")
        # Attach research meta onto a durable event so reload restores chat badges
        if any(
            payload.get(k) is not None
            for k in (
                "selection_case_id",
                "backtest_status",
                "data_stale",
                "data_stale_reason",
                "data_asof_badge",
                "demo_data",
                "is_selection",
                "is_strategy",
            )
        ):
            await add_message(
                session_id,
                role="event",
                content="研究验证元数据",
                event_type="research_meta",
                payload=payload,
            )
        if status in ("ok", "veto_exhausted", "aborted"):
            try:
                await episodic_mem.summarize_session(session_id)
            except Exception:  # noqa: BLE001
                logger.exception("failed to summarize session %s", session_id)
        return

    if etype in (EventType.ROLE_END.value, EventType.SESSION_START.value):
        return

    mapped = event_to_persistable(event)
    if mapped is None:
        return
    role, content, event_type, mapped_payload = mapped
    await add_message(
        session_id,
        role=role if role != "assistant" else "event",
        content=content,
        event_type=event_type,
        payload=mapped_payload,
        agent_role=(mapped_payload or {}).get("role"),
    )


async def _abort_sid(sid: str | None) -> None:
    if not sid:
        return
    ev = active_runs.abort_events.get(sid)
    if ev is not None:
        ev.set()


@router.websocket("/ws/session")
async def session_ws(websocket: WebSocket) -> None:
    """WS: chat | abort | ping | subscribe(snapshot for reconnect)."""
    await websocket.accept()
    watching_sid: str | None = None
    forwarder: asyncio.Task[None] | None = None

    async def _stop_forwarder() -> None:
        nonlocal forwarder
        if forwarder and not forwarder.done():
            forwarder.cancel()
            try:
                await forwarder
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        forwarder = None

    async def _forward_live(sid: str, q: asyncio.Queue[Any]) -> None:
        try:
            while True:
                item = await q.get()
                if active_runs.is_end_sentinel(item):
                    break
                try:
                    await websocket.send_json(item)
                except (WebSocketDisconnect, RuntimeError):
                    break
        finally:
            await active_runs.unsubscribe(sid, q)

    async def _run(payload: dict[str, Any]) -> None:
        message = str(payload.get("message") or "").strip()
        if not message:
            try:
                await websocket.send_json(
                    error_event(None, "message is required", code="bad_request").to_ws()
                )
            except (WebSocketDisconnect, RuntimeError):
                pass
            return
        sid = str(payload.get("session_id") or new_session_id())
        force_loop = bool(payload.get("force_loop"))
        regenerate = bool(payload.get("regenerate"))
        orchestrate = payload.get("orchestrate", True)
        demo = payload.get("demo")
        token_buf: list[str] = []
        abort_event = asyncio.Event()
        active_runs.abort_events[sid] = abort_event
        detached = False
        try:
            await ensure_session(sid)
            # History before persisting this turn (regenerate: cut before last user)
            detail = await get_session_detail(sid)
            history = _history_from_detail(detail, regenerate=regenerate)
            await _persist_run(sid, message, regenerate=regenerate)
            await active_runs.start(sid)
            if force_loop or orchestrate is False:
                stream = run_agent_loop(
                    message,
                    session_id=sid,
                    abort_event=abort_event,
                    force_loop=force_loop,
                )
            else:
                stream = run_orchestrator(
                    message,
                    session_id=sid,
                    abort_event=abort_event,
                    demo=demo,
                    history=history,
                )
            async for event in stream:
                wire = event.to_ws()
                await _handle_stream_event(sid, wire, token_buf)
                if not detached:
                    try:
                        await websocket.send_json(wire)
                    except (WebSocketDisconnect, RuntimeError):
                        detached = True
            status = "aborted" if abort_event.is_set() else "done"
            leftover = "".join(token_buf).strip()
            if leftover:
                await add_message(sid, role="assistant", content=leftover, agent_role="agent")
                await update_summary(sid, leftover[:240])
            await active_runs.finish(sid, status=status)
        except Exception as exc:  # noqa: BLE001
            logger.exception("session ws run failed")
            await active_runs.finish(sid, status="error")
            if not detached:
                try:
                    await websocket.send_json(
                        error_event(str(sid), f"session failed: {exc}", code="ws_error").to_ws()
                    )
                except (WebSocketDisconnect, RuntimeError):
                    pass
        finally:
            active_runs.run_tasks.pop(sid, None)

    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")
            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
                continue
            if msg_type == "abort":
                target = str(data.get("session_id") or watching_sid or "") or None
                await _abort_sid(target)
                continue
            if msg_type == "subscribe":
                sid = str(data.get("session_id") or "")
                if not sid:
                    await websocket.send_json(
                        error_event(None, "session_id required", code="bad_request").to_ws()
                    )
                    continue
                detail = await get_session_detail(sid)
                if detail is None:
                    await websocket.send_json(
                        error_event(sid, "session not found", code="not_found").to_ws()
                    )
                    continue
                watching_sid = sid
                active, live_q = await active_runs.snapshot_and_subscribe(sid)
                if active is None or active.get("status") != "running":
                    if live_q is not None:
                        await active_runs.unsubscribe(sid, live_q)
                        live_q = None
                    active = None
                await websocket.send_json(
                    {
                        "type": "snapshot",
                        "session_id": sid,
                        "session": detail,
                        "active_run": active,
                    }
                )
                await _stop_forwarder()
                if live_q is not None:
                    forwarder = asyncio.create_task(_forward_live(sid, live_q))
                continue
            if msg_type == "chat":
                sid = str(data.get("session_id") or new_session_id())
                watching_sid = sid
                # Abort prior run on this sid if still going
                prior = active_runs.run_tasks.get(sid)
                if prior and not prior.done():
                    await _abort_sid(sid)
                    try:
                        await asyncio.wait_for(asyncio.shield(prior), timeout=2.0)
                    except (TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                        prior.cancel()
                await _stop_forwarder()
                task = asyncio.create_task(_run(data))
                active_runs.run_tasks[sid] = task
                continue
            await websocket.send_json(
                error_event(
                    None,
                    f"unknown type: {msg_type}; expected chat|abort|ping|subscribe",
                    code="bad_request",
                ).to_ws()
            )
    except WebSocketDisconnect:
        # Detach only — do not abort background runners
        await _stop_forwarder()


@router.post("/api/sessions/run")
async def run_session_http(body: ChatRequest) -> dict[str, Any]:
    """HTTP helper — persists like WS and returns collected events."""
    sid = body.session_id or new_session_id()
    await ensure_session(sid)
    detail = await get_session_detail(sid)
    history = _history_from_detail(detail, regenerate=body.regenerate)
    await _persist_run(sid, body.message, regenerate=body.regenerate)
    await active_runs.start(sid)
    events: list[dict[str, Any]] = []
    token_buf: list[str] = []
    if body.force_loop or not body.orchestrate:
        stream = run_agent_loop(
            body.message,
            session_id=sid,
            force_loop=body.force_loop,
        )
    else:
        stream = run_orchestrator(
            body.message,
            session_id=sid,
            demo=body.demo,
            history=history,
        )
    async for event in stream:
        wire = event.to_ws()
        await _handle_stream_event(sid, wire, token_buf)
        events.append(wire)
    leftover = "".join(token_buf).strip()
    if leftover:
        await add_message(sid, role="assistant", content=leftover, agent_role="agent")
    await active_runs.finish(sid, status="done")
    detail = await get_session_detail(sid)
    return {"session_id": sid, "events": events, "count": len(events), "session": detail}
