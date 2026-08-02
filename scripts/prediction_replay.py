"""Walk-forward T+1 prediction replay CLI.

Usage:
  uv run python scripts/prediction_replay.py --start 2025-10-01 --end 2026-07-24
  uv run python scripts/prediction_replay.py --start 2025-10-01 --end 2026-07-24 --ab
  uv run python scripts/prediction_replay.py --start 2025-10-01 --end 2026-07-24 --reweight-every 20

``--replay-mode`` 默认 pit；research 等价于 ``--ignore-created-at``（向后兼容）。
参数/权重采纳仅接受 pit 证据；apriori/research 仅供假设生成。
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
        "--replay-mode",
        choices=("pit", "apriori", "research"),
        default="pit",
        help="pit=严格时点 | apriori=经典/人工全期 | research=全因子诊断",
    )
    p.add_argument(
        "--ignore-created-at",
        action="store_true",
        help="向后兼容：等价 --replay-mode research",
    )
    args = p.parse_args(argv)

    start = date.fromisoformat(args.start[:10])
    end = date.fromisoformat(args.end[:10])

    from server.research import prediction_replay as pr

    mode = str(args.replay_mode or "pit")
    if args.ignore_created_at:
        mode = "research"

    common = dict(
        start=start,
        end=end,
        reweight_every=max(1, int(args.reweight_every)),
        top_n=max(1, int(args.top_n)),
        universe=str(args.universe or "CSI300"),
        persist=not args.no_persist,
        factor_limit=max(1, int(args.factor_limit)),
        replay_mode=mode,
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
