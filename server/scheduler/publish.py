"""Job output → risk gate → session (by push_mode) + proactive message + WS push."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from server.core.guardrails import GateResult, check_banned_phrases, check_evidence_chain, check_numbers
from server.core.stream import new_session_id
from server.core.tools import ToolResult
from server.plugins.notifier import mark_notifier_activity, notifier
from server.services.sessions import add_message, ensure_session, update_summary
from server.storage.db import get_session_factory
from server.storage.models import JobRunLog, ProactiveMessage, ScheduledJob

logger = logging.getLogger("alphaflow.scheduler")

PushMode = Literal["new_session", "job_session", "timeline_only"]
VALID_PUSH_MODES = frozenset({"new_session", "job_session", "timeline_only"})


def normalize_push_mode(raw: str | None, *, default: str = "job_session") -> PushMode:
    mode = (raw or default).strip().lower()
    if mode not in VALID_PUSH_MODES:
        return "job_session"  # type: ignore[return-value]
    return mode  # type: ignore[return-value]


def job_session_id(job_id: str) -> str:
    """Stable session id for job_session push mode (fits String(64))."""
    sid = f"job-{job_id}"
    return sid[:64]


def gate_job_output(
    text: str,
    *,
    tool_results: list[ToolResult] | None = None,
    evidence_card_ids: list[str] | None = None,
) -> GateResult:
    """Code-enforced gate for job pushes (not LLM discretionary)."""
    issues = []
    wording, sanitized = check_banned_phrases(text)
    issues.extend(wording)
    if tool_results:
        issues.extend(check_numbers(sanitized, tool_results))
    issues.extend(
        check_evidence_chain(
            sanitized,
            evidence_card_ids=evidence_card_ids,
        )
    )
    hard = [i for i in issues if i.severity == "veto"]
    if hard:
        return GateResult(decision="veto", issues=issues, sanitized_text=sanitized)
    return GateResult(decision="pass", issues=issues, sanitized_text=sanitized)


async def append_run_log(
    job_id: str,
    *,
    status: str,
    message: str = "",
    detail: dict[str, Any] | None = None,
    attempt: int = 1,
    failure_class: str | None = None,
    scheduled_retry_at: datetime | None = None,
) -> None:
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            JobRunLog(
                id=uuid4().hex,
                job_id=job_id,
                status=status,
                message=message[:4000],
                detail=dict(detail or {}),
                attempt=int(attempt),
                failure_class=failure_class,
                scheduled_retry_at=scheduled_retry_at,
            )
        )
        job = await db.get(ScheduledJob, job_id)
        if job is not None:
            job.last_status = status
            job.last_run_at = datetime.now(timezone.utc)
            job.last_error = (
                None
                if status in ("ok", "pushed", "skipped", "running", "warn")
                else message[:2000]
            )
        await db.commit()


async def _load_job_push_context(job_id: str) -> tuple[PushMode, str]:
    """Return (push_mode, session_title) for a job."""
    factory = get_session_factory()
    async with factory() as db:
        job = await db.get(ScheduledJob, job_id)
        if job is None:
            return "job_session", "定时任务"
        return normalize_push_mode(getattr(job, "push_mode", None)), (job.name or "定时任务")[:80]


async def publish_proactive(
    *,
    job_id: str,
    title: str,
    body: str,
    role_id: str = "strategy_manager",
    tool_results: list[ToolResult] | None = None,
    evidence_card_ids: list[str] | None = None,
    push_mode: str | None = None,
    create_session: bool | None = None,
) -> dict[str, Any]:
    """Risk-gate then route by push_mode:

    - new_session: create a fresh chat session each push
    - job_session: idempotent ensure_session(job-{job_id}), append messages
    - timeline_only: ProactiveMessage only (no chat session)
    """
    gate = gate_job_output(
        body,
        tool_results=tool_results,
        evidence_card_ids=evidence_card_ids or ["job_system"],
    )
    if gate.decision == "veto":
        await append_run_log(
            job_id,
            status="blocked",
            message=gate.reason,
            detail={"title": title},
        )
        factory = get_session_factory()
        mid = uuid4().hex
        async with factory() as db:
            db.add(
                ProactiveMessage(
                    id=mid,
                    job_id=job_id,
                    session_id=None,
                    title=f"[已拦截] {title}",
                    body=gate.sanitized_text or body,
                    role_id=role_id,
                    read=True,
                    blocked=True,
                    block_reason=gate.reason,
                )
            )
            await db.commit()
        await notifier.broadcast(
            {
                "type": "proactive_blocked",
                "payload": {
                    "id": mid,
                    "job_id": job_id,
                    "title": title,
                    "reason": gate.reason,
                },
            }
        )
        mark_notifier_activity()
        return {"ok": False, "blocked": True, "reason": gate.reason, "message_id": mid}

    text = gate.sanitized_text or body
    job_mode, job_title = await _load_job_push_context(job_id)
    mode = normalize_push_mode(push_mode) if push_mode else job_mode
    # Legacy override: create_session=False → timeline_only
    if create_session is False:
        mode = "timeline_only"
    elif create_session is True and push_mode is None:
        # Explicit True without push_mode keeps resolved job mode (do not force new_session)
        pass

    session_id: str | None = None
    if mode == "new_session":
        session_id = new_session_id()
        await ensure_session(session_id, title=(title or job_title)[:80])
        await add_message(session_id, role="assistant", content=text, agent_role=role_id)
        await update_summary(session_id, text[:240])
    elif mode == "job_session":
        session_id = job_session_id(job_id)
        # Idempotent: first call creates with job name; later calls reuse
        await ensure_session(session_id, title=job_title, refresh_title=True)
        await add_message(session_id, role="assistant", content=text, agent_role=role_id)
        await update_summary(session_id, text[:240])
    else:
        # timeline_only — no chat session
        session_id = None

    mid = uuid4().hex
    now = datetime.now(timezone.utc)
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            ProactiveMessage(
                id=mid,
                job_id=job_id,
                session_id=session_id,
                title=title,
                body=text,
                role_id=role_id,
                read=False,
                blocked=False,
                created_at=now,
            )
        )
        await db.commit()

    event = {
        "type": "proactive_message",
        "payload": {
            "id": mid,
            "job_id": job_id,
            "session_id": session_id,
            "title": title,
            "body": text,
            "role_id": role_id,
            "read": False,
            "push_mode": mode,
            "created_at": now.isoformat(),
        },
    }
    await notifier.broadcast(event)
    mark_notifier_activity()
    await append_run_log(
        job_id,
        status="pushed",
        message=title,
        detail={"message_id": mid, "session_id": session_id, "push_mode": mode},
    )
    return {
        "ok": True,
        "blocked": False,
        "message_id": mid,
        "session_id": session_id,
        "push_mode": mode,
    }
