"""Board / limit helpers for A-share quote enrichment."""

from __future__ import annotations

import re
from typing import Any


def board_label(symbol: str) -> str:
    """主板 / 创业板 / 科创板 / 北交所 by code prefix."""
    code = re.search(r"(\d{6})", str(symbol) or "")
    c = code.group(1) if code else str(symbol or "")
    if not c:
        return "未知"
    if c.startswith(("688", "689")):
        return "科创板"
    if c.startswith(("300", "301")):
        return "创业板"
    if c.startswith(("8", "4")) or c.startswith("92"):
        return "北交所"
    if c.startswith(("60", "00")):
        return "主板"
    return "A股"


def is_st_name(name: str | None) -> bool:
    """ST / *ST / S*ST 等风险警示股（名称含 ST）。"""
    n = str(name or "").upper().replace(" ", "").replace("＊", "*")
    return "ST" in n


def limit_pct(symbol: str, name: str | None = None) -> float:
    """Daily limit percentage：ST ±5%；创业/科创 ±20%；北交所 ±30%；主板 ±10%。"""
    if is_st_name(name):
        return 0.05
    label = board_label(symbol)
    if label in {"创业板", "科创板"}:
        return 0.20
    if label == "北交所":
        return 0.30
    return 0.10


def calc_limit_prices(
    prev_close: float | None,
    symbol: str,
    name: str | None = None,
) -> tuple[float | None, float | None]:
    if prev_close is None or prev_close <= 0:
        return None, None
    pct = limit_pct(symbol, name)
    up = round(prev_close * (1 + pct) + 1e-8, 2)
    down = round(prev_close * (1 - pct) + 1e-8, 2)
    return up, down


_TICK = 0.011  # 价格比较容差（分）


def _near(a: float, b: float, tol: float = _TICK) -> bool:
    return abs(float(a) - float(b)) <= tol


def detect_limit_state(
    *,
    symbol: str,
    name: str | None = None,
    high: float | None,
    low: float | None,
    close: float | None,
    prev_close: float | None,
) -> str | None:
    """封板状态：sealed_all_day（一字）| sealed（触板收盘封住）| None。"""
    if close is None or prev_close is None or high is None or low is None:
        return None
    if float(prev_close) <= 0 or float(close) <= 0:
        return None
    limit_up, _ = calc_limit_prices(float(prev_close), symbol, name)
    if limit_up is None:
        return None
    if not _near(float(close), float(limit_up)):
        return None
    h, lo, c = float(high), float(low), float(close)
    if _near(h, c) and _near(lo, c):
        return "sealed_all_day"
    if _near(h, c) and lo < c - _TICK:
        return "sealed"
    return None


LIMIT_RELIABILITY_NOTE = "一字/封板日：成交机械计为流出，主力净额参考价值低"
SEALED_DIVERGENCE_NOTE = "炸板历史未知，信号可信度中等"


def calc_amplitude(high: float | None, low: float | None, prev_close: float | None) -> float | None:
    if high is None or low is None or not prev_close:
        return None
    return round((high - low) / prev_close * 100, 4)


def calc_avg_price(amount: float | None, volume: float | None) -> float | None:
    """amount in 元, volume in 股."""
    if amount is None or volume is None or volume <= 0:
        return None
    return round(amount / volume, 4)


def calc_weibi(bids: list[dict[str, Any]], asks: list[dict[str, Any]]) -> float | None:
    """委比 = (买盘量 - 卖盘量) / (买盘量 + 卖盘量) * 100."""
    bv = sum(float(x.get("volume") or 0) for x in bids)
    av = sum(float(x.get("volume") or 0) for x in asks)
    tot = bv + av
    if tot <= 0:
        return None
    return round((bv - av) / tot * 100, 2)


