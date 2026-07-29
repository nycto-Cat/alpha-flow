#!/usr/bin/env python
"""Run signal replay parameter matrix: combos × windows (sequential subprocess isolation).

Usage:
  uv run python scripts/run_replay_matrix.py --grid scripts/examples/replay_matrix_grid.json --windows scripts/examples/replay_matrix_windows_smoke.json --smoke
  uv run python scripts/run_replay_matrix.py --grid grid.json --windows windows.json --matrix-id my_matrix_001
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


async def _wait_run_done(run_id: str, *, timeout_s: int = 3600) -> str:
    from server.storage.db import get_session_factory
    from server.storage.models import SignalReplayRun

    factory = get_session_factory()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        async with factory() as db:
            row = await db.get(SignalReplayRun, run_id)
            if row is None:
                return "missing"
            if row.status in {"done", "failed", "interrupted"}:
                return str(row.status)
        await asyncio.sleep(2)
    return "timeout"


async def _run_matrix(args: argparse.Namespace) -> int:
    from server.logging_setup import setup_logging
    from server.storage.db import init_worker_engine, reset_engine
    from server.trading import signal_replay as sr
    from server.trading.replay_matrix import build_matrix_comparison, save_matrix_manifest
    from server.trading.replay_process import spawn_replay

    setup_logging()
    reset_engine()
    init_worker_engine()

    grid_path = Path(args.grid)
    windows_path = Path(args.windows)
    combos = _load_json(grid_path)
    windows = _load_json(windows_path)
    if not isinstance(combos, list) or not isinstance(windows, list):
        print("grid and windows must be JSON arrays", file=sys.stderr)
        return 1

    if args.smoke:
        combos = combos[:2]
        windows = windows[:2]

    matrix_id = str(args.matrix_id or uuid4().hex[:12])
    manifest: dict[str, Any] = {
        "label": args.label or f"matrix_{matrix_id}",
        "created_at": _now_iso(),
        "status": "running",
        "combos": combos,
        "windows": windows,
        "runs": {},
        "anti_overfit_note": (
            "单窗口最优 ≠ 可采纳。采纳标准 = 跨窗口超额同号为正且期望值>0。"
        ),
    }
    save_matrix_manifest(matrix_id, manifest)

    base_fixed = {
        "top_k": 4,
        "max_position_pct": 40.0,
        "initial_cash": 10_000.0,
        "universe": "CSI300",
        "exit_mode": "rule_based",
        "price_max": 50.0,
    }

    total = len(combos) * len(windows)
    done_n = 0
    for combo in combos:
        combo_key = str(combo.get("key") or f"combo_{done_n}")
        combo_params = dict(base_fixed)
        combo_params.update(dict(combo.get("params") or {}))
        for win in windows:
            win_key = str(win.get("key") or "win")
            run_key = f"{combo_key}::{win_key}"
            params = {
                **combo_params,
                "start": str(win["start"])[:10],
                "end": str(win["end"])[:10],
                "matrix_id": matrix_id,
                "matrix_combo_key": combo_key,
                "matrix_window_key": win_key,
            }
            run_id = uuid4().hex
            await sr.create_run_record(run_id, params=params)
            spawn_replay(run_id, params)
            logging.info("matrix %s spawn %s (%s/%s)", matrix_id, run_key, done_n + 1, total)
            status = await _wait_run_done(run_id)
            manifest["runs"][run_key] = run_id
            done_n += 1
            save_matrix_manifest(
                matrix_id,
                {**manifest, "status": "running", "progress": {"done": done_n, "total": total}},
            )
            if status != "done":
                logging.warning("matrix run %s ended with status=%s", run_id, status)

    manifest["status"] = "done"
    save_matrix_manifest(matrix_id, manifest)
    report = await build_matrix_comparison(matrix_id)
    out_path = _ROOT / "data" / "replay_matrix" / f"{matrix_id}_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"matrix_id": matrix_id, "report_path": str(out_path), "top3": report.get("top3_by_consistency")}, ensure_ascii=False, indent=2))
    reset_engine()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Signal replay parameter matrix runner")
    parser.add_argument("--grid", required=True, help="JSON array of combo definitions")
    parser.add_argument("--windows", required=True, help="JSON array of {key,start,end}")
    parser.add_argument("--matrix-id", default=None)
    parser.add_argument("--label", default=None)
    parser.add_argument("--smoke", action="store_true", help="Run first 2 combos × 2 windows only")
    args = parser.parse_args(argv)
    return asyncio.run(_run_matrix(args))


if __name__ == "__main__":
    raise SystemExit(main())
