"""Per-run context: run_id/job_id via contextvars + progress reporting."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

_current_job_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("af_job_id", default=None)
_current_run_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("af_run_id", default=None)
_main_loop: contextvars.ContextVar[asyncio.AbstractEventLoop | None] = contextvars.ContextVar(
    "af_main_loop", default=None
)

_last_progress_at: float = 0.0
PROGRESS_MIN_INTERVAL = 3.0  # 秒，节流避免 job_run_logs 膨胀


def new_run_id() -> str:
    return uuid4().hex[:12]


def bind_run(job_id: str, run_id: str) -> None:
    _current_job_id.set(job_id)
    _current_run_id.set(run_id)


def bind_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    _main_loop.set(loop)


def current_run() -> tuple[str | None, str | None]:
    return _current_job_id.get(), _current_run_id.get()


async def report_progress(
    stage: str,
    message: str = "",
    pct: float | None = None,
    *,
    force: bool = False,
) -> None:
    """Handler 内部埋点用：写一条 status='running' 的进度日志（节流）。

    pct 未知就传 None —— 缺失不置零，前端只显示 stage 不显示进度条。
    """
    global _last_progress_at
    job_id, run_id = current_run()
    if not job_id or not run_id:
        return
    now = time.monotonic()
    if not force and (now - _last_progress_at) < PROGRESS_MIN_INTERVAL:
        return
    _last_progress_at = now
    from server.scheduler.publish import append_run_log

    detail: dict[str, Any] = {"run_id": run_id, "stage": stage}
    if pct is not None:
        detail["pct"] = round(float(pct), 1)
    await append_run_log(
        job_id,
        status="running",
        message=(message or stage)[:100],
        detail=detail,
        run_id=run_id,
    )


def report_progress_sync(
    stage: str,
    message: str = "",
    pct: float | None = None,
    *,
    force: bool = False,
) -> None:
    """Best-effort progress from sync code (e.g. ThreadPoolExecutor workers)."""
    job_id, run_id = current_run()
    if not job_id or not run_id:
        return
    loop = _main_loop.get()
    if loop is None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
    try:
        fut = asyncio.run_coroutine_threadsafe(
            report_progress(stage, message, pct, force=force),
            loop,
        )
        fut.result(timeout=5)
    except Exception:  # noqa: BLE001
        logger.debug("report_progress_sync failed", exc_info=True)
