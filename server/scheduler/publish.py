"""Job output → risk gate → session + proactive message + WS push."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from server.core.guardrails import GateResult, check_banned_phrases, check_evidence_chain, check_numbers
from server.core.stream import new_session_id
from server.core.tools import ToolResult
from server.plugins.notifier import notifier
from server.plugins.notifier_plugin import mark_notifier_activity
from server.services.sessions import add_message, ensure_session, update_summary
from server.storage.db import get_session_factory
from server.storage.models import JobRunLog, ProactiveMessage, ScheduledJob

logger = logging.getLogger("alphaflow.scheduler")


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
            )
        )
        job = await db.get(ScheduledJob, job_id)
        if job is not None:
            job.last_status = status
            job.last_run_at = datetime.now(timezone.utc)
            job.last_error = None if status in ("ok", "pushed", "skipped") else message[:2000]
        await db.commit()


async def publish_proactive(
    *,
    job_id: str,
    title: str,
    body: str,
    role_id: str = "strategy_manager",
    tool_results: list[ToolResult] | None = None,
    evidence_card_ids: list[str] | None = None,
    create_session: bool = True,
) -> dict[str, Any]:
    """Risk-gate then create session + proactive_messages + WS broadcast."""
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
        # Persist blocked record for audit (not shown as unread push)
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
    session_id = None
    if create_session:
        session_id = new_session_id()
        await ensure_session(session_id, title=title[:80])
        await add_message(
            session_id,
            role="assistant",
            content=text,
            agent_role=role_id,
        )
        await update_summary(session_id, text[:240])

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
            "created_at": now.isoformat(),
        },
    }
    await notifier.broadcast(event)
    mark_notifier_activity()
    await append_run_log(job_id, status="pushed", message=title, detail={"message_id": mid})
    return {"ok": True, "blocked": False, "message_id": mid, "session_id": session_id}
