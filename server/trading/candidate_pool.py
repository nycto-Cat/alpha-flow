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


def _flow_direction(net: float | None) -> str:
    if net is None:
        return "无数据"
    if net > 0:
        return "流入"
    if net < 0:
        return "流出"
    return "无数据"


def build_candidate_pool(bundle: dict[str, Any]) -> dict[str, Any]:
    """
    candidate = rank_by_composite(top_n=20)
                ∩ 资金流非流出
                ∩ 无背离警示

    Returns {items: [{symbol, score, rank, name, ...}], symbols: set-as-list, meta}.
    Missing enrichment fields are null — never fabricated; missing fields never drop a name.
    """
    comp_data = ((bundle.get("rank_by_composite") or {}).get("data") or {})
    long_rows = [x for x in (comp_data.get("long") or []) if isinstance(x, dict)]

    flow_data = ((bundle.get("capital_flow_rank") or {}).get("data") or {})
    flow_top = [x for x in (flow_data.get("top") or flow_data.get("items") or []) if isinstance(x, dict)]
    flow_bottom = [x for x in (flow_data.get("bottom") or []) if isinstance(x, dict)]

    # Outflow set: bottom list + any top/item with net_inflow < 0
    outflow: set[str] = set()
    inflow_nonneg: set[str] = set()
    flow_net_by_sym: dict[str, float | None] = {}
    for item in flow_bottom:
        s = _sym_of(item)
        if s:
            outflow.add(s)
            flow_net_by_sym[s] = _net_inflow(item)
    for item in flow_top:
        s = _sym_of(item)
        if not s:
            continue
        ni = _net_inflow(item)
        flow_net_by_sym[s] = ni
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
        if flow_available:
            if code in outflow:
                rejected.append({"symbol": code, "reason": "资金流出", "score": score_f})
                continue
        if code in warned:
            rejected.append({"symbol": code, "reason": "背离警示", "score": score_f})
            continue

        mcap = row.get("market_cap")
        if mcap is None:
            mcap = row.get("total_market_cap")
        try:
            mcap_f = float(mcap) if mcap is not None else None
        except (TypeError, ValueError):
            mcap_f = None
        circ = row.get("circ_market_cap")
        try:
            circ_f = float(circ) if circ is not None else None
        except (TypeError, ValueError):
            circ_f = None
        pe = row.get("pe")
        try:
            pe_f = float(pe) if pe is not None else None
        except (TypeError, ValueError):
            pe_f = None
        pb = row.get("pb")
        try:
            pb_f = float(pb) if pb is not None else None
        except (TypeError, ValueError):
            pb_f = None

        if code in flow_net_by_sym:
            net = flow_net_by_sym[code]
        else:
            net = None
        direction = _flow_direction(net)

        fm = row.get("fields_missing")
        fields_missing = list(fm) if isinstance(fm, list) else None

        items.append(
            {
                "symbol": code,
                "score": score_f,
                "rank": row.get("rank"),
                "name": row.get("name"),
                "industry": row.get("industry"),
                "latest_close": row.get("latest_close") or row.get("last"),
                "view": row.get("view"),
                "market_cap": mcap_f,
                "circ_market_cap": circ_f,
                "pe": pe_f,
                "pb": pb_f,
                "support_ma5": row.get("support_ma5"),
                "fields_missing": fields_missing,
                "net_inflow": net,
                "flow_direction": direction,
            }
        )

    items.sort(key=lambda x: (-float(x.get("score") or 0), str(x.get("symbol"))))
    symbols = [str(x["symbol"]) for x in items]
    industry_n = sum(1 for x in items if x.get("industry"))
    mcap_n = sum(1 for x in items if x.get("market_cap") is not None)
    flow_n = sum(1 for x in items if x.get("flow_direction") != "无数据")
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
            "industry_n": industry_n,
            "mcap_n": mcap_n,
            "flow_n": flow_n,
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
