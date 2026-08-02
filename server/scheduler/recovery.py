"""Job failure classification and three-way recovery (P1-6)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.storage.db import get_session_factory
from server.storage.models import RecoveryIssue, ScheduledJob

logger = logging.getLogger("alphaflow.scheduler")

FAILURE_TRANSIENT = "transient"
FAILURE_PERSISTENT = "persistent"
FAILURE_UNKNOWN = "unknown"

RETRY_DELAYS_SEC = (60, 300, 900)  # 1m / 5m / 15m
MAX_TRANSIENT_RETRIES = 3

_TRANSIENT_HINTS = (
    "timeout",
    "timed out",
    "connection reset",
    "connection refused",
    "connect error",
    "connectionerror",
    "readtimeout",
    "remotedisconnected",
    "502",
    "503",
    "504",
    "500",
    "httperror",
    "network",
    "断连",
    "超时",
)

_PERSISTENT_HINTS = (
    "validation",
    "parse error",
    "parse_error",
    "invalid",
    "schema",
    "参数",
    "checksum",
    "coverage below",
    "valueerror",
    "keyerror",
    "数据校验",
    "解析失败",
)


def classify_failure(exc: BaseException | None = None, message: str = "") -> str:
    text = f"{type(exc).__name__ if exc else ''}: {exc or ''} {message}".lower()
    if any(h in text for h in _TRANSIENT_HINTS):
        return FAILURE_TRANSIENT
    if any(h in text for h in _PERSISTENT_HINTS):
        return FAILURE_PERSISTENT
    return FAILURE_UNKNOWN


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def create_recovery_issue(
    *,
    source_task: str,
    error_summary: str,
    suggested_action: str = "",
    failure_class: str = FAILURE_UNKNOWN,
    source_handler: str | None = None,
    escalated: bool = False,
    meta: dict[str, Any] | None = None,
) -> str:
    rid = uuid4().hex
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            RecoveryIssue(
                id=rid,
                source_task=source_task,
                source_handler=source_handler,
                error_summary=error_summary[:4000],
                suggested_action=suggested_action[:2000],
                status="open",
                failure_class=failure_class,
                escalated=bool(escalated),
                meta=dict(meta or {}),
            )
        )
        await db.commit()
    logger.warning(
        "recovery_issue created task=%s class=%s escalated=%s",
        source_task,
        failure_class,
        escalated,
    )
    return rid


async def escalate_issue(issue_id: str, *, title: str, body: str) -> None:
    from server.plugins.notifier import mark_notifier_activity, notifier

    await notifier.broadcast(
        {
            "type": "recovery_escalation",
            "issue_id": issue_id,
            "title": title,
            "body": body,
        }
    )
    mark_notifier_activity()


async def list_recovery_issues(
    *,
    status: str | None = "open",
    limit: int = 50,
) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(RecoveryIssue).order_by(RecoveryIssue.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(RecoveryIssue.status == status)
        rows = (await db.execute(stmt)).scalars().all()
        return [
            {
                "id": r.id,
                "source_task": r.source_task,
                "source_handler": r.source_handler,
                "error_summary": r.error_summary,
                "suggested_action": r.suggested_action,
                "status": r.status,
                "failure_class": r.failure_class,
                "escalated": r.escalated,
                "meta": r.meta,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
            }
            for r in rows
        ]


async def mark_recovery_done(issue_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(RecoveryIssue, issue_id)
        if row is None:
            return None
        row.status = "done"
        row.resolved_at = _now()
        await db.commit()
        return {"id": row.id, "status": row.status}


async def _load_job_recovery(job_id: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        job = await db.get(ScheduledJob, job_id)
        if job is None:
            return {}
        meta = dict(job.meta or {})
        return dict(meta.get("recovery") or {})


async def _save_job_recovery(job_id: str, recovery: dict[str, Any] | None) -> None:
    factory = get_session_factory()
    async with factory() as db:
        job = await db.get(ScheduledJob, job_id)
        if job is None:
            return
        meta = dict(job.meta or {})
        if recovery:
            meta["recovery"] = recovery
        else:
            meta.pop("recovery", None)
        job.meta = meta
        await db.commit()


async def clear_job_recovery(job_id: str) -> None:
    await _save_job_recovery(job_id, None)


async def process_job_failure(
    job_id: str,
    handler_name: str,
    error_message: str,
    *,
    exc: BaseException | None = None,
) -> dict[str, Any]:
    """Route cron failure through transient retry / recovery_issue / escalate."""
    failure_class = classify_failure(exc, error_message)
    recovery = await _load_job_recovery(job_id)
    attempt = int(recovery.get("attempt") or 0) + 1

    if failure_class == FAILURE_PERSISTENT:
        issue_id = await create_recovery_issue(
            source_task=job_id,
            source_handler=handler_name,
            error_summary=error_message,
            suggested_action="检查数据源/参数配置后手动重试或修复数据",
            failure_class=failure_class,
            meta={"attempt": attempt},
        )
        await clear_job_recovery(job_id)
        return {"action": "recovery_issue", "issue_id": issue_id, "failure_class": failure_class}

    transient_attempts = int(recovery.get("transient_attempts") or 0) + 1
    if failure_class == FAILURE_TRANSIENT and transient_attempts <= MAX_TRANSIENT_RETRIES:
        delay = RETRY_DELAYS_SEC[min(transient_attempts - 1, len(RETRY_DELAYS_SEC) - 1)]
        retry_at = _now() + timedelta(seconds=delay)
        await _save_job_recovery(
            job_id,
            {
                "attempt": attempt,
                "transient_attempts": transient_attempts,
                "failure_class": failure_class,
                "scheduled_retry_at": retry_at.isoformat(),
                "last_error": error_message[:2000],
                "handler": handler_name,
            },
        )
        logger.info(
            "job %s transient failure attempt=%s retry_at=%s",
            job_id,
            transient_attempts,
            retry_at.isoformat(),
        )
        return {
            "action": "scheduled_retry",
            "failure_class": failure_class,
            "transient_attempts": transient_attempts,
            "scheduled_retry_at": retry_at.isoformat(),
        }

    # unknown or exhausted transient retries → escalate
    issue_id = await create_recovery_issue(
        source_task=job_id,
        source_handler=handler_name,
        error_summary=error_message,
        suggested_action="连续失败或未知错误：请检查日志并在恢复中心手动重试",
        failure_class=failure_class if failure_class != FAILURE_TRANSIENT else FAILURE_UNKNOWN,
        escalated=True,
        meta={"attempt": attempt, "transient_attempts": transient_attempts},
    )
    await escalate_issue(
        issue_id,
        title=f"任务失败告警：{job_id}",
        body=f"【{handler_name}】{error_message[:500]}",
    )
    await clear_job_recovery(job_id)
    return {"action": "escalate", "issue_id": issue_id, "failure_class": failure_class}


async def poll_scheduled_retries() -> list[str]:
    """Return job_ids that were retried this tick."""
    retried: list[str] = []
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(ScheduledJob))).scalars().all()
        due: list[tuple[str, dict[str, Any]]] = []
        now = _now()
        for job in rows:
            rec = dict((job.meta or {}).get("recovery") or {})
            raw = rec.get("scheduled_retry_at")
            if not raw:
                continue
            try:
                retry_at = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except ValueError:
                continue
            if retry_at <= now:
                due.append((job.id, rec))

    for job_id, rec in due:
        from server.scheduler.manager import execute_job

        logger.info("auto-retry job %s (transient attempt=%s)", job_id, rec.get("transient_attempts"))
        await execute_job(job_id, _recovery_retry=True, _recovery_state=rec)
        retried.append(job_id)
    return retried
