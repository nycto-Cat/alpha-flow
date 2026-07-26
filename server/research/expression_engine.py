"""Qlib-style factor expression space + anti-lookahead validator."""

from __future__ import annotations

import re
from typing import Any

from server.research.alt_factors import (
    ALT_FAMILIES,
    alt_family_templates,
    expand_alt_candidates,
    is_alt_expression,
    parse_alt_expression,
)

# Families → example templates (qlib ops). N is positive lookback only.
FAMILY_TEMPLATES: dict[str, list[str]] = {
    "price": [
        "Ref($close,{n})/$close - 1",
        "($close - Ref($close,{n})) / Ref($close,{n})",
        "Delta($close,{n})/$close",
        "($close/Ref($close,{n}) - 1)",
    ],
    "volume_price": [
        "Corr($close,$volume,{n})",
        "$volume / Mean($volume,{n})",
        "($close - Mean($close,{n})) / Std($close,{n}) * ($volume/Mean($volume,{n}))",
        "Corr(Delta($close,1),Delta($volume,1),{n})",
    ],
    "volatility": [
        "Std($close,{n})/$close",
        "Std(Delta($close,1),{n})",
        "Mean(Abs(Delta($close,1)),{n})/$close",
    ],
    "ma": [
        "Mean($close,{n})/$close",
        "$close/Mean($close,{n}) - 1",
        "(Mean($close,{n}) - Mean($close,{m})) / $close",
    ],
    "valuation": [
        "$pe",
        "1/$pe",
        "$pb",
        "1/$pb",
        "$pe/$pb",
    ],
}

# Merge alt-data family templates (Alt.Op(N) forms — not format() based)
FAMILY_TEMPLATES.update(alt_family_templates())

ALLOWED_FUNCS = {
    "Ref",
    "Delta",
    "Mean",
    "Std",
    "Sum",
    "Max",
    "Min",
    "Abs",
    "Corr",
    "Cov",
    "EMA",
    "WMA",
    "Rank",
    "Sign",
    "Log",
    "Power",
    "Greater",
    "Less",
    "If",
    # Alt-data ops (validated via parse_alt_expression)
    "SentimentMomentum",
    "AnnouncementShock",
    "GraphHeat",
    "MoneyFlow",
    "FlowPriceCorr",
    "NetInflowRatio",
    "InflowStreak",
    "MainNetRatio",
    "Alt",
}

ALLOWED_FIELDS = {
    "$close",
    "$open",
    "$high",
    "$low",
    "$volume",
    "$vwap",
    "$amount",
    "$factor",
    "$pe",
    "$pb",
    "$turnover",
}

# Future / lookahead patterns (qlib: Ref(x, -k) looks ahead k days)
_FUTURE_REF = re.compile(r"\bRef\s*\(\s*[^,]+,\s*-\s*\d+", re.I)
_FUTURE_SHIFT = re.compile(r"\b(?:Shift|shift)\s*\(\s*[^,]+,\s*-\s*\d+", re.I)
_NEG_WINDOW = re.compile(
    r"\b(?:Mean|Std|Sum|Max|Min|EMA|WMA|Corr|Cov|Delta)\s*\([^)]*,\s*-\s*\d+",
    re.I,
)
_IDENT = re.compile(r"\$[a-zA-Z_][a-zA-Z0-9_]*|[A-Za-z_][A-Za-z0-9_]*")


def list_families() -> list[str]:
    return list(FAMILY_TEMPLATES.keys())


