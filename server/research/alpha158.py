"""Qlib Alpha158 factor catalog helpers."""

from __future__ import annotations

import re
from typing import Any

# qlib internal groups → Chinese labels
FAMILY_LABELS: dict[str, str] = {
    "KBAR": "K线形态",
    "Price": "价格",
    "Volume": "成交量",
    "Rolling": "滚动统计",
}

KBAR_NAMES = {
    "KMID",
    "KLEN",
    "KMID2",
    "KUP",
    "KUP2",
    "KLOW",
    "KLOW2",
    "KSFT",
    "KSFT2",
}

VOLUME_PREFIXES = (
    "VOLUME",
    "VMA",
    "VSTD",
    "WVMA",
    "VSUMP",
    "VSUMN",
    "VSUMD",
    "VROC",
)

PRICE_BASES = ("OPEN", "HIGH", "LOW", "CLOSE", "VWAP")

# Required base fields for Alpha158
ALPHA158_FIELDS = ("$open", "$high", "$low", "$close", "$volume", "$amount", "$vwap")


def classify_family(name: str) -> str:
    n = (name or "").strip().upper()
    if n in KBAR_NAMES:
        return "KBAR"
    base = re.sub(r"\d+$", "", n)
    if base in PRICE_BASES:
        return "Price"
    if any(n.startswith(p) for p in VOLUME_PREFIXES):
        return "Volume"
    return "Rolling"


def describe_factor(name: str, expression: str, family: str) -> str:
    """Generate Chinese description: meaning + common interpretation."""
    n = name.upper()
    fam_zh = FAMILY_LABELS.get(family, family)
    window_m = re.search(r"(\d+)$", n)
    w = window_m.group(1) if window_m else None
    base = re.sub(r"\d+$", "", n)

    tips: dict[str, str] = {
        "KMID": "实体相对开盘的涨跌幅度，衡量当日多空力量对比。",
        "KLEN": "振幅相对开盘，波动越大信号越嘈杂。",
        "KMID2": "实体占全天振幅比例，反映趋势纯度。",
        "KUP": "上影线相对开盘，提示上方抛压。",
        "KUP2": "上影线占振幅比例，长上影常伴冲高回落。",
        "KLOW": "下影线相对开盘，提示下方支撑。",
        "KLOW2": "下影线占振幅比例，长下影常伴探底回升。",
        "KSFT": "收盘在高低点间的相对位置（相对开盘标准化）。",
        "KSFT2": "收盘在振幅中的位置，偏高偏多、偏低偏空。",
        "OPEN": "开盘价相对最新收盘，刻画缺口与开盘强弱。",
        "HIGH": "最高价相对收盘，刻画日内冲高力度。",
        "LOW": "最低价相对收盘，刻画日内回撤。",
        "CLOSE": "历史收盘相对最新收盘（价格位置）。",
        "VWAP": "成交量加权均价相对收盘，量价背离常用。",
        "ROC": "价格变化率（过去 N 日收盘 / 现价），动量/反转核心。",
        "MA": "收盘均线相对现价，趋势与超买超卖参考。",
        "STD": "收盘波动率（滚动标准差 / 现价），风险与挤压。",
        "BETA": "相对市场的滚动 Beta，系统性风险暴露。",
        "RSQR": "价格回归拟合优度，趋势稳健性。",
        "RESI": "价格回归残差，偏离均值程度。",
        "MAX": "滚动最高价相对现价，距离前高。",
        "MIN": "滚动最低价相对现价，距离前低。",
        "QTLU": "上分位数相对现价，偏度/极端高位。",
        "QTLD": "下分位数相对现价，极端低位。",
        "RANK": "滚动分位秩，截面可比的相对强弱。",
        "RSV": "未成熟随机值，KDJ 类超买超卖。",
        "IMAX": "最高价出现距今天数，高点新鲜度。",
        "IMIN": "最低价出现距今天数，低点新鲜度。",
        "IMXD": "高低点时间差，波段结构。",
        "CORR": "价量滚动相关，量价配合/背离。",
        "CORD": "收益与量变化相关，放量涨跌特征。",
        "CNTP": "上涨日占比，趋势持续性。",
        "CNTN": "下跌日占比，弱势持续性。",
        "CNTD": "涨跌日差占比，净多空天数。",
        "SUMP": "上涨幅度占比，上涨贡献。",
        "SUMN": "下跌幅度占比，下跌贡献。",
        "SUMD": "涨跌幅度差占比，净动量。",
        "VMA": "成交量均线相对现量，量能趋势。",
        "VSTD": "成交量波动，放量异常。",
        "WVMA": "价格波动加权成交量均值，量价共振。",
        "VSUMP": "放量上涨占比。",
        "VSUMN": "放量下跌占比。",
        "VSUMD": "放量涨跌差，资金净流入近似。",
        "VROC": "成交量变化率，量能突变。",
        "VOLUME": "历史成交量相对今日量，缩量/放量位置。",
    }
    tip = tips.get(base) or tips.get(n) or f"{fam_zh}类技术因子，表达式刻画量价结构。"
    win_txt = f"窗口 {w} 日。" if w else ""
    return f"【{fam_zh}·{name}】{tip}{win_txt}表达式：{expression}"


