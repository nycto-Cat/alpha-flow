"""Server-side ranking set ops (intersection) — no LLM inference."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any


def _sym(raw: Any) -> str | None:
    s = str(raw or "").strip()
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else None


def extract_flow_map(flow_data: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    data = flow_data or {}
    items = data.get("top") or data.get("items") or data.get("bottom") or []
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(items, list):
        return out
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        sym = _sym(it.get("scope_key") or it.get("symbol"))
        if not sym:
            continue
        row = dict(it)
        row.setdefault("flow_rank", i + 1)
        out[sym] = row
    return out


def extract_composite_map(comp_data: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    data = comp_data or {}
    out: dict[str, dict[str, Any]] = {}
    for it in list(data.get("long") or []) + list(data.get("short") or []):
        if not isinstance(it, dict):
            continue
        sym = _sym(it.get("symbol"))
        if not sym:
            continue
        out[sym] = dict(it)
    return out


def compute_flow_composite_intersection(
    flow_data: dict[str, Any] | None,
    composite_data: dict[str, Any] | None,
    *,
    flow_asof: str | None = None,
    composite_asof: str | None = None,
) -> dict[str, Any]:
    """Intersect flow ∩ composite by symbol.

    Missing pool detail → computable=False, reason=无法计算（缺少X明细）, no count claim.
    Both present with empty ∩ → computable=True, count=0, sizes reported.
    """
    flow_ok = bool(flow_data) and not (
        flow_data.get("error") or flow_data.get("skipped") is True
    )
    comp_ok = bool(composite_data) and not (
        composite_data.get("error")
        or composite_data.get("skipped") is True
        or composite_data.get("ok") is False
    )

    flow_map = extract_flow_map(flow_data) if flow_ok else {}
    score_map = extract_composite_map(composite_data) if comp_ok else {}

    flow_asof = flow_asof or (flow_data or {}).get("data_asof") or (flow_data or {}).get("end")
    composite_asof = (
        composite_asof
        or (composite_data or {}).get("date")
        or (composite_data or {}).get("data_asof")
    )

    missing: list[str] = []
    if not flow_ok or not flow_map:
        missing.append("资金流入排行明细")
    if not comp_ok or not score_map:
        missing.append("因子打分排行明细")

    if missing:
        reason = f"无法计算（缺少{'、'.join(missing)}）"
        return {
            "ok": True,
            "computable": False,
            "kind": "flow_composite_intersection",
            "reason": reason,
            "count": None,
            "items": [],
            "flow_count": len(flow_map),
            "composite_count": len(score_map),
            "flow_asof": flow_asof,
            "composite_asof": composite_asof,
            "missing": missing,
        }

    common = sorted(
        set(flow_map) & set(score_map),
        key=lambda s: float(score_map[s].get("score") or 0),
        reverse=True,
    )
    rows: list[dict[str, Any]] = []
    for sym in common[:50]:
        f = flow_map[sym]
        c = score_map[sym]
        net = float(f.get("net_inflow") or 0)
        tmv = f.get("total_market_cap")
        if tmv is None:
            tmv = c.get("total_market_cap")
        rows.append(
            {
                "symbol": sym,
                "name": c.get("name") or f.get("name"),
                "industry": c.get("industry") or f.get("industry"),
                "latest_close": (
                    c.get("latest_close")
                    if c.get("latest_close") is not None
                    else (c.get("last") if c.get("last") is not None else f.get("latest_close"))
                ),
                "snapshot_time": c.get("snapshot_time") or f.get("snapshot_time"),
                "score": c.get("score"),
                "composite_rank": c.get("rank"),
                "flow_rank": f.get("flow_rank"),
                "net_inflow": net,
                "net_inflow_yi": round(net / 1e8, 4),
                "total_market_cap": tmv,
                "total_market_cap_yi": (
                    round(float(tmv) / 1e8, 2) if tmv is not None else f.get("total_market_cap_yi")
                ),
                "method_label": f.get("method_label"),
                "has_estimate": f.get("has_estimate"),
                "side": c.get("side") or "long",
            }
        )

    return {
        "ok": True,
        "computable": True,
        "kind": "flow_composite_intersection",
        "reason": None,
        "count": len(rows),
        "items": rows,
        "flow_count": len(flow_map),
        "composite_count": len(score_map),
        "flow_asof": flow_asof,
        "composite_asof": composite_asof,
        "missing": [],
    }


def summarize_intersection(data: dict[str, Any]) -> str:
    if not data.get("computable"):
        return str(data.get("reason") or "无法计算（缺少排行明细）")
    n = int(data.get("count") or 0)
    fc = int(data.get("flow_count") or 0)
    cc = int(data.get("composite_count") or 0)
    fas = data.get("flow_asof") or "—"
    cas = data.get("composite_asof") or "—"
    items = data.get("items") or []
    head = "、".join(
        f"{r.get('symbol')}(分={r.get('score')},净流入={r.get('net_inflow_yi')}亿/"
        f"{r.get('method_label') or '—'})"
        for r in items[:5]
    )
    note = (
        f"资金流入∩因子打分交集 {n} 只（流入榜 {fc} / 因子榜 {cc}）；"
        f"流入截至 {fas}，因子截至 {cas}"
    )
    if head:
        note += f"；前五：{head}"
    note += "。按因子分降序；得分均为 z 量纲。"
    return note


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
