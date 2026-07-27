"""Build LLM candidate pool: composite ∩ non-outflow ∩ no divergence."""

from __future__ import annotations

from typing import Any

from server.market.symbol_sources import normalize_symbol


def _sym_of(item: dict[str, Any]) -> str:
    raw = item.get("symbol") or item.get("code") or item.get("key") or item.get("scope_key")
    return normalize_symbol(str(raw)) if raw else ""


def _net_inflow(item: dict[str, Any]) -> float | None:
    for k in ("net_inflow", "est_net_inflow", "net"):
        if item.get(k) is not None:
            try:
                return float(item[k])
            except (TypeError, ValueError):
                continue
    return None


def build_candidate_pool(bundle: dict[str, Any]) -> dict[str, Any]:
    """
    candidate = rank_by_composite(top_n=20)
                ∩ 资金流非流出
                ∩ 无背离警示

    Returns {items: [{symbol, score, rank, name, ...}], symbols: set-as-list, meta}.
    """
    comp_data = ((bundle.get("rank_by_composite") or {}).get("data") or {})
    long_rows = [x for x in (comp_data.get("long") or []) if isinstance(x, dict)]

    flow_data = ((bundle.get("capital_flow_rank") or {}).get("data") or {})
    flow_top = [x for x in (flow_data.get("top") or flow_data.get("items") or []) if isinstance(x, dict)]
    flow_bottom = [x for x in (flow_data.get("bottom") or []) if isinstance(x, dict)]

    # Outflow set: bottom list + any top/item with net_inflow < 0
    outflow: set[str] = set()
    inflow_nonneg: set[str] = set()
    for item in flow_bottom:
        s = _sym_of(item)
        if s:
            outflow.add(s)
    for item in flow_top:
        s = _sym_of(item)
        if not s:
            continue
        ni = _net_inflow(item)
        if ni is not None and ni < 0:
            outflow.add(s)
        else:
            # in top inflow list → treat as non-outflow
            inflow_nonneg.add(s)

    # If we have no flow data at all, do not filter by flow (fail-open on missing tool)
    flow_available = bool(flow_top or flow_bottom)

    div_data = ((bundle.get("flow_divergence") or {}).get("data") or {})
    warned: set[str] = set()
    for item in div_data.get("items") or []:
        if not isinstance(item, dict):
            continue
        s = _sym_of(item)
        if s:
            warned.add(s)

    items: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for row in long_rows:
        code = _sym_of(row)
        if not code:
            continue
        score = row.get("score")
        try:
            score_f = float(score) if score is not None else 0.0
        except (TypeError, ValueError):
            score_f = 0.0
        reasons: list[str] = []
        if flow_available:
            if code in outflow:
                reasons.append("资金流出")
            elif inflow_nonneg and code not in inflow_nonneg and code not in outflow:
                # Not in top inflow and not explicitly outflow — treat as非流入（排除）
                # User: 资金流非流出. Strict reading: exclude only outflow.
                # Keep names that are not in outflow set.
                pass
            if code in outflow:
                rejected.append({"symbol": code, "reason": "资金流出", "score": score_f})
                continue
        if code in warned:
            rejected.append({"symbol": code, "reason": "背离警示", "score": score_f})
            continue
        items.append(
            {
                "symbol": code,
                "score": score_f,
                "rank": row.get("rank"),
                "name": row.get("name"),
                "industry": row.get("industry"),
                "latest_close": row.get("latest_close") or row.get("last"),
                "view": row.get("view"),
            }
        )

    items.sort(key=lambda x: (-float(x.get("score") or 0), str(x.get("symbol"))))
    symbols = [str(x["symbol"]) for x in items]
    return {
        "items": items,
        "symbols": symbols,
        "count": len(items),
        "rejected": rejected[:40],
        "meta": {
            "composite_n": len(long_rows),
            "flow_available": flow_available,
            "outflow_n": len(outflow),
            "divergence_n": len(warned),
        },
    }


def clamp_quantity_pct(
    pct: float,
    *,
    min_pct: float = 5.0,
    max_pct: float = 40.0,
) -> tuple[float, bool, float]:
    """Return (clamped, was_clamped, original)."""
    original = float(pct)
    lo = float(min_pct)
    hi = float(max_pct)
    if hi < lo:
        hi = lo
    clamped = max(lo, min(hi, original))
    return clamped, abs(clamped - original) > 1e-9, original
