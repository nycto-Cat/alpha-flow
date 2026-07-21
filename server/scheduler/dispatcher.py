"""Importable dispatcher for APScheduler SQLAlchemyJobStore persistence."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("alphaflow.scheduler")


async def run_scheduled_job(job_id: str) -> dict[str, Any]:
    """Async entrypoint persisted by SQLAlchemyJobStore (must stay importable)."""
    from server.scheduler.manager import execute_job

    try:
        return await execute_job(job_id)
    except Exception:
        logger.exception("scheduled job %s failed", job_id)
        raise
