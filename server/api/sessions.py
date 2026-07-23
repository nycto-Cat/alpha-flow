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
    update_summary,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sessions"])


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
async def api_get_session(session_id: str) -> dict[str, Any]:
    detail = await get_session_detail(session_id)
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


async def _persist_run(
    session_id: str,
    user_message: str,
    *,
    regenerate: bool = False,
) -> None:
    await ensure_session(session_id)
    if not regenerate:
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


@router.websocket("/ws/session")
async def session_ws(websocket: WebSocket) -> None:
    """WS: chat | abort | ping | subscribe(snapshot for reconnect)."""
    await websocket.accept()
    abort_event = asyncio.Event()
    runner: asyncio.Task[None] | None = None
    current_sid: str | None = None

    async def _run(payload: dict[str, Any]) -> None:
        nonlocal current_sid
        abort_event.clear()
        message = str(payload.get("message") or "").strip()
        if not message:
            await websocket.send_json(
                error_event(None, "message is required", code="bad_request").to_ws()
            )
            return
        sid = str(payload.get("session_id") or new_session_id())
        current_sid = sid
        force_loop = bool(payload.get("force_loop"))
        regenerate = bool(payload.get("regenerate"))
        orchestrate = payload.get("orchestrate", True)
        demo = payload.get("demo")
        token_buf: list[str] = []
        try:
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
                )
            async for event in stream:
                wire = event.to_ws()
                await _handle_stream_event(sid, wire, token_buf)
                await websocket.send_json(wire)
            status = "aborted" if abort_event.is_set() else "done"
            leftover = "".join(token_buf).strip()
            if leftover:
                await add_message(sid, role="assistant", content=leftover, agent_role="agent")
                await update_summary(sid, leftover[:240])
            await active_runs.finish(sid, status=status)
        except WebSocketDisconnect:
            abort_event.set()
            await active_runs.finish(sid, status="aborted")
        except Exception as exc:  # noqa: BLE001
            logger.exception("session ws run failed")
            await active_runs.finish(sid, status="error")
            await websocket.send_json(
                error_event(str(sid), f"session failed: {exc}", code="ws_error").to_ws()
            )

    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")
            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
                continue
            if msg_type == "abort":
                abort_event.set()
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
                run = await active_runs.get(sid)
                active = None
                if run is not None and run.status == "running":
                    active = {
                        "status": run.status,
                        "events": list(run.events),
                        "assistant_buffer": run.assistant_buffer,
                    }
                await websocket.send_json(
                    {
                        "type": "snapshot",
                        "session_id": sid,
                        "session": detail,
                        "active_run": active,
                    }
                )
                continue
            if msg_type == "chat":
                if runner and not runner.done():
                    abort_event.set()
                    try:
                        await asyncio.wait_for(runner, timeout=2.0)
                    except (TimeoutError, asyncio.CancelledError):
                        runner.cancel()
                    abort_event = asyncio.Event()
                runner = asyncio.create_task(_run(data))
                continue
            await websocket.send_json(
                error_event(
                    None,
                    f"unknown type: {msg_type}; expected chat|abort|ping|subscribe",
                    code="bad_request",
                ).to_ws()
            )
    except WebSocketDisconnect:
        abort_event.set()
        if runner and not runner.done():
            runner.cancel()
        if current_sid:
            await active_runs.finish(current_sid, status="aborted")


@router.post("/api/sessions/run")
async def run_session_http(body: ChatRequest) -> dict[str, Any]:
    """HTTP helper — persists like WS and returns collected events."""
    sid = body.session_id or new_session_id()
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