def expand_family_candidates(family: str, *, count: int = 10) -> list[dict[str, Any]]:
    """Deterministic template expansion (LLM-free fallback / seed pool)."""
    fam = (family or "price").strip().lower()
    # Alt families: fixed Alt.Op(N) templates (no {n} format)
    if fam in ALT_FAMILIES or fam in ("alt", "alt_data"):
        return expand_alt_candidates("all" if fam in ("alt", "alt_data") else fam, count=count)

    if fam in ("all", "*"):
        templates: list[tuple[str, str]] = []
        for f, ts in FAMILY_TEMPLATES.items():
            if f in ALT_FAMILIES:
                continue  # appended via expand_alt_candidates below
            for t in ts:
                templates.append((f, t))
    else:
        ts = FAMILY_TEMPLATES.get(fam) or FAMILY_TEMPLATES["price"]
        templates = [(fam, t) for t in ts]

    windows = [5, 10, 20, 30, 60]
    out: list[dict[str, Any]] = []
    i = 0
    # Reserve ~30% slots for alt when expanding "all"
    alt_budget = max(0, count // 3) if fam in ("all", "*") else 0
    price_budget = count - alt_budget
    while len(out) < price_budget and i < count * 8 and templates:
        f, tmpl = templates[i % len(templates)]
        if "{n}" not in tmpl and not tmpl.startswith("Alt."):
            # valuation literals etc.
            expr = tmpl
            rationale = f"家族 {f}：经典估值结构假设"
        elif tmpl.startswith("Alt."):
            expr = tmpl
            rationale = f"另类家族 {f}"
        else:
            n = windows[i % len(windows)]
            m = windows[(i + 2) % len(windows)]
            if m == n:
                m = windows[(i + 3) % len(windows)]
            expr = tmpl.format(n=n, m=m)
            rationale = f"家族 {f}：窗口 N={n}" + (f" M={m}" if "{m}" in tmpl else "") + " 的经典量价/价格结构假设"
        v = validate_expression(expr)
        if v["ok"]:
            out.append(
                {
                    "expression": expr,
                    "family": f,
                    "rationale": rationale,
                    "source": "template",
                }
            )
        i += 1
    if alt_budget > 0:
        out.extend(expand_alt_candidates("all", count=alt_budget))
    # de-dup expressions
    seen: set[str] = set()
    uniq: list[dict[str, Any]] = []
    for c in out:
        e = c["expression"]
        if e in seen:
            continue
        seen.add(e)
        uniq.append(c)
    return uniq[:count]


def validate_expression(expression: str) -> dict[str, Any]:
    """Validate qlib-like expression; reject future functions / unknown ops."""
    expr = (expression or "").strip()
    if not expr:
        return {"ok": False, "error": "空表达式", "expression": expr}
    if len(expr) > 512:
        return {"ok": False, "error": "表达式过长", "expression": expr}

    # Alt-data expressions: dedicated parser (whitelist ops + positive window)
    if expr.startswith("Alt.") or is_alt_expression(expr):
        parsed = parse_alt_expression(expr)
        if not parsed:
            return {
                "ok": False,
                "error": (
                    "非法另类因子表达式（期望 Alt.SentimentMomentum|AnnouncementShock|"
                    "GraphHeat|MoneyFlow|FlowPriceCorr|NetInflowRatio|InflowStreak|MainNetRatio(N)）"
                ),
                "expression": expr,
            }
        return {
            "ok": True,
            "error": None,
            "expression": parsed["expression"],
            "fields": [],
            "alt": parsed,
        }

    if _FUTURE_REF.search(expr) or _FUTURE_SHIFT.search(expr):
        return {
            "ok": False,
            "error": "禁止未来函数：Ref/Shift 负向窗口会引用 T+1 及之后数据",
            "expression": expr,
        }
    if _NEG_WINDOW.search(expr):
        return {
            "ok": False,
            "error": "禁止负向窗口：Mean/Std/Corr 等窗口必须为正整数",
            "expression": expr,
        }

    # Disallow bare negative lookbehinds like Ref($close,-1) with optional spaces already caught;
    # also catch Ref($close,- 1) variants via generic scan of ,\s*-\d inside call-like forms
    if re.search(r",\s*-\s*\d+", expr):
        return {
            "ok": False,
            "error": "禁止负整数参数（疑似未来引用）",
            "expression": expr,
        }

    tokens = _IDENT.findall(expr)
    unknown_funcs: list[str] = []
    unknown_fields: list[str] = []
    for tok in tokens:
        if tok.startswith("$"):
            if tok not in ALLOWED_FIELDS:
                unknown_fields.append(tok)
            continue
        # function name if followed by '('
        if re.search(rf"\b{re.escape(tok)}\s*\(", expr):
            if tok not in ALLOWED_FUNCS:
                unknown_funcs.append(tok)

    if unknown_funcs:
        return {
            "ok": False,
            "error": f"未知算子: {', '.join(sorted(set(unknown_funcs)))}",
            "expression": expr,
        }
    if unknown_fields:
        return {
            "ok": False,
            "error": f"未知字段: {', '.join(sorted(set(unknown_fields)))}（估值类需数据集含 $pe/$pb）",
            "expression": expr,
        }

    # balanced parentheses
    bal = 0
    for ch in expr:
        if ch == "(":
            bal += 1
        elif ch == ")":
            bal -= 1
            if bal < 0:
                return {"ok": False, "error": "括号不匹配", "expression": expr}
    if bal != 0:
        return {"ok": False, "error": "括号不匹配", "expression": expr}

    return {"ok": True, "error": None, "expression": expr, "fields": sorted({t for t in tokens if t.startswith("$")})}
