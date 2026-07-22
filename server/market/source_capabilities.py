"""Snapshot source field capabilities — EM full / TX partial / Sina limited."""

from __future__ import annotations

from typing import Any

# Canonical source tags written to StockSnapshot.source
SOURCE_EM = "akshare.spot_em"
SOURCE_TX = "akshare.spot_tx"
SOURCE_SINA = "akshare.spot_sina"

# Fields missing on Sina spot board vs Eastmoney
SINA_UNSUPPORTED: tuple[str, ...] = (
    "turnover_rate",
    "pe",
    "pb",
    "total_market_cap",
    "industry",
)

# Tencent: has price/vol/turnover_rate/PE/mcap — missing PB & industry (until enriched)
TX_BASE_UNSUPPORTED: tuple[str, ...] = (
    "pb",
    "industry",
)

LIMITED_FIELD_LABELS: dict[str, str] = {
    "turnover_rate": "换手率",
    "pe": "市盈率(PE)",
    "pb": "市净率(PB)",
    "total_market_cap": "总市值",
    "industry": "行业",
}

# Backward-compat alias
LIMITED_FIELDS = SINA_UNSUPPORTED

# API / tool filter keys that depend on LIMITED_FIELDS
LIMITED_FILTER_KEYS: tuple[str, ...] = (
    "turnover_rate_min",
    "turnover_rate_max",
    "market_cap_min",
    "market_cap_max",
    "pe_min",
    "pe_max",
    "pb_min",
    "pb_max",
    "industry",
)

_FILTER_KEY_TO_FIELD: dict[str, str] = {
    "turnover_rate_min": "turnover_rate",
    "turnover_rate_max": "turnover_rate",
    "market_cap_min": "total_market_cap",
    "market_cap_max": "total_market_cap",
    "pe_min": "pe",
    "pe_max": "pe",
    "pb_min": "pb",
    "pb_max": "pb",
    "industry": "industry",
}


def classify_source(source: str | None) -> str:
    s = (source or "").lower()
    if "sina" in s:
        return "sina"
    if "spot_tx" in s or "tencent" in s or "gtimg" in s:
        return "tx"
    if "spot_em" in s or "eastmoney" in s:
        return "em"
    if s.startswith("alphaflow.demo"):
        return "demo"
    return "unknown"


def is_limited_source(source: str | None) -> bool:
    return classify_source(source) in {"sina", "tx"}


def source_display_name(source: str | None) -> str:
    kind = classify_source(source)
    if kind == "sina":
        return "新浪"
    if kind == "tx":
        return "腾讯"
    if kind == "em":
        return "东财"
    if kind == "demo":
        return "演示"
    return source or "未知"


def capabilities_for(
    source: str | None,
    *,
    pb_coverage: float | None = None,
    industry_coverage: float | None = None,
    pe_coverage: float | None = None,
    turnover_coverage: float | None = None,
    mcap_coverage: float | None = None,
) -> dict[str, Any]:
    """
    Dynamic capabilities by source.
    Coverage floats in [0,1] — when >= 0.3, field is considered enriched / available.
    """
    kind = classify_source(source)
    unsupported: list[str] = []
    field_notes: dict[str, str] = {}
    cov_ok = 0.3

    def _lift(field: str, cov: float | None, note: str) -> None:
        nonlocal unsupported
        if cov is not None and cov >= cov_ok and field in unsupported:
            unsupported = [f for f in unsupported if f != field]
            field_notes[field] = note

    if kind == "sina":
        unsupported = list(SINA_UNSUPPORTED)
        _lift("pb", pb_coverage, "computed")
        _lift("pe", pe_coverage, "enriched")
        _lift("turnover_rate", turnover_coverage, "tx_enrich")
        _lift("total_market_cap", mcap_coverage, "tx_enrich")
        _lift("industry", industry_coverage, "mapped")
    elif kind == "tx":
        unsupported = list(TX_BASE_UNSUPPORTED)
        _lift("pb", pb_coverage, "computed")
        _lift("industry", industry_coverage, "mapped")
    # em / demo / unknown → no unsupported

    labels = [LIMITED_FIELD_LABELS[f] for f in unsupported if f in LIMITED_FIELD_LABELS]
    banner = None
    if kind == "tx":
        banner = (
            "当前来源为腾讯，市净率(PB)/行业为补充计算或映射，东财恢复后为官方口径"
            if ("pb" in unsupported or "industry" in unsupported or field_notes)
            else "当前来源为腾讯（市净率(PB)/行业已补充），东财恢复后为官方口径"
        )
    elif kind == "sina":
        if unsupported:
            banner = (
                f"当前来源为新浪，缺失{'/'.join(labels)}正通过腾讯报价与财务接口后台补全；"
                "东财恢复后为官方口径"
            )
        else:
            banner = "当前来源为新浪（字段已补充），东财恢复后为官方口径"

    return {
        "source": source or "",
        "source_label": source_display_name(source),
        "limited": bool(unsupported) or kind in {"tx", "sina"},
        "unsupported_fields": unsupported,
        "unsupported_labels": labels,
        "field_notes": field_notes,
        "banner": banner,
        "pb_coverage": pb_coverage,
        "industry_coverage": industry_coverage,
        "pe_coverage": pe_coverage,
        "turnover_coverage": turnover_coverage,
        "mcap_coverage": mcap_coverage,
    }


def strip_unsupported_filters(
    filters: dict[str, Any],
    *,
    source: str | None,
    capabilities: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """
    Drop filters that cannot be applied on the current source.
    Returns (effective_filters, ignored[{key, label, reason}]).
    """
    caps = capabilities if capabilities is not None else capabilities_for(source)
    blocked = set(caps.get("unsupported_fields") or [])
    if not blocked:
        return dict(filters), []

    effective = dict(filters)
    ignored: list[dict[str, str]] = []
    for key in LIMITED_FILTER_KEYS:
        if key not in effective or effective[key] is None or effective[key] == "":
            continue
        field = _FILTER_KEY_TO_FIELD.get(key, key)
        if field not in blocked:
            continue
        label = LIMITED_FIELD_LABELS.get(field, key)
        ignored.append(
            {
                "key": key,
                "field": field,
                "label": label,
                "reason": "因数据源降级未生效",
            }
        )
        effective.pop(key, None)
    return effective, ignored
