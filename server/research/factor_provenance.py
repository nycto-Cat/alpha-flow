"""Factor provenance classification (classic / mined_llm / manual).

Iron rule (also in replay UI): parameter/weight adoption accepts **pit** evidence only;
apriori/research outputs are hypothesis generation and must be re-validated in pit or live.
"""

from __future__ import annotations

import re
from typing import Any

PROVENANCE_CLASSIC = "classic"
PROVENANCE_MINED_LLM = "mined_llm"
PROVENANCE_MANUAL = "manual"

PROVENANCE_LABELS: dict[str, str] = {
    PROVENANCE_CLASSIC: "经典",
    PROVENANCE_MINED_LLM: "挖掘",
    PROVENANCE_MANUAL: "人工",
}

CLASSIC_ORIGINS = frozenset({"qlib_builtin", "builtin"})
MINED_ORIGINS = frozenset({"llm_mined", "auto_mined", "alt_data"})

# Qlib Alpha158-style operator whitelist (formula substring heuristics)
CLASSIC_FORMULA_MARKERS = (
    "Ref($",
    "Mean($",
    "Std($",
    "Sum($",
    "Max($",
    "Min($",
    "Slope($",
    "Rsquare($",
    "Resi($",
    "Rank($",
    "Quantile($",
    "Corr($",
    "Cov($",
    "Delta($",
    "Log($",
    "Abs($",
    "Sign($",
    "Power($",
    "Less($",
    "Greater($",
    "If($",
    "Count($",
    "$open",
    "$close",
    "$high",
    "$low",
    "$volume",
    "$vwap",
)

# Alpha158 factor name patterns (KMID, ROC5, VMA10, …)
_CLASSIC_NAME_RE = re.compile(
    r"^(KMID2?|KLEN|KUP2?|KLOW2?|KSFT2?|"
    r"OPEN|HIGH|LOW|CLOSE|VWAP|"
    r"ROC|MA|STD|BETA|RSQR|RESI|MAX|MIN|QTLU|QTLD|"
    r"RANK|RSV|IMAX|IMIN|IMXD|CORR|CORD|CNTP|CNTN|CNTD|"
    r"SUMP|SUMN|SUMD|VMA|VSTD|WVMA|VSUMP|VSUMN|VSUMD|VROC)\d*$",
    re.IGNORECASE,
)


def _is_classic_name(name: str | None) -> bool:
    n = (name or "").strip()
    if not n:
        return False
    base = re.sub(r"^(alpha158_|qlib_)", "", n, flags=re.IGNORECASE)
    return bool(_CLASSIC_NAME_RE.match(base))


def _is_classic_formula(formula: str | None) -> bool:
    expr = (formula or "").strip()
    if not expr:
        return False
    if expr.startswith("Alt."):
        return False
    hits = sum(1 for m in CLASSIC_FORMULA_MARKERS if m in expr)
    return hits >= 2 or (hits >= 1 and "Ref(" in expr)


def _has_mining_trace(meta: dict[str, Any]) -> bool:
    if meta.get("hypothesis"):
        return True
    if meta.get("mining_log_id"):
        return True
    created_by = str(meta.get("created_by") or "").lower()
    if created_by in ("llm", "mining", "factor_mining"):
        return True
    source = str(meta.get("source") or "").lower()
    if source in ("llm", "template", "alt", "factor_mining", "auto_mined"):
        return True
    if meta.get("rationale") and meta.get("splits"):
        return True
    return False


def classify_provenance(
    *,
    origin: str | None = None,
    meta: dict[str, Any] | None = None,
    formula: str | None = None,
    name: str | None = None,
) -> str:
    """Return provenance bucket for a factor row."""
    m = dict(meta or {})
    existing = m.get("provenance")
    if existing in (PROVENANCE_CLASSIC, PROVENANCE_MINED_LLM, PROVENANCE_MANUAL):
        return str(existing)

    resolved_origin = str(origin or m.get("origin") or "manual")

    if resolved_origin in MINED_ORIGINS or _has_mining_trace(m):
        return PROVENANCE_MINED_LLM

    if resolved_origin in CLASSIC_ORIGINS:
        return PROVENANCE_CLASSIC
    if m.get("source") == "qlib.contrib.data.loader.Alpha158DL":
        return PROVENANCE_CLASSIC
    if _is_classic_name(name) or _is_classic_formula(formula):
        return PROVENANCE_CLASSIC

    return PROVENANCE_MANUAL


def provenance_for_origin(origin: str | None) -> str:
    """Fast path when only origin is known at ingest."""
    o = str(origin or "manual")
    if o in MINED_ORIGINS:
        return PROVENANCE_MINED_LLM
    if o in CLASSIC_ORIGINS:
        return PROVENANCE_CLASSIC
    return PROVENANCE_MANUAL
