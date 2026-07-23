"""Full-library factor evaluation with progress + resume checkpoint."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CHECKPOINT = ROOT / "data" / "factor_eval_checkpoint.json"


def _load_ckpt() -> dict:
    if CHECKPOINT.is_file():
        try:
            return json.loads(CHECKPOINT.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {"done_ids": []}
    return {"done_ids": []}


def _save_ckpt(done_ids: list[str], last: dict | None = None) -> None:
    CHECKPOINT.parent.mkdir(parents=True, exist_ok=True)
    payload = {"done_ids": done_ids, "last": last or {}}
    CHECKPOINT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


async def main_async(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from server.plugins.registry import get_plugins
    from server.research.factors import evaluate_and_store_factor, STATUS_PENDING_DATA
    from server.storage.db import get_session_factory
    from server.storage.models import Factor

    get_plugins(force=True)
    ckpt = _load_ckpt()
    done = set(ckpt.get("done_ids") or [])
    if args.reset_checkpoint:
        done = set()
        _save_ckpt([])

    factory = get_session_factory()
    async with factory() as db:
        q = select(Factor)
        if args.origin:
            q = q.where(Factor.origin == args.origin)
        if args.family:
            q = q.where(Factor.category == args.family)
        rows = (await db.execute(q.order_by(Factor.category, Factor.name))).scalars().all()

    todo = [r for r in rows if r.id not in done and r.status != STATUS_PENDING_DATA]
    if args.limit:
        todo = todo[: int(args.limit)]
    total = len(todo)
    print(f"evaluate_all: {total} pending (already done={len(done)}, library={len(rows)})")

    ok_n = 0
    fail_n = 0
    for i, row in enumerate(todo, 1):
        print(f"[{i}/{total}] {row.name} ({row.category}/{row.origin}) …", flush=True)
        try:
            res = await evaluate_and_store_factor(row, force=bool(args.force_pending))
            if res.get("skipped"):
                print(f"  skip: {res.get('reason')}")
            else:
                print(
                    f"  ic={res.get('ic')} icir={res.get('icir')} status={res.get('status')}",
                    flush=True,
                )
                ok_n += 1
            done.add(row.id)
            _save_ckpt(sorted(done), {"name": row.name, "result": res})
        except Exception as exc:  # noqa: BLE001
            fail_n += 1
            print(f"  ERROR: {exc}", flush=True)
            if not args.continue_on_error:
                raise

    print(f"done ok={ok_n} fail={fail_n} checkpoint={CHECKPOINT}")
    return 0 if fail_n == 0 else 1


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--origin", default="qlib_builtin", help="filter origin; empty=all")
    p.add_argument("--family", default=None)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--reset-checkpoint", action="store_true")
    p.add_argument("--continue-on-error", action="store_true")
    p.add_argument("--force-pending", action="store_true")
    args = p.parse_args()
    if args.origin == "":
        args.origin = None
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
