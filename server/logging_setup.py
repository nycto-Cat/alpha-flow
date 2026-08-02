"""Central logging: UTF-8 hourly files for agent + scheduler (api/web via process_log)."""

from __future__ import annotations

import logging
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
            "akshare",
        ),
    ),
]

_HANDLERS: dict[str, logging.Handler] = {}


def setup_logging(*, level: int = logging.INFO) -> Path:
    """Idempotent: attach hourly UTF-8 handlers for agent + scheduler loggers."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    cleanup_legacy_logs()

    fmt = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    for category, prefixes in _ROUTES:
        key = category
        handler = _HANDLERS.get(key)
        if handler is None:
            handler = HourlyCategoryHandler(category)
            handler.setLevel(level)
            handler.setFormatter(fmt)
            _HANDLERS[key] = handler

        for name in prefixes:
            lg = logging.getLogger(name)
            lg.setLevel(level)
            if handler not in lg.handlers:
                lg.addHandler(handler)
            lg.propagate = True

    logging.getLogger("alphaflow.scheduler").info(
        "logging ready → %s (%s)",
        LOG_DIR,
        ", ".join(sorted(WHITELIST_LOG_FILES)),
    )
    return LOG_DIR
