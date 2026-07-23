"""PG cache for cninfo orgId (stock_org_map) — sync-safe for ToolHandlers."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from server.market.cninfo import resolve_org_id_remote
from server.market.symbol_sources import normalize_symbol

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_mem: dict[str, dict[str, Any]] = {}
_sync_factory: sessionmaker[Session] | None = None


def _sync_url(database_url: str) -> str:
    # asyncpg → psycopg (v3) for sync Session
    u = database_url
    if "+asyncpg" in u:
        u = u.replace("+asyncpg", "+psycopg")
    elif u.startswith("postgresql://"):
        u = u.replace("postgresql://", "postgresql+psycopg://", 1)
    return u


def _get_sync_factory() -> sessionmaker[Session]:
    global _sync_factory
    if _sync_factory is not None:
        return _sync_factory
    from server.config import get_settings

    settings = get_settings()
    if not settings.database_url:
        raise RuntimeError("ALPHAFLOW_DATABASE_URL is not configured")
    engine = create_engine(
        _sync_url(settings.database_url),
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=4,
    )
    _sync_factory = sessionmaker(engine, expire_on_commit=False)
    return _sync_factory


def get_org_map_sync(symbol: str) -> dict[str, Any]:
    """Return {symbol, org_id, name, market, source} from mem → PG → remote topSearch."""
    code = normalize_symbol(symbol)
    with _lock:
        hit = _mem.get(code)
        if hit and hit.get("org_id"):
            return {**hit, "cached": True}

    # PG lookup (sync)
    try:
        factory = _get_sync_factory()
        with factory() as db:
            row = db.execute(
                text(
                    "SELECT symbol, org_id, name, market, source FROM stock_org_map WHERE symbol = :s"
                ),
                {"s": code},
            ).mappings().first()
            if row and row.get("org_id"):
                out = {
                    "symbol": str(row["symbol"]),
                    "org_id": str(row["org_id"]),
                    "name": str(row.get("name") or ""),
                    "market": str(row.get("market") or ""),
                    "source": str(row.get("source") or "stock_org_map"),
                    "cached": True,
                }
                with _lock:
                    _mem[code] = out
                return out
    except Exception as exc:  # noqa: BLE001
        logger.info("stock_org_map PG read soft-fail: %s", exc)

    remote = resolve_org_id_remote(code)
    try:
        factory = _get_sync_factory()
        with factory() as db:
            db.execute(
                text(
                    """
                    INSERT INTO stock_org_map (symbol, org_id, name, market, source, updated_at)
                    VALUES (:symbol, :org_id, :name, :market, :source, :updated_at)
                    ON CONFLICT (symbol) DO UPDATE SET
                      org_id = EXCLUDED.org_id,
                      name = EXCLUDED.name,
                      market = EXCLUDED.market,
                      source = EXCLUDED.source,
                      updated_at = EXCLUDED.updated_at
                    """
                ),
                {
                    "symbol": code,
                    "org_id": remote["org_id"],
                    "name": remote.get("name") or "",
                    "market": remote.get("market") or "",
                    "source": remote.get("source") or "cninfo.topSearch",
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.info("stock_org_map PG write soft-fail: %s", exc)

    out = {
        "symbol": code,
        "org_id": remote["org_id"],
        "name": remote.get("name") or "",
        "market": remote.get("market") or "",
        "source": remote.get("source") or "cninfo.topSearch",
        "cached": False,
    }
    with _lock:
        _mem[code] = out
    return out


async def get_org_map(symbol: str) -> dict[str, Any]:
    """Async-friendly wrapper (delegates to sync cache)."""
    return get_org_map_sync(symbol)
