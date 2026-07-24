"""CLI: scan/clear demo-polluted cards + re-run real EOD review.

Examples:
  uv run --no-sync python scripts/review_cards.py --scan-demo
  uv run --no-sync python scripts/review_cards.py --clear-demo
  uv run --no-sync python scripts/review_cards.py --review-again
  uv run --no-sync python scripts/review_cards.py --scan-demo --review-again
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from server.memory import cards as cards_svc
from server.storage.health import init_all_storage
from server.config import reload_settings


async def _main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="Analysis card demo isolation + EOD review")
    p.add_argument("--scan-demo", action="store_true", help="Mark alphaflow.demo.* cards as demo_polluted")
    p.add_argument("--clear-demo", action="store_true", help="Delete demo_polluted cards")
    p.add_argument("--review-again", action="store_true", help="Re-run review for non-demo due/reviewed cards")
    p.add_argument("--review", action="store_true", help="Review due cards once (skip already reviewed)")
    p.add_argument("--limit", type=int, default=500)
    args = p.parse_args(argv)

    if not (args.scan_demo or args.clear_demo or args.review_again or args.review):
        p.print_help()
        return 2

    settings = reload_settings()
    await init_all_storage(settings)

    out: dict = {}
    if args.scan_demo:
        out["scan"] = await cards_svc.scan_demo_pollution()
        print("scan:", json.dumps(out["scan"], ensure_ascii=False))
    if args.clear_demo:
        out["clear"] = await cards_svc.clear_demo_polluted_cards()
        print("clear:", json.dumps({k: out["clear"][k] for k in ("ok", "deleted")}, ensure_ascii=False))
    if args.review_again or args.review:
        out["review"] = await cards_svc.review_due_cards(
            review_again=bool(args.review_again),
            limit=args.limit,
        )
        print(
            "review:",
            json.dumps(
                {
                    k: out["review"][k]
                    for k in (
                        "ok",
                        "reviewed",
                        "skipped_demo",
                        "skipped_price",
                        "skipped_not_due",
                        "review_again",
                    )
                },
                ensure_ascii=False,
            ),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
