"""Monitors + recovery issues API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.scheduler import manager as sched_mgr
from server.scheduler.monitors import create_monitor, get_monitor, list_monitors
from server.scheduler.recovery import list_recovery_issues, mark_recovery_done

router = APIRouter(tags=["monitors"])


class MonitorCreateBody(BaseModel):
    name: str = Field(min_length=1)
    check_type: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    check_interval_sec: int = Field(default=300, ge=30, le=3600)
    max_attempts: int = Field(default=24, ge=1, le=200)
    recovery_policy: str = "create_recovery_issue"
    on_success_action: dict[str, Any] = Field(default_factory=dict)
    dedupe_key: str | None = None


@router.get("/api/monitors")
async def api_list_monitors(status: str | None = None, limit: int = 100) -> dict[str, Any]:
    items = await list_monitors(status=status, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/api/monitors/{monitor_id}")
async def api_get_monitor(monitor_id: str) -> dict[str, Any]:
    row = await get_monitor(monitor_id)
    if row is None:
        raise HTTPException(404, "monitor not found")
    return row


@router.post("/api/monitors")
async def api_create_monitor(body: MonitorCreateBody) -> dict[str, Any]:
    return await create_monitor(
        name=body.name,
        check_type=body.check_type,
        params=body.params,
        check_interval_sec=body.check_interval_sec,
        max_attempts=body.max_attempts,
        recovery_policy=body.recovery_policy,
        on_success_action=body.on_success_action,
        dedupe_key=body.dedupe_key,
        created_by="api",
    )


@router.get("/api/recovery-issues")
async def api_list_recovery_issues(status: str = "open", limit: int = 50) -> dict[str, Any]:
    items = await list_recovery_issues(status=status if status != "all" else None, limit=limit)
    return {"items": items, "count": len(items)}


@router.post("/api/recovery-issues/{issue_id}/done")
async def api_recovery_done(issue_id: str) -> dict[str, Any]:
    row = await mark_recovery_done(issue_id)
    if row is None:
        raise HTTPException(404, "issue not found")
    return row


@router.post("/api/recovery-issues/{issue_id}/retry")
async def api_recovery_retry(issue_id: str) -> dict[str, Any]:
    from server.storage.db import get_session_factory
    from server.storage.models import RecoveryIssue

    factory = get_session_factory()
    async with factory() as db:
        issue = await db.get(RecoveryIssue, issue_id)
        if issue is None:
            raise HTTPException(404, "issue not found")
        task = issue.source_task
        if task.startswith("monitor:"):
            from server.scheduler.monitors import tick_monitor

            mid = task.split(":", 1)[1]
            return await tick_monitor(mid)
        result = await sched_mgr.execute_job(task)
        return {"ok": True, "result": result}
