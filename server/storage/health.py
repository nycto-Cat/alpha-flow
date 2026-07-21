"""Startup connectivity checks for PostgreSQL / Milvus / Neo4j."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from typing import Any

from server.config import ConfigError, Settings
from server.storage import db as pg
from server.storage import milvus as milvus_mod
from server.storage import neo4j as neo4j_mod


@dataclass
class DependencyStatus:
    name: str
    env_keys: list[str]
    ok: bool
    latency_ms: float | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


async def check_postgres_status(settings: Settings) -> DependencyStatus:
    ok, latency, error = await pg.check_postgres(settings)
    return DependencyStatus(
        name="postgresql",
        env_keys=["ALPHAFLOW_DATABASE_URL"],
        ok=ok,
        latency_ms=round(latency, 2) if latency is not None else None,
        error=error,
    )


def check_milvus_status(settings: Settings) -> DependencyStatus:
    ok, latency, error = milvus_mod.check_milvus(settings)
    keys = ["ALPHAFLOW_MILVUS_URI"]
    if settings.milvus_token:
        keys.append("ALPHAFLOW_MILVUS_TOKEN")
    return DependencyStatus(
        name="milvus",
        env_keys=keys,
        ok=ok,
        latency_ms=round(latency, 2) if latency is not None else None,
        error=error,
    )


def check_neo4j_status(settings: Settings) -> DependencyStatus:
    ok, latency, error = neo4j_mod.check_neo4j(settings)
    return DependencyStatus(
        name="neo4j",
        env_keys=["ALPHAFLOW_NEO4J_URI", "ALPHAFLOW_NEO4J_USER", "ALPHAFLOW_NEO4J_PASSWORD"],
        ok=ok,
        latency_ms=round(latency, 2) if latency is not None else None,
        error=error,
    )


async def check_all_dependencies(settings: Settings) -> list[DependencyStatus]:
    """Run all three probes. Does not raise — caller decides."""
    pg_status = await check_postgres_status(settings)
    milvus_status = await asyncio.to_thread(check_milvus_status, settings)
    neo4j_status = await asyncio.to_thread(check_neo4j_status, settings)
    return [pg_status, milvus_status, neo4j_status]


def format_dependency_errors(statuses: list[DependencyStatus]) -> str:
    lines = ["External dependency check failed:"]
    for s in statuses:
        if s.ok:
            continue
        keys = ", ".join(s.env_keys)
        lines.append(f"  [{s.name}] config: {keys}")
        lines.append(f"    {s.error or 'unknown error'}")
    lines.append(
        "Fix the named .env keys, ensure the external service is running, "
        "then retry. AlphaFlow does not install or start these services."
    )
    return "\n".join(lines)


async def verify_dependencies_or_raise(settings: Settings) -> list[DependencyStatus]:
    """Validate config presence, then connectivity. Raise ConfigError on failure."""
    settings.validate_storage_config()
    statuses = await check_all_dependencies(settings)
    failed = [s for s in statuses if not s.ok]
    if failed:
        raise ConfigError(format_dependency_errors(statuses), env_key=failed[0].env_keys[0])
    return statuses


async def init_all_storage(settings: Settings) -> None:
    """Idempotent structure init after connectivity is confirmed."""
    await pg.init_postgres(settings)
    await asyncio.to_thread(milvus_mod.init_milvus, settings)
    await asyncio.to_thread(neo4j_mod.init_neo4j, settings)