def required_fields(expression: str) -> list[str]:
    found = sorted(set(re.findall(r"\$[a-zA-Z_]+", expression or "")))
    return found


def extract_alpha158() -> list[dict[str, Any]]:
    """Load all 158 factors from qlib Alpha158DL.get_feature_config()."""
    from qlib.contrib.data.loader import Alpha158DL

    fields, names = Alpha158DL.get_feature_config()
    out: list[dict[str, Any]] = []
    for name, expr in zip(names, fields, strict=True):
        family = classify_family(str(name))
        expression = str(expr)
        windows = [int(x) for x in re.findall(r"\b(\d+)\b", expression)]
        out.append(
            {
                "name": str(name),
                "expression": expression,
                "family": family,
                "family_label": FAMILY_LABELS.get(family, family),
                "windows": sorted(set(windows)),
                "description": describe_factor(str(name), expression, family),
                "required_fields": required_fields(expression),
            }
        )
    return out


def check_dataset_fields(needed: set[str] | None = None) -> dict[str, Any]:
    """Probe qlib dataset for Alpha158 base fields."""
    needed = needed or set(ALPHA158_FIELDS)
    present: set[str] = set()
    missing: set[str] = set()
    mode = "unknown"
    detail = ""
    try:
        from server.core.tools import run_tool
        from server.plugins.registry import get_plugins

        get_plugins(force=False)
        tr = run_tool(
            "query_dataset_features",
            {
                "instruments": "csi300",
                "fields": list(needed),
                "start": None,
                "end": None,
            },
        )
        mode = str((tr.data or {}).get("mode") or "unknown")
        panel = (tr.data or {}).get("panel") or []
        if panel:
            keys = set()
            for r in panel[:20]:
                keys.update(str(k) for k in r.keys())
            for f in needed:
                # field may appear as $vwap or vwap
                bare = f.lstrip("$")
                ok = f in keys or bare in keys
                # stub synthesizes missing $ fields as close/factor — treat stub as present for OHLCV only
                if ok:
                    # verify non-null values
                    vals = [r.get(f, r.get(bare)) for r in panel[:50]]
                    if any(v is not None for v in vals):
                        present.add(f)
                    else:
                        missing.add(f)
                else:
                    missing.add(f)
        else:
            missing = set(needed)
            detail = "empty panel"
        # On stub, amount/vwap may be filled with close — still "present" for demo
        if "stub" in mode:
            detail = "stub panel; amount/vwap may be synthetic"
    except Exception as exc:  # noqa: BLE001
        missing = set(needed)
        detail = str(exc)
    return {
        "mode": mode,
        "present": sorted(present),
        "missing": sorted(missing),
        "detail": detail,
        "ok": len(missing) == 0,
    }
