"""Shared pytest hooks."""

from __future__ import annotations

import asyncio

import pytest


@pytest.fixture(autouse=True)
def _reset_db_engine_between_tests() -> None:
    """Avoid asyncpg pool bound to a closed event loop across tests."""
    from server.storage.db import _engine, reset_engine

    if _engine is not None:
        try:
            asyncio.run(_engine.dispose())
        except Exception:
            pass
    reset_engine()
    yield
    from server.storage.db import _engine as eng_after

    if eng_after is not None:
        try:
            asyncio.run(eng_after.dispose())
        except Exception:
            pass
    reset_engine()
