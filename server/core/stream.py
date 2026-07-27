"""Unified WebSocket stream event protocol (plan §2.5).

session_start → plan(steps) → [role_start → token* → tool_call → tool_result → role_end]*
  → risk_gate → card_new* → done

M1 also emits stage_conclusion when loop-detect / max-iterations fire.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class EventType(StrEnum):
    SESSION_START = "session_start"
    PLAN = "plan"
    ROLE_START = "role_start"
    TOKEN = "token"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    ROLE_END = "role_end"
    RISK_GATE = "risk_gate"
    CARD_NEW = "card_new"
    CASE_NEW = "case_new"
    STAGE_CONCLUSION = "stage_conclusion"
    ERROR = "error"
    DONE = "done"


class StreamEvent(BaseModel):
    """Wire-format event pushed over WebSocket."""

    type: EventType
    ts: str = Field(default_factory=_now_iso)
    session_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    def to_ws(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def session_start(session_id: str, *, task: str, role: str) -> StreamEvent:
    return StreamEvent(
        type=EventType.SESSION_START,
        session_id=session_id,
        payload={"task": task, "role": role},
    )


def plan_event(
    session_id: str,
    steps: list[dict[str, Any]],
    *,
    meta: dict[str, Any] | None = None,
) -> StreamEvent:
    payload: dict[str, Any] = {"steps": steps, "count": len(steps)}
    if meta:
        payload["meta"] = meta
    return StreamEvent(
        type=EventType.PLAN,
        session_id=session_id,
        payload=payload,
    )


def role_start(session_id: str, role: str, *, role_name: str | None = None) -> StreamEvent:
    return StreamEvent(
        type=EventType.ROLE_START,
        session_id=session_id,
        payload={"role": role, "role_name": role_name or role},
    )


def token_event(session_id: str, role: str, text: str, *, phase: str = "answer") -> StreamEvent:
    return StreamEvent(
        type=EventType.TOKEN,
        session_id=session_id,
        payload={"role": role, "text": text, "phase": phase},
    )


def tool_call_event(
    session_id: str,
    *,
    role: str,
    call_id: str,
    name: str,
    arguments: dict[str, Any],
) -> StreamEvent:
    return StreamEvent(
        type=EventType.TOOL_CALL,
        session_id=session_id,
        payload={
            "role": role,
            "call_id": call_id,
            "name": name,
            "arguments": arguments,
            "status": "running",
            "message": f"正在调用工具 {name}",
        },
    )


def tool_result_event(
    session_id: str,
    *,
    role: str,
    call_id: str,
    name: str,
    summary: str,
    source: str,
    data_asof: str,
    ok: bool = True,
) -> StreamEvent:
    return StreamEvent(
        type=EventType.TOOL_RESULT,
        session_id=session_id,
        payload={
            "role": role,
            "call_id": call_id,
            "name": name,
            "summary": summary,
            "source": source,
            "data_asof": data_asof,
            "ok": ok,
        },
    )


def role_end(session_id: str, role: str) -> StreamEvent:
    return StreamEvent(
        type=EventType.ROLE_END,
        session_id=session_id,
        payload={"role": role},
    )


def risk_gate_event(
    session_id: str,
    *,
    decision: Literal["pass", "veto"],
    reason: str = "",
) -> StreamEvent:
    return StreamEvent(
        type=EventType.RISK_GATE,
        session_id=session_id,
        payload={"decision": decision, "reason": reason},
    )


def stage_conclusion(
    session_id: str,
    *,
    reason: Literal["loop_detected", "max_iterations", "aborted"],
    iterations: int,
    partial_summary: str,
    tool_trace: list[dict[str, Any]],
    completed_steps: list[dict[str, Any]] | None = None,
) -> StreamEvent:
    return StreamEvent(
        type=EventType.STAGE_CONCLUSION,
        session_id=session_id,
        payload={
            "reason": reason,
            "iterations": iterations,
            "partial_summary": partial_summary,
            "tool_trace": tool_trace,
            "completed_steps": completed_steps or [],
        },
    )


def error_event(session_id: str | None, message: str, *, code: str = "error") -> StreamEvent:
    return StreamEvent(
        type=EventType.ERROR,
        session_id=session_id,
        payload={"code": code, "message": message},
    )


def done_event(
    session_id: str,
    *,
    status: str = "ok",
    meta: dict[str, Any] | None = None,
) -> StreamEvent:
    payload: dict[str, Any] = {"status": status}
    if meta:
        payload.update(meta)
    return StreamEvent(
        type=EventType.DONE,
        session_id=session_id,
        payload=payload,
    )


def card_new_event(
    session_id: str,
    *,
    card: dict[str, Any],
) -> StreamEvent:
    return StreamEvent(
        type=EventType.CARD_NEW,
        session_id=session_id,
        payload={"card": card},
    )


def case_new_event(
    session_id: str,
    *,
    case: dict[str, Any],
) -> StreamEvent:
    return StreamEvent(
        type=EventType.CASE_NEW,
        session_id=session_id,
        payload={"case": case},
    )


def new_session_id() -> str:
    return uuid4().hex
