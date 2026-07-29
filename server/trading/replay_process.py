"""Signal replay subprocess launcher (process isolation from API worker)."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from server.config import ROOT_DIR
from server.storage.db import get_session_factory
from server.storage.models import SignalReplayRun

logger = logging.getLogger(__name__)

_JOB_DIR = ROOT_DIR / "data" / "replay_jobs"
_SCRIPT = ROOT_DIR / "scripts" / "run_signal_replay.py"
_active: dict[str, subprocess.Popen[Any]] = {}


def _job_params_path(run_id: str) -> Path:
    return _JOB_DIR / f"{run_id}.json"


def active_replay_count() -> int:
    _reap_finished()
    return len(_active)


def _reap_finished() -> None:
    dead = [rid for rid, proc in _active.items() if proc.poll() is not None]
    for rid in dead:
        _active.pop(rid, None)
        params_path = _job_params_path(rid)
        if params_path.exists():
            try:
                params_path.unlink()
            except OSError:
                pass


async def count_db_running_replays() -> int:
    factory = get_session_factory()
    async with factory() as db:
        n = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(SignalReplayRun)
                    .where(SignalReplayRun.status == "running")
                )
            ).scalar()
            or 0
        )
    return n


async def can_start_replay() -> bool:
    from server.config import get_settings

    settings = get_settings()
    _reap_finished()
    max_workers = max(1, int(settings.replay_max_workers))
    if len(_active) >= max_workers:
        return False
    db_running = await count_db_running_replays()
    return db_running < max_workers


async def mark_interrupted_runs() -> int:
    """On API startup: stale running rows → interrupted."""
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(SignalReplayRun).where(SignalReplayRun.status == "running"))
        ).scalars().all()
        if not rows:
            return 0
        now = datetime.now(timezone.utc).isoformat()
        for row in rows:
            summary = dict(row.summary or {})
            summary["error"] = "interrupted: API restarted while replay was running"
            summary.pop("progress", None)
            row.status = "interrupted"
            row.summary = summary
        await db.commit()
        return len(rows)


def spawn_replay(run_id: str, params: dict[str, Any]) -> subprocess.Popen[Any]:
    """Launch isolated replay child process; returns immediately."""
    _reap_finished()
    _JOB_DIR.mkdir(parents=True, exist_ok=True)
    params_path = _job_params_path(run_id)
    params_path.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")

    cmd = [
        sys.executable,
        str(_SCRIPT),
        "--run-id",
        run_id,
        "--params",
        str(params_path),
    ]
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]

    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT_DIR),
        creationflags=creationflags,
    )
    _active[run_id] = proc
    logger.info("spawned replay subprocess run_id=%s pid=%s", run_id, proc.pid)
    return proc


async def terminate_active_replays() -> None:
    """Best-effort cleanup on API shutdown."""
    for rid, proc in list(_active.items()):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        _active.pop(rid, None)
