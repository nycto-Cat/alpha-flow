"""PostgreSQL engine / session / Alembic helpers."""

from __future__ import annotations

import asyncio
import contextvars
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypeVar

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from server.config import ROOT_DIR, Settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None

# Worker-thread override so asyncio.run() never puts foreign-loop connections
# into the process-global asyncpg pool (would poison uvicorn's loop).
_session_factory_override: contextvars.ContextVar[async_sessionmaker[AsyncSession] | None] = contextvars.ContextVar(
    "alphaflow_session_factory_override",
    default=None,
)

T = TypeVar("T")


class Base(DeclarativeBase):
    """SQLAlchemy declarative base (tables added in later milestones)."""


def get_engine(
    settings: Settings | None = None,
    *,
    pool_size: int = 10,
    max_overflow: int = 20,
) -> AsyncEngine:
    global _engine, _session_factory
    if _engine is None:
        if settings is None:
            from server.config import get_settings

            settings = get_settings()
        if not settings.database_url:
            raise RuntimeError("ALPHAFLOW_DATABASE_URL is not configured")
        _engine = create_async_engine(
            settings.database_url,
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_recycle=1800,
        )
        _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def init_worker_engine(settings: Settings | None = None) -> AsyncEngine:
    """Small pool for replay/backtest worker subprocesses."""
    global _engine, _session_factory
    _engine = None
    _session_factory = None
    return get_engine(settings, pool_size=3, max_overflow=2)


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    override = _session_factory_override.get()
    if override is not None:
        return override
    if _session_factory is None:
        get_engine()
    assert _session_factory is not None
    return _session_factory


def run_coro_isolated(factory: Callable[[], Awaitable[T]], *, timeout: float = 300) -> T:
    """Run ``factory()`` async work on a private loop + temporary engine.

    Pass a zero-arg callable that *creates* the coroutine (not a pre-built
    coro), so it is bound to the worker loop. Safe under uvicorn's running
    loop — avoids poisoning the process-global asyncpg pool.
    """

    async def _main() -> T:
        from server.config import get_settings

        settings = get_settings()
        if not settings.database_url:
            raise RuntimeError("ALPHAFLOW_DATABASE_URL is not configured")
        engine = create_async_engine(
            settings.database_url,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=0,
        )
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        token = _session_factory_override.set(session_factory)
        try:
            return await factory()
        finally:
            _session_factory_override.reset(token)
            await engine.dispose()

    def _thread_main() -> T:
        return asyncio.run(_main())

    try:
        asyncio.get_running_loop()
        running = True
    except RuntimeError:
        running = False

    if not running:
        return _thread_main()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_thread_main).result(timeout=timeout)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def check_postgres(settings: Settings) -> tuple[bool, float | None, str | None]:
    """SELECT 1 connectivity probe. Returns (ok, latency_ms, error)."""
    if not settings.database_url:
        return False, None, "ALPHAFLOW_DATABASE_URL is empty or not set"
    engine: AsyncEngine | None = None
    started = time.perf_counter()
    try:
        engine = create_async_engine(
            settings.database_url,
            pool_pre_ping=True,
            connect_args={"timeout": 5},
        )
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        latency_ms = (time.perf_counter() - started) * 1000
        return True, latency_ms, None
    except Exception as exc:  # noqa: BLE001 — surface raw driver error to operator
        return (
            False,
            None,
            f"PostgreSQL unreachable via ALPHAFLOW_DATABASE_URL: {exc}",
        )
    finally:
        if engine is not None:
            await engine.dispose()


def run_migrations() -> None:
    """Apply Alembic migrations idempotently (upgrade head)."""
    alembic_ini = ROOT_DIR / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(ROOT_DIR / "alembic"))
    # Alembic env.py reads ALPHAFLOW_DATABASE_URL / Settings itself
    command.upgrade(cfg, "head")


async def init_postgres(settings: Settings) -> None:
    """Connectivity already verified; run migrations in a worker thread."""
    await asyncio.to_thread(run_migrations)


def reset_engine() -> None:
    """Dispose cached engine (used in tests / restart)."""
    global _engine, _session_factory
    if _engine is not None:
        # dispose is async; best-effort sync close of pool
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(_engine.dispose())
            else:
                loop.run_until_complete(_engine.dispose())
        except RuntimeError:
            pass
    _engine = None
    _session_factory = None


ALEMBIC_DIR = Path(__file__).resolve().parent
