"""Analysis card review: baseline/review closes, hit verdict, demo pollution.

Hit policy (fixed for unit tests):
  - 看多: 区间涨幅 > +2% 命中；< -2% 未命中；其间「中性未验证」
  - 看空: 镜像
  - 中性/关注: |涨幅| < 2% 命中，否则未命中
Prices MUST be EOD closes (evidence fill or stock_daily) — never live quotes.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any, Literal

HIT_THRESHOLD = 0.02  # 2%
DEMO_SOURCE_PREFIX = "alphaflow.demo."

ViewKind = Literal["bull", "bear", "neutral"]
Verdict = Literal["hit", "miss", "neutral_unverified", "skipped", "no_price"]


def evidence_lines(evidence: list[Any] | None) -> list[str]:
    out: list[str] = []
    for e in evidence or []:
        if isinstance(e, str):
            out.append(e)
        elif isinstance(e, dict):
            src = e.get("source") or "unknown"
            asof = e.get("data_asof") or ""
            text = e.get("text") or e.get("summary") or str(e)
            out.append(f"[{src}, {asof}] {text}")
        else:
            out.append(str(e))
    return out


def extract_sources(evidence: list[Any] | None) -> list[str]:
    sources: list[str] = []
    for line in evidence_lines(evidence):
        m = re.match(r"\[\s*([^,\]]+)\s*,", line)
        if m:
            sources.append(m.group(1).strip())
        elif isinstance(evidence, list):
            pass
    for e in evidence or []:
        if isinstance(e, dict) and e.get("source"):
            sources.append(str(e["source"]).strip())
    return sources


def is_demo_polluted(evidence: list[Any] | None) -> bool:
    for src in extract_sources(evidence):
        if src.startswith(DEMO_SOURCE_PREFIX) or "alphaflow.demo" in src:
            return True
    for line in evidence_lines(evidence):
        if DEMO_SOURCE_PREFIX in line or "alphaflow.demo." in line:
            return True
    return False


def normalize_view(view: str | None) -> ViewKind:
    v = (view or "").strip().lower()
    bull_keys = ("看多", "做多", "买入", "看涨", "long", "bull", "偏多", "增持")
    bear_keys = ("看空", "做空", "卖出", "看跌", "short", "bear", "偏空", "减持")
    for k in bull_keys:
        if k in v:
            return "bull"
    for k in bear_keys:
        if k in v:
            return "bear"
    return "neutral"


def extract_evidence_price(evidence: list[Any] | None) -> float | None:
    """Parse first realistic quote/close price from evidence text."""
    patterns = [
        r"最新价\s*[：:.]?\s*(-?\d+(?:\.\d+)?)",
        r"现价\s*[：:.]?\s*(-?\d+(?:\.\d+)?)",
        r"最新收盘\s*[：:.]?\s*(-?\d+(?:\.\d+)?)",
        r"收盘价?\s*[：:.]?\s*(-?\d+(?:\.\d+)?)",
        r"(?:price|last|close)\s*[：:=]?\s*(-?\d+(?:\.\d+)?)",
        r'"last"\s*:\s*(-?\d+(?:\.\d+)?)',
        r'"close"\s*:\s*(-?\d+(?:\.\d+)?)',
    ]
    for line in evidence_lines(evidence):
        # Skip blatant demo-only lines only after we still allow price parse for baseline
        for pat in patterns:
            m = re.search(pat, line, flags=re.IGNORECASE)
            if not m:
                continue
            try:
                px = float(m.group(1))
            except ValueError:
                continue
            if 0.01 < px < 1_000_000:
                return px
    return None


def pct_change(base: float, review: float) -> float:
    if base is None or review is None or abs(base) < 1e-12:
        raise ValueError("invalid prices for pct_change")
    return (review - base) / base


def judge_verdict(view: str | ViewKind, pct: float) -> tuple[Verdict, bool | None, str]:
    """Return (verdict, hit, reason). hit is None for neutral_unverified."""
    kind: ViewKind = view if view in ("bull", "bear", "neutral") else normalize_view(str(view))
    thr = HIT_THRESHOLD
    pct_pct = pct * 100.0

    if kind == "bull":
        if pct > thr:
            return (
                "hit",
                True,
                f"看多观点：区间涨幅 {pct_pct:+.2f}% > +{thr * 100:.0f}%，判定命中",
            )
        if pct < -thr:
            return (
                "miss",
                False,
                f"看多观点：区间涨幅 {pct_pct:+.2f}% < -{thr * 100:.0f}%，判定未命中",
            )
        return (
            "neutral_unverified",
            None,
            f"看多观点：区间涨幅 {pct_pct:+.2f}% 落在 ±{thr * 100:.0f}% 内，中性未验证",
        )

    if kind == "bear":
        if pct < -thr:
            return (
                "hit",
                True,
                f"看空观点：区间涨幅 {pct_pct:+.2f}% < -{thr * 100:.0f}%，判定命中",
            )
        if pct > thr:
            return (
                "miss",
                False,
                f"看空观点：区间涨幅 {pct_pct:+.2f}% > +{thr * 100:.0f}%，判定未命中",
            )
        return (
            "neutral_unverified",
            None,
            f"看空观点：区间涨幅 {pct_pct:+.2f}% 落在 ±{thr * 100:.0f}% 内，中性未验证",
        )

    # neutral
    if abs(pct) < thr:
        return (
            "hit",
            True,
            f"中性观点：|涨幅| {abs(pct_pct):.2f}% < {thr * 100:.0f}%，判定命中",
        )
    return (
        "miss",
        False,
        f"中性观点：|涨幅| {abs(pct_pct):.2f}% ≥ {thr * 100:.0f}%，判定未命中",
    )


def judge_t1_direction(view: str | ViewKind, next_day_ret: float) -> tuple[Verdict, bool | None, str]:
    """Horizon=1 direction hit: 看多且次日涨>0；看空且次日跌<0."""
    kind: ViewKind = view if view in ("bull", "bear", "neutral") else normalize_view(str(view))
    pct_pct = next_day_ret * 100.0
    if kind == "bull":
        if next_day_ret > 0:
            return "hit", True, f"T+1看多：次日涨幅 {pct_pct:+.2f}% > 0，方向命中"
        if next_day_ret < 0:
            return "miss", False, f"T+1看多：次日涨幅 {pct_pct:+.2f}% < 0，方向未命中"
        return "neutral_unverified", None, f"T+1看多：次日涨幅为 0，中性未验证"
    if kind == "bear":
        if next_day_ret < 0:
            return "hit", True, f"T+1看空：次日涨幅 {pct_pct:+.2f}% < 0，方向命中"
        if next_day_ret > 0:
            return "miss", False, f"T+1看空：次日涨幅 {pct_pct:+.2f}% > 0，方向未命中"
        return "neutral_unverified", None, f"T+1看空：次日涨幅为 0，中性未验证"
    # neutral predictions rare for T+1 board
    if abs(next_day_ret) < HIT_THRESHOLD:
        return "hit", True, f"T+1中性：|次日涨幅| {abs(pct_pct):.2f}% < 2%"
    return "miss", False, f"T+1中性：|次日涨幅| {abs(pct_pct):.2f}% ≥ 2%"


def build_review_result(
    *,
    view: str,
    baseline_price: float,
    baseline_date: date,
    baseline_source: str,
    review_price: float,
    review_date: date,
    reviewed_at: datetime | None = None,
    horizon: int | None = None,
    score: float | None = None,
) -> dict[str, Any]:
    pct = pct_change(baseline_price, review_price)
    if horizon == 1:
        verdict, hit, reason = judge_t1_direction(view, pct)
    else:
        verdict, hit, reason = judge_verdict(view, pct)
    now = reviewed_at or datetime.now(timezone.utc)
    out: dict[str, Any] = {
        "hit": hit,
        "verdict": verdict,
        "reason": reason,
        "pct_change": round(pct, 6),
        "pct_change_pct": round(pct * 100.0, 4),
        "baseline_price": round(float(baseline_price), 6),
        "baseline_date": baseline_date.isoformat(),
        "baseline_source": baseline_source,
        "review_price": round(float(review_price), 6),
        "review_date": review_date.isoformat(),
        "review_source": "stock_daily.close",
        "view": view,
        "view_kind": normalize_view(view),
        "threshold": HIT_THRESHOLD if horizon != 1 else 0.0,
        "horizon": horizon,
        "reviewed_at": now.isoformat(),
        "note": reason,
    }
    if score is not None:
        out["prediction_score"] = float(score)
    return out


def to_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip().replace("Z", "+00:00")
    try:
        if "T" in s:
            return datetime.fromisoformat(s).date()
        return date.fromisoformat(s[:10])
    except ValueError:
        return None
