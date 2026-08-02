"""Walk-forward T+1 prediction replay CLI.

Usage:
  uv run python scripts/prediction_replay.py --start 2025-10-01 --end 2026-07-24
  uv run python scripts/prediction_replay.py --start 2025-10-01 --end 2026-07-24 --ab
  uv run python scripts/prediction_replay.py --start 2025-10-01 --end 2026-07-24 --reweight-every 20

``--ignore-created-at`` 合法用途仅限因子面板调试；run 会标记 contamination_risk（含前视污染）。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    p = argparse.ArgumentParser(description="T+1 prediction walk-forward replay")
    p.add_argument("--start", required=True, help="YYYY-MM-DD")
    p.add_argument("--end", required=True, help="YYYY-MM-DD")
    p.add_argument("--ab", action="store_true", help="A/B: full vs exclude capital_flow")
    p.add_argument("--reweight-every", type=int, default=20, help="Re-estimate weights every N trading days")
    p.add_argument("--top-n", type=int, default=20)
    p.add_argument("--universe", default="CSI300")
    p.add_argument("--no-persist", action="store_true")
    p.add_argument("--factor-limit", type=int, default=80)
    p.add_argument(
        "--ignore-created-at",
        action="store_true",
        help="因子面板调试：忽略 factors.created_at（run 标记 contamination_risk，含前视污染）",
    )
    args = p.parse_args(argv)

    start = date.fromisoformat(args.start[:10])
    end = date.fromisoformat(args.end[:10])

    from server.research import prediction_replay as pr

    common = dict(
        start=start,
        end=end,
        reweight_every=max(1, int(args.reweight_every)),
        top_n=max(1, int(args.top_n)),
        universe=str(args.universe or "CSI300"),
        persist=not args.no_persist,
        factor_limit=max(1, int(args.factor_limit)),
        ignore_created_at=bool(args.ignore_created_at),
    )

    if args.ab:
        out = pr.run_ab_replay(**common)
        print(json.dumps(out.get("compare") or {}, ensure_ascii=False, indent=2))
        print(
            f"\nAB group={out['compare']['ab_group_id']}\n"
            f"full={out['full']['id']} days={out['full']['n_daily']}\n"
            f"no_cf={out['no_capital_flow']['id']} days={out['no_capital_flow']['n_daily']}"
        )
        print("full summary:", json.dumps(out["full"].get("summary"), ensure_ascii=False))
        print("no_cf summary:", json.dumps(out["no_capital_flow"].get("summary"), ensure_ascii=False))
    else:
        out = pr.run_replay(**common)
        print(json.dumps({"id": out["id"], "summary": out["summary"], "n_daily": out["n_daily"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
