"""Mark retroactive ICIR outliers in factor_evaluations (audit-safe detox)."""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from server.research.icir_guard import ICIR_ABS_MAX
from server.storage.db import get_session_factory
from server.storage.models import FactorEvaluation


async def cleanup(*, dry_run: bool = True) -> dict[str, int]:
    factory = get_session_factory()
    marked = 0
    skipped = 0
    async with factory() as db:
        rows = (await db.execute(select(FactorEvaluation))).scalars().all()
        for row in rows:
            if row.icir is None:
                skipped += 1
                continue
            if abs(float(row.icir)) <= ICIR_ABS_MAX:
                skipped += 1
                continue
            meta = dict(row.meta or {})
            if meta.get("icir_blocked") == "retro_outlier":
                skipped += 1
                continue
            meta["icir_blocked"] = "retro_outlier"
            meta["icir_raw"] = float(row.icir)
            row.meta = meta
            flag_modified(row, "meta")
            marked += 1
        if not dry_run and marked:
            await db.commit()
    return {"marked": marked, "skipped": skipped, "dry_run": dry_run}


def main() -> int:
    parser = argparse.ArgumentParser(description="Tag |ICIR|>10 evaluations as retro_outlier")
    parser.add_argument("--yes", action="store_true", help="Apply marks (default dry-run)")
    args = parser.parse_args()
    result = asyncio.run(cleanup(dry_run=not args.yes))
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
