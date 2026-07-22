"""Snapshot source field capabilities — EM full / Sina limited."""

from __future__ import annotations

from typing import Any

# Canonical source tags written to StockSnapshot.source
SOURCE_EM = "akshare.spot_em"
SOURCE_SINA = "akshare.spot_sina"

# Fields missing (or always null) on Sina spot board vs Eastmoney
LIMITED_FIELDS: tuple[str, ...] = (
    "turnover_rate",
    "pe",
    "pb",
    "total_market_cap",
    "industry",
)

LIMITED_FIELD_LABELS: dict[str, str] = {
    "turnover_rate": "换手率",
    "pe": "PE",
    "pb": "PB",
    "total_market_cap": "市值",
    "industry": "行业",
}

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


def is_limited_source(source: str | None) -> bool:
    s = (source or "").lower()
    return "sina" in s


def source_display_name(source: str | None) -> str:
    s = (source or "").lower()
    if "sina" in s:
        return "新浪"
    if "spot_em" in s or "eastmoney" in s:
        return "东财"
    if s.startswith("alphaflow.demo"):
        return "演示"
    return source or "未知"


def capabilities_for(source: str | None) -> dict[str, Any]:
    limited = is_limited_source(source)
    unsupported = list(LIMITED_FIELDS) if limited else []
    labels = [LIMITED_FIELD_LABELS[f] for f in unsupported]
    return {
        "source": source or "",
        "source_label": source_display_name(source),
        "limited": limited,
        "unsupported_fields": unsupported,
        "unsupported_labels": labels,
        "banner": (
            f"当前来源为{source_display_name(source)}，该源不提供"
            f"{'/'.join(labels)}数据；恢复东财连接后自动补全"
            if limited and labels
            else None
        ),
    }


def strip_unsupported_filters(
    filters: dict[str, Any],
    *,
    source: str | None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """
    Drop filters that cannot be applied on the current source.
    Returns (effective_filters, ignored[{key, label, reason}]).
    """
    if not is_limited_source(source):
        return dict(filters), []

    effective = dict(filters)
    ignored: list[dict[str, str]] = []
    for key in LIMITED_FILTER_KEYS:
        if key not in effective or effective[key] is None or effective[key] == "":
            continue
        field = _FILTER_KEY_TO_FIELD.get(key, key)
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
