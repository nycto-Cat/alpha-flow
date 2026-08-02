"""Inspect archive snapshots for restore planning."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import select

from server.storage.db import get_session_factory
from server.storage.models import PaperResetArchive
from server.trading.paper_reset import BUILTIN_PAPER_ACCOUNTS


async def main() -> None:
    factory = get_session_factory()
    cutoff = datetime(2026, 8, 2, 21, 28, 0, tzinfo=timezone.utc)
    async with factory() as db:
        for aid in BUILTIN_PAPER_ACCOUNTS:
            print(f"\n=== {aid} ===")
            rows = (
                await db.execute(
                    select(PaperResetArchive)
                    .where(PaperResetArchive.account_id == aid)
                    .order_by(PaperResetArchive.created_at.desc())
                )
            ).scalars().all()
            for r in rows[:15]:
                snap = r.snapshot or {}
                trades = snap.get("trades") or []
                syms = [t.get("symbol") for t in trades[:5]]
                pytest = r.reason.startswith("pytest")
                before = r.created_at and r.created_at < cutoff
                print(
                    f"  gen={r.generation} pytest={pytest} before_cut={before} "
                    f"trades={r.trades_count} syms={syms} reason={r.reason!r} "
                    f"at={r.created_at} id={r.id}"
                )


if __name__ == "__main__":
    asyncio.run(main())
