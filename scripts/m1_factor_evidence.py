"""M1: Factor cross-section evidence queries (one-off diagnostic)."""
from __future__ import annotations

import asyncio

from sqlalchemy import func, select, text

from server.storage.db import get_session_factory
from server.storage.models import Factor, FactorEvaluation, FactorWeight


async def main() -> None:
    factory = get_session_factory()
    async with factory() as db:
        fw = (await db.execute(select(func.count()).select_from(FactorWeight))).scalar()
        valid = (
            await db.execute(
                select(func.count()).select_from(Factor).where(Factor.status == "valid")
            )
        ).scalar()
        print(f"factor_weights_rows={fw} valid_factors={valid}")

        rows = (
            await db.execute(
                select(Factor)
                .where(Factor.status == "valid")
                .order_by(Factor.updated_at.desc())
                .limit(3)
            )
        ).scalars().all()
        for f in rows:
            ev = (
                await db.execute(
                    select(FactorEvaluation.created_at, FactorEvaluation.ic, FactorEvaluation.icir)
                    .where(FactorEvaluation.factor_id == f.id)
                    .order_by(FactorEvaluation.created_at.desc())
                    .limit(1)
                )
            ).first()
            formula = (f.formula or "")[:80]
            last_eval = ev[0].date() if ev else None
            print(
                f"FACTOR id={f.id[:8]} name={f.name!r} formula={formula!r} "
                f"created={f.created_at.date()} last_eval={last_eval}"
            )

        t = await db.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname='public' AND tablename LIKE '%factor%' ORDER BY 1"
            )
        )
        print("factor_tables:", [r[0] for r in t.all()])


if __name__ == "__main__":
    asyncio.run(main())
