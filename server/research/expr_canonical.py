"""Canonical factor expression normalization for dedup (whitespace / numeric / commutative)."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from server.research.expression_engine import ALLOWED_FUNCS

# Binary ops whose argument order is immaterial
_COMMUTATIVE = frozenset({"Add", "Mult", "Corr", "Cov", "add", "mult"})

_FUNC_NAMES = sorted(ALLOWED_FUNCS, key=len, reverse=True)
_FUNC_PATTERN = re.compile(
    r"(" + "|".join(re.escape(f) for f in _FUNC_NAMES) + r")\(",
    re.IGNORECASE,
)

_NUM_RE = re.compile(r"(?<![.\w$])(\d+\.\d+|\d+)(?![.\w])")


def _normalize_number_literal(raw: str) -> str:
    try:
        v = float(raw)
    except ValueError:
        return raw
    if abs(v - round(v)) < 1e-12:
        return str(int(round(v)))
    # trim trailing zeros
    s = f"{v:.12g}"
    return s


def _split_top_level_args(inner: str) -> list[str]:
    """Split comma-separated args respecting nested parentheses."""
    parts: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(inner):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(inner[start:i])
            start = i + 1
    parts.append(inner[start:])
    return parts


def _canonicalize_inner(expr: str) -> str:
    """Recursive canonical form without outer whitespace."""
    s = re.sub(r"\s+", "", expr.strip())
    if not s:
        return s

    m = re.match(r"^([A-Za-z][A-Za-z0-9_]*)\((.*)\)$", s)
    if m:
        fn_raw, inner = m.group(1), m.group(2)
        args = [_canonicalize_inner(a) for a in _split_top_level_args(inner) if a != ""]
        if fn_raw in _COMMUTATIVE or fn_raw.lower() in {x.lower() for x in _COMMUTATIVE}:
            if len(args) == 2:
                args = sorted(args)
        return f"{fn_raw}({','.join(args)})"

    # normalize numeric literals in leaf segments
    def _num_sub(match: re.Match[str]) -> str:
        return _normalize_number_literal(match.group(1))

    return _NUM_RE.sub(_num_sub, s)


def canonicalize_expression(expression: str) -> str:
    """Normalize whitespace, numeric literals, commutative arg order, func casing."""
    if not expression or not str(expression).strip():
        return ""
    return _canonicalize_inner(str(expression))


def canonical_hash(expression: str) -> str:
    """sha256 of canonical form (full hex)."""
    canon = canonicalize_expression(expression)
    return hashlib.sha256(canon.encode()).hexdigest()


def canonical_hash_short(expression: str, *, n: int = 32) -> str:
    return canonical_hash(expression)[:n]
