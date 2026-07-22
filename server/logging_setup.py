"""Central logging: attach file handlers to named loggers (survives uvicorn reconfig)."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "data" / "logs"

# filename → logger name prefixes that write to it
_ROUTES: list[tuple[str, tuple[str, ...]]] = [
    (
        "scheduler.log",
        (
            "alphaflow.scheduler",
            "apscheduler",
        ),
    ),
    (
        "agent.log",
        (
            "alphaflow.market",
            "alphaflow.plugins",
            "server.plugins",
            "server.market",
            "server.core.tools",
            "server.core.orchestrator",
            "server.core.agent_loop",
            "server.knowledge",
            "akshare",
        ),
    ),
    (
        "risk_gate.log",
        (
            "alphaflow.risk",
            "server.core.guardrails",
        ),
    ),
    (
        "api.log",
        (
            "uvicorn.access",
            "uvicorn.error",
            "fastapi",
            "alphaflow.api",
            "server.api",
            "server.main",
        ),
    ),
]

WHITELIST_LOG_FILES = frozenset(
    {
        "api.log",
        "web.log",
        "scheduler.log",
        "agent.log",
        "risk_gate.log",
    }
)

_HANDLERS: dict[str, logging.Handler] = {}


def setup_logging(*, level: int = logging.INFO) -> Path:
    """Idempotent: attach TimedRotatingFileHandler per route onto named loggers."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    for filename, prefixes in _ROUTES:
        path = (LOG_DIR / filename).resolve()
        key = str(path)
        handler = _HANDLERS.get(key)
        if handler is None:
            handler = logging.handlers.TimedRotatingFileHandler(
                path,
                when="midnight",
                backupCount=14,
                encoding="utf-8",
            )
            handler.setLevel(level)
            handler.setFormatter(fmt)
            _HANDLERS[key] = handler

        for name in prefixes:
            lg = logging.getLogger(name)
            lg.setLevel(level)
            if handler not in lg.handlers:
                lg.addHandler(handler)
            # Keep console via root/uvicorn; files are additive
            lg.propagate = True

    logging.getLogger("alphaflow.scheduler").info(
        "logging ready → %s (%s)",
        LOG_DIR,
        ", ".join(sorted(WHITELIST_LOG_FILES)),
    )
    return LOG_DIR
