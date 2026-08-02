"""ICIR boundary guards — prevent zero-variance / outlier ICIR from poisoning weights."""

from __future__ import annotations

import math
from typing import Any

ICIR_STD_EPS = 1e-8
ICIR_ABS_MAX = 10.0


def is_icir_blocked(meta: dict[str, Any] | None) -> bool:
    """True when evaluation meta marks ICIR as unusable for weight learning."""
    if not meta:
        return False
    return bool(meta.get("icir_blocked"))


def guard_icir(*, mean: float, std: float) -> tuple[float | None, dict[str, Any]]:
    """Return (icir, guard_meta). icir=None when blocked; guard_meta empty when ok."""
    guard: dict[str, Any] = {}
    if not math.isfinite(std) or std < ICIR_STD_EPS:
        guard["icir_blocked"] = "zero_variance"
        guard["ic_std"] = std
        return None, guard
    icir = mean / std
    if not math.isfinite(icir) or abs(icir) > ICIR_ABS_MAX:
        guard["icir_blocked"] = "outlier"
        guard["icir_raw"] = icir
        return None, guard
    return float(icir), guard


def metrics_from_ic_series(series: list[dict[str, Any]]) -> dict[str, Any]:
    """IC mean / ICIR / win-rate from daily IC series; ICIR may be None when blocked."""
    ics = [float(x["ic"]) for x in series if x.get("ic") is not None]
    if not ics:
        return {
            "ic": 0.0,
            "icir": None,
            "ic_win_rate": 0.0,
            "icir_guard": {"icir_blocked": "empty_series"},
        }
    mean = sum(ics) / len(ics)
    var = sum((x - mean) ** 2 for x in ics) / len(ics)
    std = math.sqrt(var)
    icir, guard = guard_icir(mean=mean, std=std)
    win = sum(1 for x in ics if x > 0) / len(ics)
    out: dict[str, Any] = {"ic": mean, "icir": icir, "ic_win_rate": win}
    if guard:
        out["icir_guard"] = guard
    return out
