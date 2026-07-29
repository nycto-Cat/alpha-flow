"""Scheduler yield helpers when heavy replay/backtest workloads are active."""

from __future__ import annotations

from sqlalchemy import func, select

from server.storage.db import get_session_factory
from server.storage.models import SignalReplayRun

# Non-critical scheduled handlers skipped while replay is running (auto_trade exempt).
YIELD_ON_REPLAY_HANDLERS: frozenset[str] = frozenset(
    {
        "factor_mining",
        "factor_eval",
        "minute_bars",
        "capital_flow",
        "qlib_data_update",
        "valuation_backfill",
        "update_business_segments",
        "stock_snapshot_refresh",
        "close_snapshot",
        "supply_chain_extract",
    }
)


async def replay_is_running() -> bool:
    factory = get_session_factory()
    async with factory() as db:
        n = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(SignalReplayRun)
                    .where(SignalReplayRun.status == "running")
                )
            ).scalar()
            or 0
        )
    return n > 0
