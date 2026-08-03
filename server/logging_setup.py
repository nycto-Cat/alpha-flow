"""Central logging: UTF-8 hourly files for agent + scheduler (api/web via process_log)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from server.log_manage import (
    LOG_DIR,
    WHITELIST_LOG_FILES,
    HourlyCategoryHandler,
    cleanup_legacy_logs,
)

ROOT = Path(__file__).resolve().parent.parent

# Active filename → logger name prefixes
_ROUTES: list[tuple[str, tuple[str, ...]]] = [
    (
        "scheduler",
        (
            "alphaflow.scheduler",
            "apscheduler",
        ),
    ),
    (
        "agent",
        (
            "alphaflow.market",
            "alphaflow.plugins",
            "alphaflow.risk",
            "server.plugins",
            "server.market",
            "server.core.tools",
            "server.core.orchestrator",
            "server.core.agent_loop",
            "server.core.guardrails",
            "server.knowledge",
            "server.publish",
            "akshare",
        ),
    ),
]

_HANDLERS: dict[str, logging.Handler] = {}


class _RunIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        from server.scheduler.run_context import current_run

        _, rid = current_run()
        record.run_tag = f"[run:{rid}]" if rid else ""
        return True


class JobRunFileHandler(logging.Handler):
    """run 期间捕获 root 上所有 ≥INFO 记录 → data/logs/jobs/{job_id}/{run_id}.log。

    依赖 contextvar；无 run 上下文时直接丢弃（不影响既有路由）。
    """

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )

    def emit(self, record: logging.LogRecord) -> None:
        from server.scheduler.run_context import current_run

        job_id, run_id = current_run()
        if not job_id or not run_id:
            return
        try:
            path = LOG_DIR / "jobs" / job_id
            path.mkdir(parents=True, exist_ok=True)
            with (path / f"{run_id}.log").open("a", encoding="utf-8") as fh:
                fh.write(self.format(record) + "\n")
        except Exception:  # noqa: BLE001
            pass


def setup_logging(*, level: int = logging.INFO) -> Path:
    """Idempotent: attach hourly UTF-8 handlers for agent + scheduler loggers."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    cleanup_legacy_logs()

    fmt = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s%(run_tag)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    run_filter = _RunIdFilter()

    for category, prefixes in _ROUTES:
        key = category
        handler = _HANDLERS.get(key)
        if handler is None:
            handler = HourlyCategoryHandler(category)
            handler.setLevel(level)
            handler.addFilter(run_filter)
            handler.setFormatter(fmt)
            _HANDLERS[key] = handler
        else:
            if run_filter not in handler.filters:
                handler.addFilter(run_filter)
            handler.setFormatter(fmt)

        for name in prefixes:
            lg = logging.getLogger(name)
            lg.setLevel(level)
            if handler not in lg.handlers:
                lg.addHandler(handler)
            lg.propagate = True

    if "job_run" not in _HANDLERS:
        job_run_handler = JobRunFileHandler()
        job_run_handler.setLevel(level)
        logging.getLogger().addHandler(job_run_handler)
        _HANDLERS["job_run"] = job_run_handler

    # Mirror publish INFO+ to stdout so process_log (api.log) captures fingerprint lines.
    publish_lg = logging.getLogger("server.publish")
    publish_lg.setLevel(level)
    if "publish_stdout" not in _HANDLERS:
        stdout_handler = logging.StreamHandler(sys.stdout)
        stdout_handler.setLevel(level)
        stdout_handler.setFormatter(fmt)
        publish_lg.addHandler(stdout_handler)
        _HANDLERS["publish_stdout"] = stdout_handler

    logging.getLogger("alphaflow.scheduler").info(
        "logging ready → %s (%s)",
        LOG_DIR,
        ", ".join(sorted(WHITELIST_LOG_FILES)),
    )
    return LOG_DIR
