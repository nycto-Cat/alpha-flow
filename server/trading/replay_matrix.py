"""Signal replay parameter matrix: manifest I/O + cross-window comparison."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from server.config import ROOT_DIR
from server.storage.db import get_session_factory
from server.storage.models import SignalReplayRun

MATRIX_DIR = ROOT_DIR / "data" / "replay_matrix"

ANTI_OVERFIT_NOTE = (
    "单窗口最优 ≠ 可采纳。采纳标准：跨窗口超额同号为正且期望值 > 0。"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def matrix_path(matrix_id: str) -> Path:
    return MATRIX_DIR / f"{matrix_id}.json"


def save_matrix_manifest(matrix_id: str, manifest: dict[str, Any]) -> Path:
    MATRIX_DIR.mkdir(parents=True, exist_ok=True)
    path = matrix_path(matrix_id)
    payload = {**manifest, "matrix_id": matrix_id, "updated_at": _now_iso()}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def load_matrix_manifest(matrix_id: str) -> dict[str, Any] | None:
    path = matrix_path(matrix_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def list_matrix_manifests() -> list[dict[str, Any]]:
    if not MATRIX_DIR.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(MATRIX_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                out.append(
                    {
                        "matrix_id": data.get("matrix_id") or path.stem,
                        "created_at": data.get("created_at"),
                        "updated_at": data.get("updated_at"),
                        "n_combos": len(data.get("combos") or []),
                        "n_windows": len(data.get("windows") or []),
                        "status": data.get("status"),
                        "label": data.get("label"),
                    }
                )
        except Exception:  # noqa: BLE001
            continue
    return out


def _payoff_ratio(stats: dict[str, Any]) -> float | None:
    aw = stats.get("avg_win")
    al = stats.get("avg_loss")
    try:
        if aw is None or al is None or float(al) >= 0:
            return None
        return round(float(aw) / abs(float(al)), 4)
    except (TypeError, ValueError):
        return None


def _window_metrics(summary: dict[str, Any]) -> dict[str, Any]:
    stats = dict(summary.get("trade_stats") or {})
    excess = summary.get("excess_cumulative")
    return {
        "cumulative_return": summary.get("cumulative_return"),
        "excess_cumulative": excess,
        "win_rate": stats.get("win_rate"),
        "payoff_ratio": _payoff_ratio(stats),
        "expectancy_pct": stats.get("expectancy_pct"),
        "fee_ratio_pct": stats.get("fee_ratio_pct"),
        "exit_reason_dist": dict(stats.get("exit_reason_dist") or {}),
        "closed_trades": stats.get("closed_trades"),
    }


def _consistency_score(rows: list[dict[str, Any]]) -> dict[str, Any]:
    excess_vals = [r.get("excess_cumulative") for r in rows if r.get("excess_cumulative") is not None]
    exp_vals = [r.get("expectancy_pct") for r in rows if r.get("expectancy_pct") is not None]
    all_excess_positive = bool(excess_vals) and all(float(x) > 0 for x in excess_vals)
    all_expectancy_positive = bool(exp_vals) and all(float(x) > 0 for x in exp_vals)
    same_sign = bool(excess_vals) and (
        all(float(x) > 0 for x in excess_vals) or all(float(x) < 0 for x in excess_vals)
    )
    score = int(same_sign) + int(all_excess_positive) + int(all_expectancy_positive)
    return {
        "excess_same_sign": same_sign,
        "all_excess_positive": all_excess_positive,
        "all_expectancy_positive": all_expectancy_positive,
        "consistency_score": score,
        "adoptable": all_excess_positive and all_expectancy_positive,
    }


async def build_matrix_comparison(matrix_id: str) -> dict[str, Any] | None:
    manifest = load_matrix_manifest(matrix_id)
    if not manifest:
        return None

    windows = list(manifest.get("windows") or [])
    combos = list(manifest.get("combos") or [])
    run_map: dict[str, str] = dict(manifest.get("runs") or {})

    factory = get_session_factory()
    async with factory() as db:
        run_ids = list(run_map.values())
        rows_by_id: dict[str, SignalReplayRun] = {}
        if run_ids:
            rows = (await db.execute(select(SignalReplayRun).where(SignalReplayRun.id.in_(run_ids)))).scalars().all()
            rows_by_id = {r.id: r for r in rows}

    table: list[dict[str, Any]] = []
    for ci, combo in enumerate(combos):
        combo_key = str(combo.get("key") or f"combo_{ci}")
        combo_label = str(combo.get("label") or combo_key)
        per_window: list[dict[str, Any]] = []
        for wi, win in enumerate(windows):
            win_key = str(win.get("key") or f"win_{wi}")
            run_key = f"{combo_key}::{win_key}"
            run_id = run_map.get(run_key)
            run = rows_by_id.get(run_id) if run_id else None
            summary = dict(run.summary or {}) if run else {}
            metrics = _window_metrics(summary) if run and run.status == "done" else {}
            per_window.append(
                {
                    "window_key": win_key,
                    "window": win,
                    "run_id": run_id,
                    "status": run.status if run else "missing",
                    **metrics,
                }
            )
        consistency = _consistency_score([w for w in per_window if w.get("status") == "done"])
        table.append(
            {
                "combo_key": combo_key,
                "combo_label": combo_label,
                "params": combo.get("params") or {},
                "windows": per_window,
                **consistency,
            }
        )

    ranked = sorted(
        table,
        key=lambda r: (
            -int(r.get("consistency_score") or 0),
            -sum(float(w.get("excess_cumulative") or 0) for w in r.get("windows") or []),
        ),
    )
    top3 = ranked[:3]
    for row in top3:
        dists = [w.get("exit_reason_dist") or {} for w in row.get("windows") or []]
        expired_total = sum(int(d.get("expired") or 0) for d in dists)
        closed_total = sum(int(w.get("closed_trades") or 0) for w in row.get("windows") or [])
        row["expired_share"] = round(expired_total / closed_total, 4) if closed_total else None

    return {
        "matrix_id": matrix_id,
        "label": manifest.get("label"),
        "status": manifest.get("status"),
        "anti_overfit_note": ANTI_OVERFIT_NOTE,
        "windows": windows,
        "combos": combos,
        "table": table,
        "top3_by_consistency": top3,
        "created_at": manifest.get("created_at"),
        "updated_at": manifest.get("updated_at"),
    }