def field_meta(
    value: Any,
    *,
    source: str,
    data_asof: str | None,
    missing_reason: str | None = None,
) -> dict[str, Any]:
    """Per-field provenance wrapper used by overview / UI."""
    missing = value is None or value == "" or value == {}
    return {
        "value": None if missing else value,
        "source": source,
        "data_asof": data_asof,
        "missing": missing,
        "missing_reason": missing_reason if missing else None,
    }


def annotate_quote_fields(
    data: dict[str, Any],
    *,
    source: str,
    data_asof: str | None,
    missing_map: dict[str, str] | None = None,
    field_sources: dict[str, str] | None = None,
    field_asof: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Attach ``fields`` map with source+asof for each display key."""
    missing_map = missing_map or {}
    field_sources = field_sources or {}
    field_asof = field_asof or {}
    keys = [
        "last",
        "change_pct",
        "open",
        "prev_close",
        "high",
        "low",
        "avg_price",
        "amplitude",
        "turnover_rate",
        "volume_ratio",
        "volume",
        "amount",
        "inner_vol",
        "outer_vol",
        "pe",
        "pe_ttm",
        "pe_static",
        "pb",
        "ps_ttm",
        "total_market_cap",
        "circ_market_cap",
        "high_52w",
        "low_52w",
        "limit_up",
        "limit_down",
        "weibi",
        "bid_ask",
        "industry",
    ]
    fields: dict[str, Any] = {}
    for k in keys:
        reason = missing_map.get(k)
        val = data.get(k)
        if k == "bid_ask":
            ba = val if isinstance(val, dict) else {}
            empty_ba = not (ba.get("bids") or ba.get("asks"))
            if reason is None and empty_ba:
                reason = "当前数据源未提供五档盘口"
            fields[k] = field_meta(
                None if empty_ba else val,
                source=field_sources.get(k, source),
                data_asof=field_asof.get(k, data_asof),
                missing_reason=reason,
            )
            continue
        if reason is None and (val is None or val == ""):
            reason = "当前数据源未提供该字段"
        fields[k] = field_meta(
            val,
            source=field_sources.get(k, source),
            data_asof=field_asof.get(k, data_asof),
            missing_reason=reason,
        )
    data = dict(data)
    data["fields"] = fields
    data["board"] = board_label(str(data.get("symbol") or ""))
    return data


# Keys safe to fill from Tencent when primary (EM) omits them
TX_BACKFILL_KEYS = (
    "inner_vol",
    "outer_vol",
    "total_market_cap",
    "circ_market_cap",
    "high_52w",
    "low_52w",
    "weibi",
    "turnover_rate",
    "volume_ratio",
    "avg_price",
    "amplitude",
    "pe_ttm",
    "pe_static",
    "pb",
    "limit_up",
    "limit_down",
)


def backfill_quote_from_tencent(
    data: dict[str, Any],
    *,
    tencent: dict[str, Any],
    asof: str | None,
) -> tuple[dict[str, Any], dict[str, str], dict[str, str | None]]:
    """Fill missing panel fields from Tencent; return field_sources / field_asof overlays."""
    field_sources: dict[str, str] = {}
    field_asof: dict[str, str | None] = {}
    out = dict(data)
    tag = "tencent.gtimg"
    for k in TX_BACKFILL_KEYS:
        if out.get(k) is None and tencent.get(k) is not None:
            out[k] = tencent[k]
            field_sources[k] = tag
            field_asof[k] = asof
    ba = out.get("bid_ask") if isinstance(out.get("bid_ask"), dict) else {}
    if not (ba.get("bids") or ba.get("asks")):
        tba = tencent.get("bid_ask") if isinstance(tencent.get("bid_ask"), dict) else {}
        if tba.get("bids") or tba.get("asks"):
            out["bid_ask"] = tba
            field_sources["bid_ask"] = tag
            field_asof["bid_ask"] = asof
            if out.get("weibi") is None and tencent.get("weibi") is not None:
                out["weibi"] = tencent["weibi"]
                field_sources["weibi"] = tag
                field_asof["weibi"] = asof
    return out, field_sources, field_asof
