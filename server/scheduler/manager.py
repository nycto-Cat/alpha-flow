"""APScheduler manager with PostgreSQL SQLAlchemyJobStore (plan §5)."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select

from server.config import Settings, get_settings
from server.scheduler.builtin_jobs import BUILTIN_SPECS, HANDLERS
from server.scheduler.dispatcher import run_scheduled_job
from server.scheduler.publish import append_run_log
from server.storage.db import get_session_factory
from server.storage.models import JobRunLog, ScheduledJob

logger = logging.getLogger("alphaflow.scheduler")

_scheduler: AsyncIOScheduler | None = None


def sync_database_url(settings: Settings | None = None) -> str:
    """Convert asyncpg URL to psycopg sync URL for APScheduler jobstore."""
    settings = settings or get_settings()
    url = settings.database_url
    if not url:
        raise RuntimeError("ALPHAFLOW_DATABASE_URL is not configured")
    return (
        url.replace("postgresql+asyncpg://", "postgresql+psycopg://")
        .replace("postgres+asyncpg://", "postgresql+psycopg://")
    )


def parse_cron(expr: str, timezone: str) -> CronTrigger:
    """Parse 5-field cron: min hour day month day_of_week."""
    parts = expr.strip().split()
    if len(parts) != 5:
        raise ValueError(f"cron must have 5 fields, got: {expr}")
    minute, hour, day, month, day_of_week = parts
    return CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=day_of_week,
        timezone=ZoneInfo(timezone),
    )


def get_scheduler() -> AsyncIOScheduler | None:
    return _scheduler


async def start_scheduler(settings: Settings | None = None) -> AsyncIOScheduler | None:
    global _scheduler
    settings = settings or get_settings()
    if not settings.scheduler_enabled:
        logger.info("scheduler disabled via ALPHAFLOW_SCHEDULER_ENABLED")
        return None
    if _scheduler is not None and _scheduler.running:
        return _scheduler

    jobstores = {
        "default": SQLAlchemyJobStore(url=sync_database_url(settings), tablename="apscheduler_jobs")
    }
    sched = AsyncIOScheduler(
        jobstores=jobstores,
        timezone=ZoneInfo(settings.timezone),
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 60},
    )
    # Start paused so missed jobs don't block FastAPI lifespan / health port bind
    sched.start(paused=True)
    _scheduler = sched
    await ensure_builtins(settings)
    await reconcile_jobs(settings)
    sched.resume()
    sched.add_job(
        _monitor_poll_tick,
        trigger=IntervalTrigger(minutes=1),
        id="alphaflow_monitor_poll",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    logger.info("APScheduler started tz=%s", settings.timezone)
    return sched


async def _monitor_poll_tick() -> None:
    try:
        from server.scheduler.monitors import poll_scheduler_ticks

        await poll_scheduler_ticks()
    except Exception:  # noqa: BLE001
        logger.exception("monitor/retry poll tick failed")


async def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:  # noqa: BLE001
            logger.exception("scheduler shutdown error")
        _scheduler = None


async def ensure_builtins(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    factory = get_session_factory()
    async with factory() as db:
        for spec in BUILTIN_SPECS:
            push_mode = str(spec.get("push_mode") or "job_session")
            row = await db.get(ScheduledJob, spec["id"])
            if row is None:
                db.add(
                    ScheduledJob(
                        id=spec["id"],
                        name=spec["name"],
                        cron=spec["cron"],
                        role_id=spec["role_id"],
                        prompt=spec["prompt"],
                        handler=spec["handler"],
                        enabled=True,
                        builtin=True,
                        push_mode=push_mode,
                        meta={},
                    )
                )
            else:
                # keep user enabled + push_mode; refresh cron/name/prompt from spec if builtin
                row.name = spec["name"]
                row.cron = spec["cron"]
                row.prompt = spec["prompt"]
                row.handler = spec["handler"]
                row.role_id = spec["role_id"]
                row.builtin = True
                # Only fill push_mode if missing/empty (do not clobber user edits)
                if not getattr(row, "push_mode", None):
                    row.push_mode = push_mode
        await db.commit()


async def reconcile_jobs(settings: Settings | None = None) -> None:
    """Sync scheduled_jobs ↔ APScheduler jobstore (restart-safe)."""
    settings = settings or get_settings()
    sched = get_scheduler()
    if sched is None:
        return
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(ScheduledJob))).scalars().all()
        defs = list(rows)

    existing_ids = {j.id for j in sched.get_jobs()}
    wanted_enabled = {r.id for r in defs if r.enabled}

    for row in defs:
        if row.enabled:
            _upsert_aps_job(sched, row, settings.timezone)
        elif row.id in existing_ids:
            try:
                sched.remove_job(row.id)
            except Exception:  # noqa: BLE001
                pass

    # Remove orphan APScheduler jobs not in our registry
    for jid in list(existing_ids):
        if jid not in wanted_enabled and not any(r.id == jid for r in defs):
            try:
                sched.remove_job(jid)
            except Exception:  # noqa: BLE001
                pass


def _upsert_aps_job(sched: AsyncIOScheduler, row: ScheduledJob, timezone: str) -> None:
    trigger = parse_cron(row.cron, timezone)
    try:
        sched.add_job(
            run_scheduled_job,
            trigger=trigger,
            id=row.id,
            name=row.name,
            args=[row.id],
            replace_existing=True,
        )
    except Exception:  # noqa: BLE001
        logger.exception("failed to schedule job %s", row.id)


async def execute_job(job_id: str, **kwargs: Any) -> dict[str, Any]:
    from fastapi.encoders import jsonable_encoder

    recovery_retry = bool(kwargs.pop("_recovery_retry", False))
    recovery_state: dict[str, Any] = dict(kwargs.pop("_recovery_state", None) or {})
    attempt = int(recovery_state.get("attempt") or 1) if recovery_retry else 1

    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(ScheduledJob, job_id)
        if row is None:
            await append_run_log(job_id, status="error", message="job definition not found", attempt=attempt)
            return {"ok": False, "error": "not found"}
        handler_name = row.handler
        prompt = row.prompt
        role_id = row.role_id
        enabled = row.enabled

    if not enabled and not recovery_retry:
        await append_run_log(job_id, status="skipped", message="job disabled", attempt=attempt)
        return {"ok": False, "skipped": True, "job_id": job_id, "status": "skipped"}

    settings = get_settings()
    if settings.sched_yield_on_replay and handler_name != "auto_trade":
        from server.trading.replay_yield import YIELD_ON_REPLAY_HANDLERS, replay_is_running

        if handler_name in YIELD_ON_REPLAY_HANDLERS and await replay_is_running():
            msg = "skipped: signal replay running (SCHED_YIELD_ON_REPLAY)"
            logger.info("job %s %s", job_id, msg)
            await append_run_log(job_id, status="skipped", message=msg, attempt=attempt)
            return {"ok": False, "skipped": True, "job_id": job_id, "status": "skipped", "reason": msg}

    await append_run_log(job_id, status="running", message="手动/调度触发执行中", attempt=attempt)

    handler = HANDLERS.get(handler_name) or HANDLERS["custom"]
    try:
        result = await handler(job_id, prompt=prompt, role_id=role_id, **kwargs)
        if not isinstance(result, dict):
            result = {"ok": True, "result": result}
        slim = {
            k: v
            for k, v in result.items()
            if k not in ("details", "trades", "equity", "benchmark_equity", "result")
        }
        slim["job_id"] = job_id
        slim.setdefault("ok", True)

        if result.get("skipped"):
            from server.scheduler.recovery import clear_job_recovery

            await clear_job_recovery(job_id)
            return jsonable_encoder(slim)

        if result.get("ok") is False or result.get("error"):
            err_msg = str(result.get("error") or result.get("message") or "job failed")
            from server.scheduler.recovery import clear_job_recovery, process_job_failure

            recovery_out = await process_job_failure(
                job_id,
                handler_name,
                err_msg,
            )
            slim["recovery"] = recovery_out
            await append_run_log(
                job_id,
                status="error",
                message=err_msg[:4000],
                detail={**slim, "recovery": recovery_out},
                attempt=attempt,
                failure_class=recovery_out.get("failure_class"),
                scheduled_retry_at=(
                    datetime.fromisoformat(recovery_out["scheduled_retry_at"].replace("Z", "+00:00"))
                    if recovery_out.get("scheduled_retry_at")
                    else None
                ),
            )
            return jsonable_encoder(slim)

        from server.scheduler.recovery import clear_job_recovery

        await clear_job_recovery(job_id)
        return jsonable_encoder(slim)
    except Exception as exc:  # noqa: BLE001
        logger.exception("job %s failed", job_id)
        from server.scheduler.recovery import process_job_failure

        recovery_out = await process_job_failure(job_id, handler_name, str(exc), exc=exc)
        await append_run_log(
            job_id,
            status="error",
            message=str(exc),
            detail={"recovery": recovery_out},
            attempt=attempt,
            failure_class=recovery_out.get("failure_class"),
            scheduled_retry_at=(
                datetime.fromisoformat(recovery_out["scheduled_retry_at"].replace("Z", "+00:00"))
                if recovery_out.get("scheduled_retry_at")
                else None
            ),
        )
        return {"ok": False, "error": str(exc), "job_id": job_id, "status": "error", "recovery": recovery_out}


async def list_jobs() -> list[dict[str, Any]]:
    settings = get_settings()
    sched = get_scheduler()
    next_map: dict[str, str | None] = {}
    if sched is not None:
        for j in sched.get_jobs():
            nxt = j.next_run_time
            next_map[j.id] = nxt.isoformat() if nxt else None

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(ScheduledJob).order_by(ScheduledJob.builtin.desc(), ScheduledJob.name))
        ).scalars().all()
        return [
            {
                "id": r.id,
                "name": r.name,
                "cron": r.cron,
                "role_id": r.role_id,
                "prompt": r.prompt,
                "handler": r.handler,
                "enabled": r.enabled,
                "builtin": r.builtin,
                "push_mode": getattr(r, "push_mode", None) or "job_session",
                "last_status": r.last_status,
                "last_run_at": r.last_run_at.isoformat() if r.last_run_at else None,
                "last_error": r.last_error,
                "next_run_at": next_map.get(r.id),
                "timezone": settings.timezone,
            }
            for r in rows
        ]


async def create_job(
    *,
    name: str,
    cron: str,
    role_id: str,
    prompt: str,
    enabled: bool = True,
    job_id: str | None = None,
    handler: str = "custom",
    push_mode: str = "job_session",
) -> dict[str, Any]:
    from server.scheduler.publish import normalize_push_mode

    settings = get_settings()
    parse_cron(cron, settings.timezone)  # validate
    mode = normalize_push_mode(push_mode)
    jid = job_id or f"custom_{uuid4().hex[:12]}"
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            ScheduledJob(
                id=jid,
                name=name,
                cron=cron,
                role_id=role_id or "strategy_manager",
                prompt=prompt or "",
                handler=handler,
                enabled=enabled,
                builtin=False,
                push_mode=mode,
            )
        )
        await db.commit()
    if enabled and get_scheduler() is not None:
        await reconcile_jobs(settings)
    items = await list_jobs()
    return next(i for i in items if i["id"] == jid)


async def update_job(
    job_id: str,
    *,
    name: str | None = None,
    cron: str | None = None,
    role_id: str | None = None,
    prompt: str | None = None,
    push_mode: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    from server.scheduler.publish import normalize_push_mode

    settings = get_settings()
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(ScheduledJob, job_id)
        if row is None:
            return None
        if name is not None:
            row.name = name.strip() or row.name
        if cron is not None:
            parse_cron(cron, settings.timezone)
            row.cron = cron
        if role_id is not None:
            row.role_id = role_id
        if prompt is not None:
            row.prompt = prompt
        if push_mode is not None:
            row.push_mode = normalize_push_mode(push_mode)
        if enabled is not None:
            row.enabled = enabled
        await db.commit()
    await reconcile_jobs(settings)
    items = await list_jobs()
    return next((i for i in items if i["id"] == job_id), None)


async def set_enabled(job_id: str, enabled: bool) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(ScheduledJob, job_id)
        if row is None:
            return None
        row.enabled = enabled
        await db.commit()
    await reconcile_jobs()
    items = await list_jobs()
    return next((i for i in items if i["id"] == job_id), None)


async def delete_job(job_id: str) -> bool:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(ScheduledJob, job_id)
        if row is None:
            return False
        if row.builtin:
            raise ValueError("cannot delete builtin job; disable instead")
        await db.delete(row)
        await db.commit()
    sched = get_scheduler()
    if sched is not None:
        try:
            sched.remove_job(job_id)
        except Exception:  # noqa: BLE001
            pass
    return True


async def list_logs(job_id: str | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(JobRunLog).order_by(JobRunLog.created_at.desc()).limit(limit)
        if job_id:
            stmt = stmt.where(JobRunLog.job_id == job_id)
        rows = (await db.execute(stmt)).scalars().all()
        return [
            {
                "id": r.id,
                "job_id": r.job_id,
                "status": r.status,
                "message": r.message,
                "detail": r.detail,
                "attempt": getattr(r, "attempt", 1),
                "failure_class": getattr(r, "failure_class", None),
                "scheduled_retry_at": (
                    r.scheduled_retry_at.isoformat() if getattr(r, "scheduled_retry_at", None) else None
                ),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]


async def scheduler_status() -> dict[str, Any]:
    settings = get_settings()
    sched = get_scheduler()
    jobs = sched.get_jobs() if sched else []
    return {
        "enabled": settings.scheduler_enabled,
        "running": bool(sched and sched.running),
        "timezone": settings.timezone,
        "apscheduler_jobs": len(jobs),
        "job_ids": [j.id for j in jobs],
    }
