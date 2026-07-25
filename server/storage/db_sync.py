"""Sync SQLAlchemy helpers (avoid asyncio.run + shared asyncpg pool clashes)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from server.config import get_settings

_sync_engine: Engine | None = None
_SyncSession: sessionmaker[Session] | None = None


def _sync_url() -> str:
    raw = get_settings().database_url or ""
    if "+asyncpg" in raw:
        return raw.replace("+asyncpg", "+psycopg")
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+psycopg://", 1)
    return raw


def get_sync_engine() -> Engine:
    global _sync_engine, _SyncSession
    if _sync_engine is None:
        url = _sync_url()
        if not url:
            raise RuntimeError("ALPHAFLOW_DATABASE_URL is not configured")
        _sync_engine = create_engine(url, pool_pre_ping=True, pool_size=3, max_overflow=5)
        _SyncSession = sessionmaker(_sync_engine, expire_on_commit=False)
    return _sync_engine


@contextmanager
def sync_session() -> Iterator[Session]:
    get_sync_engine()
    assert _SyncSession is not None
    with _SyncSession() as session:
        yield session


def list_snapshot_symbols() -> list[str]:
    with sync_session() as db:
        rows = db.execute(text("SELECT symbol FROM stock_snapshots")).fetchall()
    return [str(r[0]) for r in rows if r and r[0]]


def list_watchlist_symbols(limit: int = 20) -> list[str]:
    """Sync watchlist codes for orchestrator planning (no asyncpg)."""
    lim = max(1, min(int(limit), 50))
    with sync_session() as db:
        rows = db.execute(
            text("SELECT symbol FROM working_watchlist ORDER BY symbol LIMIT :lim"),
            {"lim": lim},
        ).fetchall()
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        code = str(row[0] or "").strip()
        if code and code not in seen:
            seen.add(code)
            out.append(code)
    return out
