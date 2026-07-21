"""PostgreSQL engine / session / Alembic helpers."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from pathlib import Path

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


class Base(DeclarativeBase):
    """SQLAlchemy declarative base (tables added in later milestones)."""


def get_engine(settings: Settings | None = None) -> AsyncEngine:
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
            pool_size=5,
            max_overflow=10,
        )
        _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        get_engine()
    assert _session_factory is not None
    return _session_factory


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
