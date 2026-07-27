"""Local OHLCV expression evaluator (stub/offline path for mining)."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any


def _by_instrument(panel: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in panel:
        inst = str(row.get("instrument") or row.get("symbol") or "")
        groups[inst].append(row)
    for inst in groups:
        groups[inst].sort(key=lambda r: str(r.get("date") or ""))
    return groups


def _series(rows: list[dict[str, Any]], field: str) -> list[float]:
    key = field if field.startswith("$") else f"${field}"
    out: list[float] = []
    for r in rows:
        v = r.get(key)
        if v is None:
            v = r.get(field.lstrip("$"))
        try:
            out.append(float(v) if v is not None else float("nan"))
        except (TypeError, ValueError):
            out.append(float("nan"))
    return out


def _ref(xs: list[float], n: int) -> list[float]:
    n = abs(int(n))
    out = [float("nan")] * len(xs)
    for i in range(n, len(xs)):
        out[i] = xs[i - n]
    return out


def _delta(xs: list[float], n: int) -> list[float]:
    n = abs(int(n))
    out = [float("nan")] * len(xs)
    for i in range(n, len(xs)):
        if not math.isnan(xs[i]) and not math.isnan(xs[i - n]):
            out[i] = xs[i] - xs[i - n]
    return out


def _rolling(xs: list[float], n: int, fn: str) -> list[float]:
    n = max(1, abs(int(n)))
    out = [float("nan")] * len(xs)
    for i in range(n - 1, len(xs)):
        window = xs[i + 1 - n : i + 1]
        if any(math.isnan(x) for x in window):
            continue
        if fn == "mean":
            out[i] = sum(window) / n
        elif fn == "std":
            m = sum(window) / n
            out[i] = math.sqrt(sum((x - m) ** 2 for x in window) / n)
        elif fn == "sum":
            out[i] = sum(window)
        elif fn == "max":
            out[i] = max(window)
        elif fn == "min":
            out[i] = min(window)
        elif fn == "absmean":
            out[i] = sum(abs(x) for x in window) / n
    return out


def _corr(xs: list[float], ys: list[float], n: int) -> list[float]:
    n = max(2, abs(int(n)))
    out = [float("nan")] * len(xs)
    for i in range(n - 1, len(xs)):
        a = xs[i + 1 - n : i + 1]
        b = ys[i + 1 - n : i + 1]
        if any(math.isnan(x) or math.isnan(y) for x, y in zip(a, b, strict=True)):
            continue
        mx = sum(a) / n
        my = sum(b) / n
        num = sum((x - mx) * (y - my) for x, y in zip(a, b, strict=True))
        dx = math.sqrt(sum((x - mx) ** 2 for x in a))
        dy = math.sqrt(sum((y - my) ** 2 for y in b))
        out[i] = num / (dx * dy) if dx and dy else float("nan")
    return out


def _binop(a: list[float], b: list[float] | float, op: str) -> list[float]:
    out: list[float] = []
    for i, x in enumerate(a):
        y = b if isinstance(b, (int, float)) else b[i]
        if isinstance(y, float) and (math.isnan(x) or math.isnan(y)):
            out.append(float("nan"))
            continue
        if op == "+":
            out.append(x + float(y))
        elif op == "-":
            out.append(x - float(y))
        elif op == "*":
            out.append(x * float(y))
        elif op == "/":
            out.append(x / float(y) if float(y) else float("nan"))
        else:
            out.append(float("nan"))
    return out


def _eval_expr_series(rows: list[dict[str, Any]], expr: str) -> list[float]:
    """Very small recursive-descent style via regex rewrites for supported templates."""
    e = expr.strip()

    # Direct field
    if e in ("$close", "$open", "$high", "$low", "$volume", "$pe", "$pb", "$factor", "$vwap", "$turnover"):
        return _series(rows, e)

    # Ref($close,N)
    m = re.fullmatch(r"Ref\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)", e, re.I)
    if m:
        return _ref(_series(rows, m.group(1)), int(m.group(2)))

    # Delta($close,N)
    m = re.fullmatch(r"Delta\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)", e, re.I)
    if m:
        return _delta(_series(rows, m.group(1)), int(m.group(2)))

    # Mean/Std($close,N)
    m = re.fullmatch(r"(Mean|Std|Sum|Max|Min)\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)", e, re.I)
    if m:
        return _rolling(_series(rows, m.group(2)), int(m.group(3)), m.group(1).lower())

    # Mean(Abs(Delta($close,1)),N)
    m = re.fullmatch(
        r"Mean\(\s*Abs\(\s*Delta\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*\)\s*,\s*(\d+)\s*\)",
        e,
        re.I,
    )
    if m:
        dlt = _delta(_series(rows, m.group(1)), int(m.group(2)))
        absed = [abs(x) if not math.isnan(x) else float("nan") for x in dlt]
        return _rolling(absed, int(m.group(3)), "mean")

    # Std(Delta($close,1),N)
    m = re.fullmatch(r"Std\(\s*Delta\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*,\s*(\d+)\s*\)", e, re.I)
    if m:
        return _rolling(_delta(_series(rows, m.group(1)), int(m.group(2))), int(m.group(3)), "std")

    # Corr($close,$volume,N)
    m = re.fullmatch(r"Corr\(\s*(\$[a-zA-Z_]+)\s*,\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)", e, re.I)
    if m:
        return _corr(_series(rows, m.group(1)), _series(rows, m.group(2)), int(m.group(3)))

    # Corr(Delta($close,1),Delta($volume,1),N)
    m = re.fullmatch(
        r"Corr\(\s*Delta\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*,\s*Delta\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*,\s*(\d+)\s*\)",
        e,
        re.I,
    )
    if m:
        return _corr(
            _delta(_series(rows, m.group(1)), int(m.group(2))),
            _delta(_series(rows, m.group(3)), int(m.group(4))),
            int(m.group(5)),
        )

    # Binary forms: A/B - 1, A/B, A-B, (A-B)/C, 1/$pe
    # Ref($close,N)/$close - 1
    m = re.fullmatch(r"Ref\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*/\s*(\$[a-zA-Z_]+)\s*-\s*1", e, re.I)
    if m:
        return _binop(_binop(_ref(_series(rows, m.group(1)), int(m.group(2))), _series(rows, m.group(3)), "/"), 1.0, "-")

    # ($close - Ref($close,N)) / Ref($close,N)
    m = re.fullmatch(
        r"\(\s*(\$[a-zA-Z_]+)\s*-\s*Ref\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*\)\s*/\s*Ref\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)",
        e,
        re.I,
    )
    if m:
        close = _series(rows, m.group(1))
        ref = _ref(_series(rows, m.group(2)), int(m.group(3)))
        return _binop(_binop(close, ref, "-"), ref, "/")

    # ($close/Ref($close,N) - 1)
    m = re.fullmatch(r"\(\s*(\$[a-zA-Z_]+)\s*/\s*Ref\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*-\s*1\s*\)", e, re.I)
    if m:
        return _binop(_binop(_series(rows, m.group(1)), _ref(_series(rows, m.group(2)), int(m.group(3))), "/"), 1.0, "-")

    # $close/Ref($close,N)-1  (no outer parens — common Alpha158 ROC form)
    m = re.fullmatch(r"(\$[a-zA-Z_]+)\s*/\s*Ref\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*-\s*1", e, re.I)
    if m:
        return _binop(_binop(_series(rows, m.group(1)), _ref(_series(rows, m.group(2)), int(m.group(3))), "/"), 1.0, "-")

    # ($close-$open)/$open  KMID
    m = re.fullmatch(
        r"\(\s*(\$[a-zA-Z_]+)\s*-\s*(\$[a-zA-Z_]+)\s*\)\s*/\s*(\$[a-zA-Z_]+)",
        e,
        re.I,
    )
    if m:
        return _binop(_binop(_series(rows, m.group(1)), _series(rows, m.group(2)), "-"), _series(rows, m.group(3)), "/")

    # ($close-$open)/($high-$low+1e-12)  KMID2
    m = re.fullmatch(
        r"\(\s*(\$[a-zA-Z_]+)\s*-\s*(\$[a-zA-Z_]+)\s*\)\s*/\s*\(\s*(\$[a-zA-Z_]+)\s*-\s*(\$[a-zA-Z_]+)\s*\+\s*1e-12\s*\)",
        e,
        re.I,
    )
    if m:
        num = _binop(_series(rows, m.group(1)), _series(rows, m.group(2)), "-")
        den = _binop(_series(rows, m.group(3)), _series(rows, m.group(4)), "-")
        den = [x + 1e-12 if not math.isnan(x) else float("nan") for x in den]
        return _binop(num, den, "/")

    # Delta($close,N)/$close
    m = re.fullmatch(r"Delta\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*/\s*(\$[a-zA-Z_]+)", e, re.I)
    if m:
        return _binop(_delta(_series(rows, m.group(1)), int(m.group(2))), _series(rows, m.group(3)), "/")

    # Std($close,N)/$close
    m = re.fullmatch(r"Std\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*/\s*(\$[a-zA-Z_]+)", e, re.I)
    if m:
        return _binop(_rolling(_series(rows, m.group(1)), int(m.group(2)), "std"), _series(rows, m.group(3)), "/")

    # Mean(Abs(...))/$close already partially covered; Mean($close,N)/$close
    m = re.fullmatch(r"Mean\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*/\s*(\$[a-zA-Z_]+)", e, re.I)
    if m:
        return _binop(_rolling(_series(rows, m.group(1)), int(m.group(2)), "mean"), _series(rows, m.group(3)), "/")

    # $close/Mean($close,N) - 1
    m = re.fullmatch(r"(\$[a-zA-Z_]+)\s*/\s*Mean\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*-\s*1", e, re.I)
    if m:
        return _binop(
            _binop(_series(rows, m.group(1)), _rolling(_series(rows, m.group(2)), int(m.group(3)), "mean"), "/"),
            1.0,
            "-",
        )

    # $volume / Mean($volume,N)
    m = re.fullmatch(r"(\$[a-zA-Z_]+)\s*/\s*Mean\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)", e, re.I)
    if m:
        return _binop(_series(rows, m.group(1)), _rolling(_series(rows, m.group(2)), int(m.group(3)), "mean"), "/")

    # (Mean($close,N) - Mean($close,M)) / $close
    m = re.fullmatch(
        r"\(\s*Mean\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*-\s*Mean\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*\)\s*/\s*(\$[a-zA-Z_]+)",
        e,
        re.I,
    )
    if m:
        a = _rolling(_series(rows, m.group(1)), int(m.group(2)), "mean")
        b = _rolling(_series(rows, m.group(3)), int(m.group(4)), "mean")
        return _binop(_binop(a, b, "-"), _series(rows, m.group(5)), "/")

    # Mean(Abs(Delta($close,1)),N)/$close
    m = re.fullmatch(
        r"Mean\(\s*Abs\(\s*Delta\(\s*(\$[a-zA-Z_]+)\s*,\s*(\d+)\s*\)\s*\)\s*,\s*(\d+)\s*\)\s*/\s*(\$[a-zA-Z_]+)",
        e,
        re.I,
    )
    if m:
        dlt = _delta(_series(rows, m.group(1)), int(m.group(2)))
        absed = [abs(x) if not math.isnan(x) else float("nan") for x in dlt]
        return _binop(_rolling(absed, int(m.group(3)), "mean"), _series(rows, m.group(4)), "/")

    # 1/$pe or $pe/$pb
    m = re.fullmatch(r"1\s*/\s*(\$[a-zA-Z_]+)", e, re.I)
    if m:
        xs = _series(rows, m.group(1))
        return [1.0 / x if x and not math.isnan(x) else float("nan") for x in xs]

    m = re.fullmatch(r"(\$[a-zA-Z_]+)\s*/\s*(\$[a-zA-Z_]+)", e, re.I)
    if m:
        return _binop(_series(rows, m.group(1)), _series(rows, m.group(2)), "/")

    # Fallback: non-price pseudo (avoids leaking close into IC)
    seed = sum(ord(c) for c in e) % 97
    return [0.01 * ((i * 7 + seed) % 13 - 6) for i in range(len(rows))]


def apply_expression(panel: list[dict[str, Any]], expression: str) -> list[dict[str, Any]]:
    """Attach `factor` column by evaluating expression per instrument."""
    groups = _by_instrument(panel)
    out: list[dict[str, Any]] = []
    for _inst, rows in groups.items():
        vals = _eval_expr_series(rows, expression)
        for r, v in zip(rows, vals, strict=True):
            nr = dict(r)
            if not math.isnan(v):
                nr["factor"] = float(v)
                nr[expression] = float(v)
            out.append(nr)
    out.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("instrument") or "")))
    return out


def attach_forward_returns(panel: list[dict[str, Any]], horizon: int = 5) -> list[dict[str, Any]]:
    """label = close[t+h]/close[t] - 1 (no peek beyond available history)."""
    h = max(1, int(horizon))
    groups = _by_instrument(panel)
    out: list[dict[str, Any]] = []
    for _inst, rows in groups.items():
        closes = _series(rows, "$close")
        for i, r in enumerate(rows):
            nr = dict(r)
            if i + h < len(closes) and closes[i] and not math.isnan(closes[i]) and not math.isnan(closes[i + h]):
                fwd = closes[i + h] / closes[i] - 1.0
                nr["label"] = float(fwd)
                nr["fwd_ret"] = float(fwd)
            out.append(nr)
    out.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("instrument") or "")))
    return out
