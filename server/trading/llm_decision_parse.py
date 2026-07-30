"""Normalize and validate LLM trading decision JSON (replay + auto-trade)."""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

CANONICAL_SIDES = frozenset({"buy", "sell", "hold", "reject"})

# Maps normalized key → canonical side
_SIDE_ALIASES: dict[str, str] = {
    "buy": "buy",
    "b": "buy",
    "long": "buy",
    "买入": "buy",
    "买进": "buy",
    "建仓": "buy",
    "开仓": "buy",
    "加仓": "buy",
    "sell": "sell",
    "s": "sell",
    "short": "sell",
    "卖出": "sell",
    "减仓": "sell",
    "清仓": "sell",
    "hold": "hold",
    "h": "hold",
    "wait": "hold",
    "观望": "hold",
    "持有": "hold",
    "不动": "hold",
    "skip": "hold",
    "reject": "reject",
    "rejected": "reject",
    "拒绝": "reject",
    "否决": "reject",
    "不买": "reject",
    "放弃": "reject",
}

_BUY_INTENT_RE = re.compile(
    r"买入|建仓|开仓|加仓|首次建仓|买进|\bbuy\b",
    re.IGNORECASE,
)
_REJECT_INTENT_RE = re.compile(
    r"拒绝|不买|放弃|观望|持有不动|暂不|回避开仓|\breject\b",
    re.IGNORECASE,
)


def normalize_action_side(raw: Any) -> tuple[str | None, bool]:
    """Return (canonical_side, recognized). None + False when unparseable."""
    if raw is None:
        return "hold", True
    text = str(raw).strip()
    if not text:
        return "hold", True
    key = text.lower().replace(" ", "")
    if key in _SIDE_ALIASES:
        return _SIDE_ALIASES[key], True
    if text in _SIDE_ALIASES:
        return _SIDE_ALIASES[text], True
    return None, False


def action_rationale_mismatch(side: str, rationale: str) -> str | None:
    """Return warning code when side and rationale text disagree."""
    rat = (rationale or "").strip()
    if not rat:
        return None
    if side == "buy" and _REJECT_INTENT_RE.search(rat) and not _BUY_INTENT_RE.search(rat):
        return "action_rationale_mismatch"
    if side in {"hold", "reject"} and _BUY_INTENT_RE.search(rat) and not _REJECT_INTENT_RE.search(rat):
        return "action_rationale_mismatch"
    return None


def parse_llm_decision(raw: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Normalize decision actions; attach parse meta.

    Returns (decision, meta) where meta may include:
    - parse_error: True when any action side was unparseable
    - parse_warnings: list[str]
    - action_rationale_mismatch: list[{symbol, side, rationale}]
    """
    meta: dict[str, Any] = {
        "parse_error": False,
        "parse_warnings": [],
        "action_rationale_mismatch": [],
    }
    if not isinstance(raw, dict):
        meta["parse_error"] = True
        meta["parse_warnings"].append("root_not_object")
        return {
            "summary": "解析失败",
            "actions": [],
            "_parse_failed": True,
        }, meta

    out: dict[str, Any] = {
        "summary": str(raw.get("summary") or "").strip(),
        "actions": [],
    }
    for key in ("risk_review",):
        if key in raw:
            out[key] = raw[key]

    actions_in = raw.get("actions")
    if actions_in is None:
        meta["parse_warnings"].append("missing_actions")
        return out, meta
    if not isinstance(actions_in, list):
        meta["parse_error"] = True
        meta["parse_warnings"].append("actions_not_list")
        out["_parse_failed"] = True
        return out, meta

    normalized: list[dict[str, Any]] = []
    for i, item in enumerate(actions_in):
        if not isinstance(item, dict):
            meta["parse_error"] = True
            meta["parse_warnings"].append(f"action_{i}_not_object")
            continue
        side_raw = item.get("side")
        side, recognized = normalize_action_side(side_raw)
        if not recognized or side is None:
            meta["parse_error"] = True
            meta["parse_warnings"].append(f"action_{i}_bad_side:{side_raw!r}")
            logger.warning(
                "llm_decision_parse unparseable side index=%s raw=%r",
                i,
                side_raw,
            )
            continue
        sym = str(item.get("symbol") or "").strip()
        rationale = str(item.get("rationale") or "").strip()
        mismatch = action_rationale_mismatch(side, rationale)
        if mismatch:
            meta["action_rationale_mismatch"].append(
                {"symbol": sym, "side": side, "rationale": rationale[:300]}
            )
        normalized.append(
            {
                "symbol": sym,
                "side": side,
                "quantity_pct": item.get("quantity_pct", 0),
                "rationale": rationale,
                "pool_override": bool(item.get("pool_override")),
                "_side_raw": str(side_raw) if side_raw is not None else None,
            }
        )

    if meta["parse_error"] and not normalized:
        out["_parse_failed"] = True

    out["actions"] = normalized
    return out, meta
