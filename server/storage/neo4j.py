"""Neo4j driver and constraint bootstrap."""

from __future__ import annotations

import time

from neo4j import GraphDatabase, Driver

from server.config import Settings

_driver: Driver | None = None

# Node labels that need uniqueness on name (plan 4.4)
NODE_LABELS = ("Company", "Industry", "Person", "Event", "Concept", "ExternalCo")


def get_neo4j_driver(settings: Settings | None = None) -> Driver:
    global _driver
    if _driver is None:
        if settings is None:
            from server.config import get_settings

            settings = get_settings()
        if not settings.neo4j_uri:
            raise RuntimeError("ALPHAFLOW_NEO4J_URI is not configured")
        if not settings.neo4j_password:
            raise RuntimeError("ALPHAFLOW_NEO4J_PASSWORD is not configured")
        _driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
            connection_timeout=5.0,
        )
    return _driver


def check_neo4j(settings: Settings) -> tuple[bool, float | None, str | None]:
    """RETURN 1 connectivity probe. Returns (ok, latency_ms, error)."""
    if not settings.neo4j_uri:
        return False, None, "ALPHAFLOW_NEO4J_URI is empty or not set"
    if not settings.neo4j_password:
        return False, None, "ALPHAFLOW_NEO4J_PASSWORD is empty or not set"
    started = time.perf_counter()
    driver: Driver | None = None
    try:
        driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
            connection_timeout=5.0,
        )
        with driver.session() as session:
            session.run("RETURN 1 AS ok").single()
        latency_ms = (time.perf_counter() - started) * 1000
        return True, latency_ms, None
    except Exception as exc:  # noqa: BLE001
        return (
            False,
            None,
            f"Neo4j unreachable via ALPHAFLOW_NEO4J_URI / ALPHAFLOW_NEO4J_USER / "
            f"ALPHAFLOW_NEO4J_PASSWORD: {exc}",
        )
    finally:
        if driver is not None:
            driver.close()


def ensure_constraints(settings: Settings) -> None:
    """Create uniqueness constraints IF NOT EXISTS (idempotent)."""
    driver = get_neo4j_driver(settings)
    with driver.session() as session:
        for label in NODE_LABELS:
            # Neo4j 5 syntax
            session.run(
                f"CREATE CONSTRAINT alphaflow_{label.lower()}_name IF NOT EXISTS "
                f"FOR (n:{label}) REQUIRE n.name IS UNIQUE"
            )


def init_neo4j(settings: Settings) -> None:
    ensure_constraints(settings)


def reset_neo4j_driver() -> None:
    global _driver
    if _driver is not None:
        _driver.close()
    _driver = None
