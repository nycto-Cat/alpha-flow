"""Minimal session WebSocket API — single-role token streaming (M1)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from server.core.agent_loop import run_agent_loop
from server.core.stream import error_event, new_session_id

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sessions"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    session_id: str | None = None
    force_loop: bool = False


@router.websocket("/ws/session")
async def session_ws(websocket: WebSocket) -> None:
    """Single shared WS: client sends chat / abort; server pushes stream events.

    Client → server:
      {"type":"chat","message":"...","session_id":null,"force_loop":false}
      {"type":"abort"}
      {"type":"ping"}

    Server → client: StreamEvent JSON (see server.core.stream).
    """
    await websocket.accept()
    abort_event = asyncio.Event()
    runner: asyncio.Task[None] | None = None

    async def _run(payload: dict[str, Any]) -> None:
        abort_event.clear()
        message = str(payload.get("message") or "").strip()
        if not message:
            await websocket.send_json(
                error_event(None, "message is required", code="bad_request").to_ws()
            )
            return
        sid = payload.get("session_id") or new_session_id()
        force_loop = bool(payload.get("force_loop"))
        try:
            async for event in run_agent_loop(
                message,
                session_id=str(sid),
                abort_event=abort_event,
                force_loop=force_loop,
            ):
                await websocket.send_json(event.to_ws())
        except WebSocketDisconnect:
            abort_event.set()
        except Exception as exc:  # noqa: BLE001
            logger.exception("session ws run failed")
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
                    f"unknown type: {msg_type}; expected chat|abort|ping",
                    code="bad_request",
                ).to_ws()
            )
    except WebSocketDisconnect:
        abort_event.set()
        if runner and not runner.done():
            runner.cancel()


@router.post("/api/sessions/run")
async def run_session_http(body: ChatRequest) -> dict[str, Any]:
    """HTTP helper for M1 acceptance (collects all stream events). Prefer WS for production."""
    events: list[dict[str, Any]] = []
    async for event in run_agent_loop(
        body.message,
        session_id=body.session_id or new_session_id(),
        force_loop=body.force_loop,
    ):
        events.append(event.to_ws())
    return {"events": events, "count": len(events)}
