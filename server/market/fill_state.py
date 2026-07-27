"""stock_daily fill-state: no_data skip list (停牌/未上市/疑似退市)."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert

from server.market.symbol_sources import normalize_symbol
from server.storage.models import StockDailyFillState

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

RECHECK_DAYS = 30
DEFAULT_NO_DATA_REASON = "停牌/未上市/疑似退市"
VERDICT_NO_DATA = "no_data"


def make_window(start: str | date, end: str | date) -> str:
    def _iso(v: str | date) -> str:
        if isinstance(v, date):
            return v.isoformat()
        s = str(v).replace("-", "")[:8]
        if len(s) == 8 and s.isdigit():
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        return str(v)[:10]

    return f"{_iso(start)}:{_iso(end)}"


def record_no_data(
    symbol: str,
    window: str,
    *,
    reason: str = DEFAULT_NO_DATA_REASON,
    session_factory=None,
    recheck_days: int = RECHECK_DAYS,
) -> dict[str, Any]:
    """Upsert fill-state verdict=no_data with recheck_after = now + 30d."""
    from server.market.stock_daily_backfill import _sync_session_factory

    code = normalize_symbol(symbol)
    now = datetime.now(timezone.utc)
    recheck = now + timedelta(days=max(1, int(recheck_days)))
    Session = session_factory or _sync_session_factory()
    row = {
        "symbol": code,
        "window": window,
        "verdict": VERDICT_NO_DATA,
        "reason": (reason or DEFAULT_NO_DATA_REASON)[:256],
        "checked_at": now,
        "recheck_after": recheck,
        "meta": {},
    }
    with Session() as db:
        stmt = pg_insert(StockDailyFillState).values(row)
        stmt = stmt.on_conflict_do_update(
            index_elements=["symbol", "window"],
            set_={
                "verdict": stmt.excluded.verdict,
                "reason": stmt.excluded.reason,
                "checked_at": stmt.excluded.checked_at,
                "recheck_after": stmt.excluded.recheck_after,
                "meta": stmt.excluded.meta,
            },
        )
        db.execute(stmt)
        db.commit()
    msg = f"{code} 窗口内无交易数据，已标记跳过，{recheck_days} 天后重查"
    logger.info("%s window=%s reason=%s", msg, window, reason)
    sched_log.info("%s window=%s reason=%s", msg, window, reason)
    return row


def should_skip_no_data(
    symbol: str,
    window: str,
    *,
    as_of: datetime | None = None,
    session_factory=None,
) -> dict[str, Any] | None:
    """Return fill-state row if verdict=no_data and recheck_after not reached."""
    from server.market.stock_daily_backfill import _sync_session_factory

    code = normalize_symbol(symbol)
    now = as_of or datetime.now(timezone.utc)
    Session = session_factory or _sync_session_factory()
    with Session() as db:
        row = db.get(StockDailyFillState, {"symbol": code, "window": window})
        if row is None:
            return None
        if row.verdict != VERDICT_NO_DATA:
            return None
        recheck = row.recheck_after
        if recheck.tzinfo is None:
            recheck = recheck.replace(tzinfo=timezone.utc)
        if now >= recheck:
            return None
        return {
            "symbol": row.symbol,
            "window": row.window,
            "verdict": row.verdict,
            "reason": row.reason,
            "checked_at": row.checked_at.isoformat() if row.checked_at else None,
            "recheck_after": row.recheck_after.isoformat() if row.recheck_after else None,
        }


def preload_active_no_data_skips(
    window: str,
    *,
    as_of: datetime | None = None,
    session_factory=None,
) -> set[str]:
    """Symbols with active no_data skip for this window (batch preload)."""
    from sqlalchemy import select

    from server.market.stock_daily_backfill import _sync_session_factory

    now = as_of or datetime.now(timezone.utc)
    Session = session_factory or _sync_session_factory()
    out: set[str] = set()
    with Session() as db:
        rows = (
            db.execute(
                select(StockDailyFillState).where(
                    StockDailyFillState.window == window,
                    StockDailyFillState.verdict == VERDICT_NO_DATA,
                    StockDailyFillState.recheck_after > now,
                )
            )
            .scalars()
            .all()
        )
        for r in rows:
            out.add(normalize_symbol(r.symbol))
    return out
