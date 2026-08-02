"""Jobs + proactive messages API (M5)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from server.memory import cards as cards_mem
from server.memory import working
from server.plugins.notifier import notifier
from server.scheduler import manager as sched_mgr
from server.storage.db import get_session_factory
from server.storage.models import AnalysisCard, DataSourceStatus, ProactiveMessage, ScheduledJob

router = APIRouter(tags=["jobs"])


class JobCreateBody(BaseModel):
    name: str = Field(min_length=1)
    cron: str = Field(min_length=1)
    role_id: str = "strategy_manager"
    prompt: str = ""
    enabled: bool = True
    push_mode: str = "job_session"


class JobEnableBody(BaseModel):
    enabled: bool


class JobUpdateBody(BaseModel):
    name: str | None = None
    cron: str | None = None
    role_id: str | None = None
    prompt: str | None = None
    push_mode: str | None = None
    enabled: bool | None = None


@router.get("/api/jobs")
async def api_list_jobs() -> dict[str, Any]:
    items = await sched_mgr.list_jobs()
    status = await sched_mgr.scheduler_status()
    return {"items": items, "count": len(items), "scheduler": status}


@router.get("/api/job-logs")
async def api_all_logs(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    items = await sched_mgr.list_logs(None, limit=limit)
    return {"items": items, "count": len(items)}


@router.post("/api/jobs")
async def api_create_job(body: JobCreateBody) -> dict[str, Any]:
    try:
        item = await sched_mgr.create_job(
            name=body.name,
            cron=body.cron,
            role_id=body.role_id,
            prompt=body.prompt,
            enabled=body.enabled,
            push_mode=body.push_mode,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return item


@router.patch("/api/jobs/{job_id}")
async def api_update_job(job_id: str, body: JobUpdateBody) -> dict[str, Any]:
    try:
        item = await sched_mgr.update_job(
            job_id,
            name=body.name,
            cron=body.cron,
            role_id=body.role_id,
            prompt=body.prompt,
            push_mode=body.push_mode,
            enabled=body.enabled,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if item is None:
        raise HTTPException(404, "job not found")
    return item


@router.post("/api/jobs/{job_id}/enable")
async def api_enable_job(job_id: str, body: JobEnableBody) -> dict[str, Any]:
    item = await sched_mgr.set_enabled(job_id, body.enabled)
    if item is None:
        raise HTTPException(404, "job not found")
    return item


@router.post("/api/jobs/{job_id}/run")
async def api_run_job(
    job_id: str,
    review_again: bool = Query(
        False,
        description="透传 handler：卡片回检时强制重写全部非演示卡的 review_result",
    ),
) -> dict[str, Any]:
    try:
        result = await sched_mgr.execute_job(job_id, review_again=review_again)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"任务执行失败：{exc}") from exc
    if not isinstance(result, dict):
        return {"ok": True, "job_id": job_id, "result": result}
    return result


@router.delete("/api/jobs/{job_id}")
async def api_delete_job(job_id: str) -> dict[str, Any]:
    try:
        ok = await sched_mgr.delete_job(job_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not ok:
        raise HTTPException(404, "job not found")
    return {"ok": True}


@router.get("/api/jobs/{job_id}/logs")
async def api_job_logs(
    job_id: str,
    limit: int = Query(50, ge=1, le=200),
    run_id: str | None = Query(None),
) -> dict[str, Any]:
    items = await sched_mgr.list_logs(job_id, limit=limit)
    if run_id:
        items = [i for i in items if i.get("run_id") == run_id]
    return {"items": items, "count": len(items)}


@router.get("/api/jobs/{job_id}/runs")
async def api_job_runs(job_id: str) -> dict[str, Any]:
    items = await sched_mgr.list_runs(job_id)
    return {"items": items, "count": len(items)}


@router.get("/api/jobs/{job_id}/runs/{run_id}/log")
async def api_job_run_log_file(
    job_id: str,
    run_id: str,
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    try:
        return sched_mgr.read_run_log_file(job_id, run_id, offset=offset)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/proactive")
async def api_proactive(
    today: bool = True,
    include_blocked: bool = False,
    include_read: bool = False,
    limit: int = Query(40, ge=1, le=200),
) -> dict[str, Any]:
    """List proactive messages. Default: unread only; pass include_read=true for history."""
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(ProactiveMessage).order_by(ProactiveMessage.created_at.desc()).limit(limit)
        if not include_blocked:
            stmt = stmt.where(ProactiveMessage.blocked.is_(False))
        if not include_read:
            stmt = stmt.where(ProactiveMessage.read.is_(False))
        if today:
            start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            rows = (await db.execute(stmt)).scalars().all()
            items = []
            for r in rows:
                if today and r.created_at and r.created_at < start:
                    age_h = (datetime.now(timezone.utc) - r.created_at).total_seconds() / 3600
                    if age_h > 24:
                        continue
                items.append(_msg_dict(r))
        else:
            rows = (await db.execute(stmt)).scalars().all()
            items = [_msg_dict(r) for r in rows]
    return {"items": items, "count": len(items), "include_read": include_read}


@router.post("/api/proactive/read_all")
async def api_proactive_read_all() -> dict[str, Any]:
    """Mark all unread (non-blocked) proactive messages as read for the current user."""
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(ProactiveMessage).where(
                    ProactiveMessage.read.is_(False),
                    ProactiveMessage.blocked.is_(False),
                )
            )
        ).scalars().all()
        count = 0
        for r in rows:
            r.read = True
            count += 1
        await db.commit()
    return {"ok": True, "marked": count}


@router.post("/api/proactive/{mid}/read")
async def api_proactive_read(mid: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(ProactiveMessage, mid)
        if row is None:
            raise HTTPException(404, "not found")
        row.read = True
        await db.commit()
        return _msg_dict(row)


@router.get("/api/dashboard/summary")
async def api_dashboard_summary() -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        running = (
            await db.execute(
                select(func.count()).select_from(ScheduledJob).where(ScheduledJob.enabled.is_(True))
            )
        ).scalar_one()
        pending_cards = (
            await db.execute(
                select(func.count())
                .select_from(AnalysisCard)
                .where(AnalysisCard.review_result.is_(None))
            )
        ).scalar_one()
        unread = (
            await db.execute(
                select(func.count())
                .select_from(ProactiveMessage)
                .where(
                    ProactiveMessage.read.is_(False),
                    ProactiveMessage.blocked.is_(False),
                )
            )
        ).scalar_one()
        sources = (await db.execute(select(DataSourceStatus))).scalars().all()

    wl = await working.list_watchlist()
    growth = await cards_mem.list_growth()
    growth_preview = [
        g
        for g in growth
        if g.get("group") == "real"
        and g.get("dimension", "cards") in (None, "cards")
        and not str(g.get("role_id") or "").startswith("__")
    ][:3]
    brief = None
    async with factory() as db:
        brief_row = (
            await db.execute(
                select(ProactiveMessage)
                .where(
                    ProactiveMessage.title.contains("开盘前"),
                    ProactiveMessage.blocked.is_(False),
                )
                .order_by(ProactiveMessage.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if brief_row:
            brief = _msg_dict(brief_row)

    return {
        "brief": brief,
        "watchlist_count": len(wl),
        "pending_card_reviews": int(pending_cards or 0),
        "enabled_jobs": int(running or 0),
        "unread_proactive": int(unread or 0),
        "freshness": [
            {
                "source": s.source,
                "category": s.category,
                "status": s.status,
                "last_data_asof": s.last_data_asof.isoformat() if s.last_data_asof else None,
                "threshold_min": s.threshold_min,
            }
            for s in sources
        ],
        "growth_preview": growth_preview,
        "scheduler": await sched_mgr.scheduler_status(),
    }


@router.websocket("/ws/notify")
async def ws_notify(websocket: WebSocket) -> None:
    await notifier.connect(websocket)
    try:
        while True:
            msg = await websocket.receive_text()
            if msg in ("ping", '{"type":"ping"}'):
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        await notifier.disconnect(websocket)
    except Exception:  # noqa: BLE001
        await notifier.disconnect(websocket)


def _msg_dict(r: ProactiveMessage) -> dict[str, Any]:
    return {
        "id": r.id,
        "job_id": r.job_id,
        "session_id": r.session_id,
        "title": r.title,
        "body": r.body,
        "role_id": r.role_id,
        "read": r.read,
        "blocked": r.blocked,
        "block_reason": r.block_reason,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }
