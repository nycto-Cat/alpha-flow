"""FastAPI application entry."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from server.api.roles import router as roles_router
from server.api.sessions import router as sessions_router
from server.api.memory import router as memory_router
from server.api.jobs import router as jobs_router
from server.api.plugins import router as plugins_router
from server.api.research import router as research_router
from server.api.settings import router as settings_router
from server.api.stocks import router as stocks_router
from server.api.classification import router as classification_router
from server.api.capital import router as capital_router
from server.api.supply_chain import router as supply_chain_router
from server.api.market import router as market_router
from server.api.logs import router as logs_router
from server.api.paper import router as paper_router
from server.api.publish import router as publish_router
from server.api.simulation import router as simulation_router
from server.config import ConfigError, get_settings, reload_settings
from server.core.model_provider import ModelProvider
from server.core.roles import load_roles
from server.logging_setup import setup_logging
from server.market.data_reconcile import run_startup_reconcile
from server.middleware.request_timing import RequestTimingMiddleware
from server.plugins.registry import get_plugins
from server.scheduler.manager import resume_scheduler, start_scheduler, stop_scheduler
from server.storage.health import check_all_dependencies, init_all_storage, verify_dependencies_or_raise

logger = logging.getLogger("alphaflow.scheduler")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from server.core.loopref import set_main_loop

    setup_logging()
    settings = reload_settings()
    set_main_loop(asyncio.get_running_loop())
    try:
        await verify_dependencies_or_raise(settings)
        await init_all_storage(settings)
        load_roles(force=True)
        get_plugins(force=True)
        from server.core.tools import sync_demo_tools

        sync_demo_tools()
        from server.trading.replay_process import mark_interrupted_runs

        n = await mark_interrupted_runs()
        if n:
            logger.info("marked %d signal replay run(s) as interrupted on startup", n)
        await start_scheduler(settings, defer_resume=True)

        async def _resume_scheduler_after_bind() -> None:
            await asyncio.sleep(0.25)
            resume_scheduler()

        asyncio.create_task(_resume_scheduler_after_bind())
        # Full-range data integrity reconcile (non-blocking)
        if settings.reconcile_on_startup:

            async def _reconcile_bg() -> None:
                try:
                    # Let API accept traffic first
                    await asyncio.sleep(2)
                    result = await run_startup_reconcile(fill=True, publish=True)
                    logger.info("startup reconcile finished ok=%s", result.get("ok"))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("startup reconcile soft-fail: %s", exc)

            asyncio.create_task(_reconcile_bg())
    except ConfigError as exc:
        set_main_loop(None)
        raise RuntimeError(str(exc)) from exc
    try:
        yield
    finally:
        from server.trading.replay_process import terminate_active_replays

        await terminate_active_replays()
        await stop_scheduler()
        set_main_loop(None)


app = FastAPI(
    title="AlphaFlow",
    version="0.1.0",
    description="金融研究型多角色 Agent 平台 API",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestTimingMiddleware)

app.include_router(sessions_router)
app.include_router(roles_router)
app.include_router(memory_router)
app.include_router(jobs_router)
app.include_router(plugins_router)
app.include_router(research_router)
app.include_router(settings_router)
app.include_router(classification_router)
app.include_router(capital_router)
app.include_router(supply_chain_router)
app.include_router(stocks_router)
app.include_router(market_router)
app.include_router(logs_router)
app.include_router(paper_router)
app.include_router(publish_router)
app.include_router(simulation_router)


@app.get("/api/health")
async def health_liveness() -> dict[str, Any]:
    """Process liveness probe — no database or external dependency checks."""
    return {
        "status": "ok",
        "time": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/health/deps")
async def health_dependencies() -> dict[str, Any]:
    """Full dependency health (PostgreSQL, Milvus, Neo4j, LLM)."""
    settings = get_settings()
    statuses = await check_all_dependencies(settings)
    all_ok = all(s.ok for s in statuses)
    llm_ok, llm_err = await ModelProvider(settings).healthcheck()
    body = {
        "status": "ok" if all_ok else "degraded",
        "demo_tools_enabled": bool(settings.demo_tools),
        "config": settings.summary(),
        "dependencies": [s.to_dict() for s in statuses],
        "llm": {
            "ok": llm_ok,
            "base_url": settings.llm_base_url,
            "model": settings.llm_model,
            "error": llm_err,
        },
    }
    if not all_ok:
        return JSONResponse(status_code=503, content=body)
    return body


@app.get("/api/health/db")
async def health_db() -> dict[str, Any]:
    """Database connectivity probe with round-trip latency."""
    settings = get_settings()
    if not settings.database_url:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "error": "ALPHAFLOW_DATABASE_URL not configured"},
        )
    from server.storage.db import get_engine

    started = time.perf_counter()
    try:
        engine = get_engine(settings)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return {"status": "ok", "latency_ms": latency_ms}
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            status_code=503,
            content={"status": "error", "error": str(exc)},
        )


@app.get("/")
async def root() -> dict[str, str]:
    return {
        "service": "alphaflow-api",
        "docs": "/docs",
        "health": "/api/health",
        "health_db": "/api/health/db",
        "health_deps": "/api/health/deps",
        "ws_session": "/ws/session",
        "ws_notify": "/ws/notify",
    }
