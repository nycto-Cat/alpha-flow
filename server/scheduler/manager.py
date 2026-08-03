"""APScheduler manager with PostgreSQL SQLAlchemyJobStore (plan §5)."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import func, select

from server.config import Settings, get_settings
from server.log_manage import LOG_DIR
from server.scheduler.builtin_jobs import BUILTIN_SPECS, HANDLERS
from server.scheduler.dispatcher import run_scheduled_job
from server.scheduler.publish import append_run_log
from server.storage.db import get_session_factory
from server.storage.models import JobRunLog, ScheduledJob

logger = logging.getLogger("alphaflow.scheduler")

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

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


async def _reconcile_stale_running_jobs() -> None:
    """Clear last_status=running left by process restart or legacy bugs."""
    from sqlalchemy import update

    factory = get_session_factory()
    async with factory() as db:
        res = await db.execute(
            update(ScheduledJob)
            .where(ScheduledJob.last_status == "running")
            .values(
                last_status="error",
                last_error="进程重启，上次执行中断（启动对账）",
            )
        )
        await db.commit()
        if res.rowcount:
            logger.warning("startup reconcile: cleared %d stale running jobs", res.rowcount)


async def start_scheduler(
    settings: Settings | None = None,
    *,
    defer_resume: bool = False,
) -> AsyncIOScheduler | None:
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
    await _reconcile_stale_running_jobs()
    await ensure_builtins(settings)
    await reconcile_jobs(settings)
    if defer_resume:
        logger.info("APScheduler loaded (paused; resume deferred until API port is bound)")
    else:
        sched.resume()
        logger.info("APScheduler started tz=%s", settings.timezone)
    return sched


def resume_scheduler() -> None:
    """Resume deferred scheduler after FastAPI has bound its listen port."""
    sched = _scheduler
    if sched is None:
        return
    try:
        sched.resume()
        logger.info("APScheduler resumed tz=%s", sched.timezone)
    except Exception:  # noqa: BLE001
        logger.exception("scheduler resume failed")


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

    from server.scheduler.run_context import bind_loop, bind_run, new_run_id

    run_id = new_run_id()
    bind_run(job_id, run_id)
    try:
        bind_loop(asyncio.get_running_loop())
    except RuntimeError:
        pass

    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(ScheduledJob, job_id)
        if row is None:
            await append_run_log(
                job_id,
                status="error",
                message="job definition not found",
                run_id=run_id,
            )
            return {"ok": False, "error": "not found", "run_id": run_id}
        handler_name = row.handler
        prompt = row.prompt
        role_id = row.role_id
        enabled = row.enabled

    if not enabled:
        await append_run_log(
            job_id,
            status="skipped",
            message="job disabled",
            run_id=run_id,
        )
        return {"ok": False, "skipped": True, "job_id": job_id, "status": "skipped", "run_id": run_id}

    settings = get_settings()
    if settings.sched_yield_on_replay and handler_name != "auto_trade":
        from server.trading.replay_yield import YIELD_ON_REPLAY_HANDLERS, replay_is_running

        if handler_name in YIELD_ON_REPLAY_HANDLERS and await replay_is_running():
            msg = "skipped: signal replay running (SCHED_YIELD_ON_REPLAY)"
            logger.info("job %s %s", job_id, msg)
            await append_run_log(job_id, status="skipped", message=msg, run_id=run_id)
            return {
                "ok": False,
                "skipped": True,
                "job_id": job_id,
                "status": "skipped",
                "reason": msg,
                "run_id": run_id,
            }

    await append_run_log(
        job_id,
        status="running",
        message="执行中",
        detail={"run_id": run_id},
        run_id=run_id,
    )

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
        slim["run_id"] = run_id
        slim.setdefault("ok", True)
        if slim.get("skipped"):
            pass
        else:
            summary = str(slim.get("message") or slim.get("summary") or "ok")[:200]
            await append_run_log(
                job_id,
                status="ok",
                message=summary,
                detail={"run_id": run_id},
                run_id=run_id,
            )
        return jsonable_encoder(slim)
    except Exception as exc:  # noqa: BLE001
        logger.exception("job %s failed", job_id)
        await append_run_log(job_id, status="error", message=str(exc), run_id=run_id)
        return {"ok": False, "error": str(exc), "job_id": job_id, "run_id": run_id, "status": "error"}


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

        running_ids = [r.id for r in rows if r.last_status == "running"]
        progress_map: dict[str, dict[str, Any]] = {}
        if running_ids:
            for jid in running_ids:
                log_row = (
                    await db.execute(
                        select(JobRunLog)
                        .where(
                            JobRunLog.job_id == jid,
                            JobRunLog.status == "running",
                        )
                        .order_by(JobRunLog.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if log_row is None:
                    continue
                detail = log_row.detail or {}
                progress_map[jid] = {
                    "stage": detail.get("stage") or log_row.message,
                    "pct": detail.get("pct"),
                    "at": log_row.created_at.isoformat() if log_row.created_at else None,
                    "run_id": log_row.run_id or detail.get("run_id"),
                }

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
                **(
                    {"progress": progress_map[r.id]}
                    if r.last_status == "running" and r.id in progress_map
                    else {}
                ),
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
                "run_id": r.run_id,
                "status": r.status,
                "message": r.message,
                "detail": r.detail,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]


async def list_runs(job_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        grouped = (
            await db.execute(
                select(
                    JobRunLog.run_id,
                    func.min(JobRunLog.created_at).label("started_at"),
                    func.max(JobRunLog.created_at).label("finished_at"),
                    func.count().label("log_rows"),
                )
                .where(JobRunLog.job_id == job_id, JobRunLog.run_id.is_not(None))
                .group_by(JobRunLog.run_id)
                .order_by(func.min(JobRunLog.created_at).desc())
                .limit(limit)
            )
        ).all()

        items: list[dict[str, Any]] = []
        for g in grouped:
            run_id = g.run_id
            if not run_id:
                continue
            terminal_row = (
                await db.execute(
                    select(JobRunLog.status)
                    .where(
                        JobRunLog.job_id == job_id,
                        JobRunLog.run_id == run_id,
                        JobRunLog.status != "running",
                    )
                    .order_by(JobRunLog.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            terminal = terminal_row or "running"

            last_running = (
                await db.execute(
                    select(JobRunLog)
                    .where(
                        JobRunLog.job_id == job_id,
                        JobRunLog.run_id == run_id,
                        JobRunLog.status == "running",
                    )
                    .order_by(JobRunLog.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            last_stage: str | None = None
            pct: float | None = None
            if last_running is not None:
                detail = last_running.detail or {}
                last_stage = str(detail.get("stage") or last_running.message or "")
                raw_pct = detail.get("pct")
                pct = float(raw_pct) if raw_pct is not None else None

            items.append(
                {
                    "run_id": run_id,
                    "started_at": g.started_at.isoformat() if g.started_at else None,
                    "finished_at": g.finished_at.isoformat() if g.finished_at else None,
                    "terminal": terminal,
                    "last_stage": last_stage,
                    "pct": pct,
                    "log_rows": int(g.log_rows or 0),
                }
            )
        return items


def read_run_log_file(job_id: str, run_id: str, *, offset: int = 0) -> dict[str, Any]:
    if not _RUN_ID_RE.match(job_id) or not _RUN_ID_RE.match(run_id):
        raise ValueError("invalid job_id or run_id")
    path = LOG_DIR / "jobs" / job_id / f"{run_id}.log"
    if not path.is_file():
        return {"text": "", "next_offset": 0, "exists": False}
    with path.open("rb") as fh:
        fh.seek(max(0, offset))
        data = fh.read()
    text = data.decode("utf-8", errors="replace")
    next_offset = offset + len(data)
    return {"text": text, "next_offset": next_offset, "exists": True}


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
