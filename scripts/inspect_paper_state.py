"""Inspect paper accounts and reset archives."""
from __future__ import annotations

import asyncio

from sqlalchemy import func, select

from server.storage.db import get_session_factory
from server.storage.models import PaperResetArchive, TradeAccount, TradePosition, TradeRecord
from server.trading.paper_reset import BUILTIN_PAPER_ACCOUNTS


async def main() -> None:
    factory = get_session_factory()
    async with factory() as db:
        for aid in BUILTIN_PAPER_ACCOUNTS:
            acc = await db.get(TradeAccount, aid)
            meta = dict(acc.meta or {}) if acc else {}
            pos = (
                await db.execute(
                    select(func.count()).select_from(TradePosition).where(TradePosition.account_id == aid)
                )
            ).scalar()
            tr = (
                await db.execute(
                    select(func.count()).select_from(TradeRecord).where(TradeRecord.account_id == aid)
                )
            ).scalar()
            gen = meta.get("generation")
            cash = acc.cash if acc else None
            initial = acc.initial_cash if acc else None
            print(f"ACCOUNT {aid}: cash={cash} initial={initial} gen={gen} pos={pos} trades={tr}")
        rows = (
            await db.execute(select(PaperResetArchive).order_by(PaperResetArchive.created_at.desc()).limit(30))
        ).scalars().all()
        print("--- ARCHIVES (latest 30) ---")
        for r in rows:
            print(
                f"  id={r.id} acct={r.account_id} gen={r.generation} "
                f"reason={r.reason!r} trades={r.trades_count} assets={r.final_total_assets} "
                f"created={r.created_at}"
            )


if __name__ == "__main__":
    asyncio.run(main())
