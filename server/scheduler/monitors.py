"""Monitor delayed-wake polling and lifecycle (P1-7)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.scheduler.monitor_checks import run_check
from server.scheduler.recovery import create_recovery_issue
from server.storage.db import get_session_factory
from server.storage.models import Monitor

logger = logging.getLogger("alphaflow.scheduler")

RECOVERY_WAKE_OWNER = "wake_owner"
RECOVERY_CREATE_ISSUE = "create_recovery_issue"
RECOVERY_ESCALATE = "escalate"


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def create_monitor(
    *,
    name: str,
    check_type: str,
    params: dict[str, Any] | None = None,
    check_interval_sec: int = 300,
    max_attempts: int = 24,
    timeout_at: datetime | None = None,
    recovery_policy: str = RECOVERY_CREATE_ISSUE,
    on_success_action: dict[str, Any] | None = None,
    created_by: str = "system",
    monitor_id: str | None = None,
    dedupe_key: str | None = None,
) -> dict[str, Any]:
    """Create monitor; skip if dedupe_key matches an active monitor with same params key."""
    params = dict(params or {})
    if dedupe_key:
        existing = await find_active_monitor(dedupe_key=dedupe_key)
        if existing:
            return existing

    mid = monitor_id or uuid4().hex
    if dedupe_key:
        params["_dedupe_key"] = dedupe_key

    factory = get_session_factory()
    async with factory() as db:
        db.add(
            Monitor(
                id=mid,
                name=name,
                check_type=check_type,
                params=params,
                next_check_at=_now(),
                check_interval_sec=int(check_interval_sec),
                attempts=0,
                max_attempts=int(max_attempts),
                timeout_at=timeout_at,
                recovery_policy=recovery_policy,
                status="active",
                on_success_action=dict(on_success_action or {}),
                last_result={},
                created_by=created_by,
            )
        )
        await db.commit()
    logger.info("monitor created id=%s type=%s name=%s", mid, check_type, name)
    return await get_monitor(mid) or {"id": mid}


async def find_active_monitor(*, dedupe_key: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(Monitor).where(Monitor.status == "active"))
        ).scalars().all()
        for row in rows:
            if (row.params or {}).get("_dedupe_key") == dedupe_key:
                return _monitor_dict(row)
    return None


async def get_monitor(monitor_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Monitor, monitor_id)
        return _monitor_dict(row) if row else None


async def list_monitors(*, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(Monitor).order_by(Monitor.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(Monitor.status == status)
        rows = (await db.execute(stmt)).scalars().all()
        return [_monitor_dict(r) for r in rows]


def _monitor_dict(row: Monitor) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "check_type": row.check_type,
        "params": row.params,
        "next_check_at": row.next_check_at.isoformat() if row.next_check_at else None,
        "check_interval_sec": row.check_interval_sec,
        "attempts": row.attempts,
        "max_attempts": row.max_attempts,
        "timeout_at": row.timeout_at.isoformat() if row.timeout_at else None,
        "recovery_policy": row.recovery_policy,
        "status": row.status,
        "on_success_action": row.on_success_action,
        "last_result": row.last_result,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def update_monitor_progress(monitor_id: str, patch: dict[str, Any]) -> None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Monitor, monitor_id)
        if row is None:
            return
        lr = dict(row.last_result or {})
        lr.update(patch)
        row.last_result = lr
        await db.commit()


async def _set_monitor_status(
    monitor_id: str,
    *,
    status: str,
    last_result: dict[str, Any] | None = None,
) -> None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Monitor, monitor_id)
        if row is None:
            return
        row.status = status
        if last_result is not None:
            row.last_result = last_result
        await db.commit()


async def _execute_on_success_action(action: dict[str, Any], monitor: Monitor) -> dict[str, Any]:
    action_type = str(action.get("type") or "run_job")
    if action_type == "run_job":
        job_id = str(action.get("job_id") or "")
        from server.scheduler.manager import execute_job

        extra = dict(action.get("kwargs") or {})
        extra["monitor_id"] = monitor.id
        extra["monitor_params"] = dict(monitor.params or {})
        return await execute_job(job_id, **extra)
    if action_type == "run_handler":
        handler_name = str(action.get("handler") or "")
        job_id = str(action.get("job_id") or f"monitor:{monitor.id}")
        from server.scheduler.builtin_jobs import HANDLERS

        handler = HANDLERS.get(handler_name)
        if handler is None:
            return {"ok": False, "error": f"unknown handler {handler_name}"}
        extra = dict(action.get("kwargs") or {})
        extra["monitor_id"] = monitor.id
        extra["monitor_params"] = dict(monitor.params or {})
        return await handler(job_id, **extra)
    return {"ok": False, "error": f"unknown action type {action_type}"}


async def _handle_monitor_failure(monitor: Monitor, result_msg: str) -> None:
    policy = monitor.recovery_policy or RECOVERY_CREATE_ISSUE
    if policy == RECOVERY_ESCALATE:
        from server.scheduler.recovery import escalate_issue

        issue_id = await create_recovery_issue(
            source_task=f"monitor:{monitor.id}",
            source_handler=monitor.check_type,
            error_summary=result_msg,
            suggested_action="Monitor 超时或达最大尝试次数，请人工介入",
            failure_class="unknown",
            escalated=True,
            meta={"monitor_id": monitor.id, "params": monitor.params},
        )
        await escalate_issue(
            issue_id,
            title=f"Monitor 失败：{monitor.name}",
            body=result_msg[:800],
        )
    elif policy == RECOVERY_WAKE_OWNER:
        logger.warning("monitor %s wake_owner (no-op hook): %s", monitor.id, result_msg)
    else:
        await create_recovery_issue(
            source_task=f"monitor:{monitor.id}",
            source_handler=monitor.check_type,
            error_summary=result_msg,
            suggested_action="检查数据源就绪条件或延长 timeout 后手动重试 monitor",
            failure_class="persistent",
            meta={"monitor_id": monitor.id, "params": monitor.params},
        )


async def tick_monitor(monitor_id: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Monitor, monitor_id)
        if row is None or row.status != "active":
            return {"skipped": True}
        monitor = row

    now = _now()
    if monitor.timeout_at and now >= monitor.timeout_at:
        await _set_monitor_status(
            monitor.id,
            status="expired",
            last_result={"reason": "timeout", "at": now.isoformat()},
        )
        await _handle_monitor_failure(monitor, f"monitor timeout at {monitor.timeout_at.isoformat()}")
        return {"status": "expired"}

    check = await run_check(monitor.check_type, dict(monitor.params or {}))
    lr = {"check": check.detail, "message": check.message, "at": now.isoformat()}

    if check.ok:
        await _set_monitor_status(monitor.id, status="done", last_result={**lr, "success": True})
        action_result: dict[str, Any] = {}
        if monitor.on_success_action:
            try:
                action_result = await _execute_on_success_action(
                    dict(monitor.on_success_action), monitor
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("monitor on_success_action failed %s", monitor.id)
                action_result = {"ok": False, "error": str(exc)}
        lr["action_result"] = action_result
        await update_monitor_progress(monitor.id, lr)
        logger.info("monitor %s done → action triggered", monitor.id)
        return {"status": "done", "action_result": action_result}

    # failed check — schedule retry
    attempts = int(monitor.attempts) + 1
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Monitor, monitor.id)
        if row is None:
            return {"skipped": True}
        row.attempts = attempts
        row.last_result = {**lr, "success": False, "attempts": attempts}
        if attempts >= int(monitor.max_attempts):
            row.status = "failed"
            await db.commit()
            await _handle_monitor_failure(row, check.message or "max attempts reached")
            return {"status": "failed", "attempts": attempts}
        row.next_check_at = now + timedelta(seconds=int(monitor.check_interval_sec))
        await db.commit()
    logger.info(
        "monitor %s check failed attempt=%s/%s next=%ss",
        monitor.id,
        attempts,
        monitor.max_attempts,
        monitor.check_interval_sec,
    )
    return {"status": "retry", "attempts": attempts}


async def poll_monitors() -> dict[str, Any]:
    """Scan active monitors due for check."""
    now = _now()
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(Monitor.id).where(
                    Monitor.status == "active",
                    Monitor.next_check_at <= now,
                )
            )
        ).scalars().all()

    results: list[dict[str, Any]] = []
    for mid in rows:
        try:
            results.append({"id": mid, **await tick_monitor(mid)})
        except Exception as exc:  # noqa: BLE001
            logger.exception("monitor tick failed %s", mid)
            results.append({"id": mid, "error": str(exc)})
    return {"checked": len(results), "results": results}


async def poll_scheduler_ticks() -> dict[str, Any]:
    """Monitor poll + job retry poll — single minute tick."""
    from server.scheduler.recovery import poll_scheduled_retries

    mon = await poll_monitors()
    retried = await poll_scheduled_retries()
    return {"monitors": mon, "job_retries": retried}
