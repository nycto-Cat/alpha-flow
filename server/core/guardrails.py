"""Code-enforced risk gate (plan §2.2) — not LLM discretionary."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from server.config import Settings, get_settings
from server.core.model_provider import ModelProvider, ModelProviderError
from server.core.plan_validate import is_successful_tool_result
from server.core.tools import ToolResult

logger = logging.getLogger("alphaflow.risk.gate")

# Phrases that must never reach the user as investment solicitation
BANNED_PHRASES = [
    "稳赚",
    "必涨",
    "荐股",
    "保证收益",
    "稳赚不赔",
    "翻倍",
    "内幕",
    "买入必赚",
    "强烈推荐买入",
]

SELECTION_HINTS = [
    "选股",
    "建议关注",
    "关注标的",
    "纳入观察",
    "推荐标的",
    "买入",
    "增持",
    "目标价",
]

STRATEGY_HINTS = ["策略回测", "回测年化", "组合建议", "仓位建议", "回测", "topk", "TopkDropout", "因子回测"]

FACTOR_HINTS = ["因子IC", "ICIR", "分层收益", "因子有效", "因子衰减", "多空夏普"]

_EVAL_ID_RE = re.compile(r"(?:factor_evaluation|evaluation_id|评估记录)[:\s#]*([0-9a-fA-F]{8,})")

_NUMBER_RE = re.compile(
    r"(?<![A-Za-z_])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?"
)
# Non-claim noise: timestamps / card ids / list markers must not trip number_check
_ISO_TS_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_CN_DATE_RE = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日")
_HEX_ID_RE = re.compile(r"\b[0-9a-fA-F]{16,}\b")
_LIST_MARK_RE = re.compile(r"(?m)^\s*\d{1,2}[\.、)]\s+")


@dataclass
class GateIssue:
    code: str
    message: str
    severity: Literal["veto", "warn", "info"] = "veto"


@dataclass
class GateResult:
    decision: Literal["pass", "veto"]
    issues: list[GateIssue] = field(default_factory=list)
    sanitized_text: str = ""
    risk_officer: dict[str, Any] = field(default_factory=dict)
    verified_card_ids: list[str] = field(default_factory=list)

    @property
    def reason(self) -> str:
        # Only severity=veto issues enter VETO/risk-officer text.
        # info/warn (e.g. asof_close gray badge) stay in issues for UI only.
        hard = [i for i in self.issues if i.severity == "veto"]
        if not hard:
            return "PASS"
        return "；".join(f"[{i.code}] {i.message}" for i in hard)


_CARD_HEX_RE = re.compile(r"\b([0-9a-fA-F]{32})\b")
_CARD_ID_LABEL_RE = re.compile(r"卡片ID[:：]\s*([0-9a-fA-F]{8,64})", re.IGNORECASE)


def extract_cited_card_ids(text: str) -> list[str]:
    """Collect 32-hex IDs and 「卡片ID:…」 references from model output."""
    found: list[str] = []
    for m in _CARD_ID_LABEL_RE.finditer(text or ""):
        hex_only = re.sub(r"[^0-9a-f]", "", m.group(1).lower())
        if len(hex_only) < 32:
            continue
        cid = hex_only[:32]
        if cid not in found:
            found.append(cid)
    for m in _CARD_HEX_RE.finditer(text or ""):
        cid = m.group(1).lower()
        if cid not in found:
            found.append(cid)
    return found


async def check_citations(
    text: str,
    *,
    allowed_context_ids: list[str] | None = None,
) -> tuple[list[GateIssue], list[str]]:
    """Validate cited analysis-card IDs exist in DB (anti-fabrication).

    Returns (issues, verified_ids). Fabricated IDs → veto (rewrite-recoverable).
    """
    cited = extract_cited_card_ids(text)
    if not cited:
        return [], []

    from sqlalchemy import select

    from server.storage.db import get_session_factory
    from server.storage.models import AnalysisCard

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(AnalysisCard.id).where(AnalysisCard.id.in_(cited)))
        ).scalars().all()
    existing = {str(r).lower() for r in rows}
    verified = [c for c in cited if c in existing]
    missing = [c for c in cited if c not in existing]

    issues: list[GateIssue] = []
    allow = {str(x).lower() for x in (allowed_context_ids or []) if x}
    for cid in missing:
        hint = ""
        if allow:
            short = ", ".join(x[:8] for x in sorted(allow)[:12])
            hint = f"；本轮上下文合法 ID 前缀：{short}"
        issues.append(
            GateIssue(
                code="citation_check",
                message=(
                    f"引用不存在的证据卡片 `{cid[:8]}`，疑似编造；"
                    f"请仅引用上下文中给出的真实卡片ID{hint}"
                ),
                severity="veto",
            )
        )
    return issues, verified


_STOCK_CODE_RE = re.compile(r"\b(\d{6})\b")


def extract_user_constraints(task: str) -> dict[str, float]:
    """Parse numeric hard constraints from user task text (price / mcap / PE)."""
    t = task or ""
    out: dict[str, float] = {}

    # price_max — 「股价10块以下」「低于10元」「≤10」等
    price_max_patterns = [
        r"(?:股价|价格|单价)[^。；,\n]{0,16}?(?:≤|<=|＜|<|小于|低于|不超过)\s*(\d+(?:\.\d+)?)\s*(?:元|块)?",
        r"(?:股价|价格|单价)[^。；,\n]{0,16}?(\d+(?:\.\d+)?)\s*(?:元|块)?\s*(?:以下|以内)",
        r"(?:低于|小于|不超过)\s*(\d+(?:\.\d+)?)\s*(?:元|块)",
        r"(\d+(?:\.\d+)?)\s*(?:元|块)\s*(?:以下|以内)",
    ]
    if re.search(r"(?:股价|价格|单价|元|块)", t):
        price_max_patterns.append(r"(?:≤|<=)\s*(\d+(?:\.\d+)?)\s*(?:元|块)?")
    for pat in price_max_patterns:
        m = re.search(pat, t)
        if m:
            out["price_max"] = float(m.group(1))
            break

    # price_min — 「股价大于/以上 X 元」
    price_min_patterns = [
        r"(?:股价|价格|单价)[^。；,\n]{0,16}?(?:≥|>=|＞|>|大于|高于|不低于)\s*(\d+(?:\.\d+)?)\s*(?:元|块)?",
        r"(?:股价|价格|单价)[^。；,\n]{0,16}?(\d+(?:\.\d+)?)\s*(?:元|块)?\s*(?:以上|及以上)",
    ]
    for pat in price_min_patterns:
        m = re.search(pat, t)
        if m:
            out["price_min"] = float(m.group(1))
            break

    # market_cap_min / max（亿）
    m = re.search(
        r"市值\s*(?:≥|>=|＞|>|大于|超过|不低于)\s*(\d+(?:\.\d+)?)\s*亿",
        t,
    )
    if m:
        out["market_cap_min"] = float(m.group(1))
    m = re.search(r"市值\s*(\d+(?:\.\d+)?)\s*亿\s*(?:以上|及以上)", t)
    if m:
        out["market_cap_min"] = float(m.group(1))
    m = re.search(
        r"市值\s*(?:≤|<=|＜|<|小于|低于|不超过)\s*(\d+(?:\.\d+)?)\s*亿",
        t,
    )
    if m:
        out["market_cap_max"] = float(m.group(1))
    m = re.search(r"市值\s*(\d+(?:\.\d+)?)\s*亿\s*(?:以下|以内)", t)
    if m:
        out["market_cap_max"] = float(m.group(1))

    # pe_max
    m = re.search(
        r"(?:PE|pe|市盈率)\s*(?:≤|<=|＜|<|小于|低于|不超过|以下|以内)\s*(\d+(?:\.\d+)?)",
        t,
    )
    if m:
        out["pe_max"] = float(m.group(1))
    else:
        m = re.search(r"(?:PE|pe|市盈率)\s*(\d+(?:\.\d+)?)\s*(?:以下|以内)", t)
        if m:
            out["pe_max"] = float(m.group(1))

    return out


def extract_answer_symbols(text: str) -> list[str]:
    """Deduped 6-digit stock codes from model answer."""
    seen: list[str] = []
    for m in _STOCK_CODE_RE.finditer(text or ""):
        code = m.group(1)
        if code not in seen:
            seen.append(code)
    return seen


async def check_constraints(
    text: str,
    *,
    task_text: str | None = None,
) -> list[GateIssue]:
    """Deterministic constraint conformance vs stock_snapshots (anti brain-filter)."""
    constraints = extract_user_constraints(task_text or "")
    if not constraints:
        return []
    symbols = extract_answer_symbols(text)
    if not symbols:
        return []

    from sqlalchemy import select

    from server.storage.db import get_session_factory
    from server.storage.models import StockSnapshot

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(
                    StockSnapshot.symbol,
                    StockSnapshot.latest,
                    StockSnapshot.total_market_cap,
                    StockSnapshot.pe,
                ).where(StockSnapshot.symbol.in_(symbols))
            )
        ).all()
    by_sym = {
        str(r[0]): {
            "latest_close": r[1],
            "total_market_cap": r[2],
            "pe": r[3],
        }
        for r in rows
    }

    issues: list[GateIssue] = []
    for sym in symbols:
        snap = by_sym.get(sym)
        if not snap:
            issues.append(
                GateIssue(
                    code="constraint_check",
                    message=(
                        f"列出的 {sym} 快照缺数据，无法验证约束，"
                        "请补充 batch_query_quote 数据后重试"
                    ),
                    severity="veto",
                )
            )
            continue

        if "price_max" in constraints or "price_min" in constraints:
            close = snap.get("latest_close")
            if close is None:
                issues.append(
                    GateIssue(
                        code="constraint_check",
                        message=(
                            f"列出的 {sym} 最新价缺失，无法验证约束，"
                            "请补充 batch_query_quote 数据后重试"
                        ),
                        severity="veto",
                    )
                )
            else:
                close_f = float(close)
                if "price_max" in constraints and close_f > constraints["price_max"] + 1e-9:
                    pm = constraints["price_max"]
                    issues.append(
                        GateIssue(
                            code="constraint_check",
                            message=(
                                f"列出的 {sym} 最新价 {close_f:.2f} 元，"
                                f"违反用户约束 ≤{pm:g} 元，"
                                f"请用 capital_flow_rank(price_max={pm:g}) 重新筛选"
                            ),
                            severity="veto",
                        )
                    )
                if "price_min" in constraints and close_f < constraints["price_min"] - 1e-9:
                    pm = constraints["price_min"]
                    issues.append(
                        GateIssue(
                            code="constraint_check",
                            message=(
                                f"列出的 {sym} 最新价 {close_f:.2f} 元，"
                                f"违反用户约束 ≥{pm:g} 元，"
                                f"请用 capital_flow_rank(price_min={pm:g}) 重新筛选"
                            ),
                            severity="veto",
                        )
                    )

        if "market_cap_min" in constraints or "market_cap_max" in constraints:
            tmv = snap.get("total_market_cap")
            if tmv is None:
                issues.append(
                    GateIssue(
                        code="constraint_check",
                        message=(
                            f"列出的 {sym} 市值缺失，无法验证约束，"
                            "请补充 batch_query_quote 数据后重试"
                        ),
                        severity="veto",
                    )
                )
            else:
                yi = float(tmv) / 1e8
                if "market_cap_min" in constraints and yi < constraints["market_cap_min"] - 1e-9:
                    mm = constraints["market_cap_min"]
                    issues.append(
                        GateIssue(
                            code="constraint_check",
                            message=(
                                f"列出的 {sym} 市值 {yi:.2f} 亿，"
                                f"违反用户约束 ≥{mm:g} 亿，"
                                f"请用 capital_flow_rank(market_cap_min={mm:g}) 重新筛选"
                            ),
                            severity="veto",
                        )
                    )
                if "market_cap_max" in constraints and yi > constraints["market_cap_max"] + 1e-9:
                    mm = constraints["market_cap_max"]
                    issues.append(
                        GateIssue(
                            code="constraint_check",
                            message=(
                                f"列出的 {sym} 市值 {yi:.2f} 亿，"
                                f"违反用户约束 ≤{mm:g} 亿，"
                                f"请用 capital_flow_rank(market_cap_max={mm:g}) 重新筛选"
                            ),
                            severity="veto",
                        )
                    )

        if "pe_max" in constraints:
            pe = snap.get("pe")
            if pe is None:
                issues.append(
                    GateIssue(
                        code="constraint_check",
                        message=(
                            f"列出的 {sym} PE 缺失，无法验证约束，"
                            "请补充 batch_query_quote 数据后重试"
                        ),
                        severity="veto",
                    )
                )
            elif float(pe) > constraints["pe_max"] + 1e-9:
                pm = constraints["pe_max"]
                issues.append(
                    GateIssue(
                        code="constraint_check",
                        message=(
                            f"列出的 {sym} PE {float(pe):.2f}，"
                            f"违反用户约束 ≤{pm:g}，"
                            f"请用 capital_flow_rank(pe_max={pm:g}) 重新筛选"
                        ),
                        severity="veto",
                    )
                )

    return issues[:8]


def _mask_non_claim_noise(text: str) -> str:
    """Strip structural tokens so date/id fragments are not treated as claimed figures."""
    t = text or ""
    t = _ISO_TS_RE.sub(" ", t)
    t = _CN_DATE_RE.sub(" ", t)
    t = _HEX_ID_RE.sub(" ", t)
    t = _LIST_MARK_RE.sub(" ", t)
    return t


def extract_numbers(text: str) -> list[str]:
    """Normalize numeric tokens found in claim prose (after masking non-claims)."""
    found: list[str] = []
    for m in _NUMBER_RE.finditer(_mask_non_claim_noise(text)):
        raw = m.group(0)
        # skip bare years 19xx/20xx
        if re.fullmatch(r"(?:19|20)\d{2}", raw):
            continue
        # skip trivial ordinals / tiny ints that are almost always structural
        # (still check decimals, percents, and magnitudes >= 100)
        bare = raw.replace(",", "").rstrip("%")
        try:
            f = float(bare)
            if raw.endswith("%"):
                found.append(raw)
                continue
            if "." not in bare and abs(f) < 100:
                # Allow small ints only when they look signed / meaningful later via allow-set;
                # skip bare 0-99 to reduce false positives from narrative filler.
                continue
        except ValueError:
            pass
        found.append(raw)
    return found


def _flatten_numbers_from_obj(obj: Any, out: set[str]) -> None:
    if obj is None:
        return
    if isinstance(obj, bool):
        return
    if isinstance(obj, int | float):
        # multiple string forms
        out.add(str(obj))
        out.add(f"{obj:g}")
        if isinstance(obj, float):
            out.add(f"{obj:.2f}")
            out.add(f"{obj:.4f}")
            out.add(f"{obj:.1f}")
        return
    if isinstance(obj, str):
        for n in extract_numbers(obj):
            out.add(_canon(n))
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _flatten_numbers_from_obj(v, out)
        return
    if isinstance(obj, list | tuple):
        # Avoid exploding huge bar arrays — sample ends
        if len(obj) > 40:
            sample = list(obj[:10]) + list(obj[-10:])
        else:
            sample = list(obj)
        for v in sample:
            _flatten_numbers_from_obj(v, out)


def _canon(num: str) -> str:
    s = num.replace(",", "").rstrip("%")
    try:
        f = float(s)
        # keep both int-like and float forms
        forms = {s, f"{f:g}", str(int(f)) if f == int(f) else f"{f:g}"}
        return next(iter(forms))  # unused; we store set externally
    except ValueError:
        return s


def is_demo_source(source: str | None) -> bool:
    return bool(source and str(source).startswith("alphaflow.demo."))


def is_demo_data_batch(tool_results: list[ToolResult]) -> bool:
    """True when this turn used tools and every source is alphaflow.demo.*."""
    if not tool_results:
        return False
    return all(is_demo_source(tr.source) for tr in tool_results)


def allowed_number_set(
    tool_results: list[ToolResult],
    *,
    task_text: str | None = None,
) -> set[str]:
    allowed: set[str] = set()
    for tr in tool_results:
        _flatten_numbers_from_obj(tr.data, allowed)
        _flatten_numbers_from_obj(tr.summary, allowed)
        # also percentage variants of change_pct etc.
        if isinstance(tr.data, dict):
            for key in ("change_pct", "last", "ma", "pe", "pb", "revenue"):
                if key in tr.data and isinstance(tr.data[key], int | float):
                    v = tr.data[key]
                    allowed.add(str(v))
                    allowed.add(f"{v:g}")
                    allowed.add(f"{v:.2f}")
                    allowed.add(f"{v:.4f}")
                    allowed.add(f"{v}%")
                    allowed.add(f"{v:.2f}%")
    # User-stated constraints (e.g. 「10块以下」) are not fabrications
    if task_text:
        _flatten_numbers_from_obj(task_text, allowed)
        for v in extract_user_constraints(task_text).values():
            allowed.add(str(v))
            allowed.add(f"{v:g}")
            allowed.add(f"{v:.2f}")
            allowed.add(f"{v:.1f}")
    # expand canons
    expanded: set[str] = set()
    for a in list(allowed):
        expanded.add(a)
        expanded.add(a.replace(",", ""))
        try:
            f = float(a.replace("%", ""))
            expanded.add(f"{f:g}")
            expanded.add(f"{f:.2f}")
            expanded.add(f"{f:.4f}")
            if abs(f) < 1000:
                expanded.add(f"{f:.1f}")
        except ValueError:
            pass
    return expanded


def check_numbers(
    text: str,
    tool_results: list[ToolResult],
    *,
    task_text: str | None = None,
) -> list[GateIssue]:
    settings = get_settings()
    if not settings.number_check_enabled:
        return []
    issues: list[GateIssue] = []
    issues.extend(check_labeled_numbers(text, tool_results))
    allowed = allowed_number_set(tool_results, task_text=task_text)
    masked = _mask_labeled_number_spans(text)
    for raw in extract_numbers(masked):
        variants = {
            raw,
            raw.replace(",", ""),
            raw.rstrip("%"),
            raw.replace(",", "").rstrip("%"),
        }
        try:
            f = float(raw.replace(",", "").rstrip("%"))
            variants.update({f"{f:g}", f"{f:.2f}", f"{f:.4f}", f"{f:.1f}", str(int(f)) if f == int(f) else f"{f:g}"})
        except ValueError:
            pass
        if not any(v in allowed for v in variants):
            issues.append(
                GateIssue(
                    code="number_check",
                    message=f"数字 `{raw}` 未在本轮工具返回中找到，疑似编造",
                    severity="veto",
                )
            )
    return issues


# Labeled numeric claims → must match specific ToolResult.data fields (not any number).
_LABELED_FIELD_SPECS: list[tuple[re.Pattern[str], tuple[str, ...], str]] = [
    (
        re.compile(r"(?:综合|因子)?(?:得分|评分)\s*[:：]?\s*([-+]?\d+(?:\.\d+)?)"),
        ("score",),
        "得分数值与工具返回的 score 字段不符，疑似张冠李戴",
    ),
    (
        re.compile(r"(?:最新价|现价|价格|股价)\s*[:：]?\s*([-+]?\d+(?:\.\d+)?)"),
        ("latest_close", "last", "latest"),
        "价格数值与工具返回的最新价字段不符，疑似张冠李戴",
    ),
    (
        re.compile(r"(?:总)?市值\s*[:：]?\s*([-+]?\d+(?:\.\d+)?)\s*亿?"),
        ("total_market_cap_yi", "total_market_cap"),
        "市值数值与工具返回的市值字段不符，疑似张冠李戴",
    ),
    (
        re.compile(r"(?:PE|pe|市盈率)\s*[:：]?\s*([-+]?\d+(?:\.\d+)?)"),
        ("pe",),
        "PE 数值与工具返回的 pe 字段不符，疑似张冠李戴",
    ),
]


def _collect_field_floats(
    tool_results: list[ToolResult],
    field_names: tuple[str, ...],
) -> list[float]:
    names = set(field_names)
    found: list[float] = []

    def walk(obj: Any, *, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in names and isinstance(v, int | float) and not isinstance(v, bool):
                    found.append(float(v))
                    # Also accept 亿 when storing yuan for market cap
                    if k == "total_market_cap" and abs(float(v)) >= 1e6:
                        found.append(round(float(v) / 1e8, 4))
                else:
                    walk(v, depth=depth + 1)
        elif isinstance(obj, list | tuple):
            for x in list(obj)[:80]:
                walk(x, depth=depth + 1)

    for tr in tool_results:
        walk(tr.data)
    return found


def _approx_in(value: float, candidates: list[float], *, tol: float = 0.01) -> bool:
    return any(abs(value - c) <= tol for c in candidates)


def check_labeled_numbers(text: str, tool_results: list[ToolResult]) -> list[GateIssue]:
    """Field-level check: labeled claims must match the corresponding tool field."""
    issues: list[GateIssue] = []
    seen: set[tuple[str, str]] = set()
    for pat, fields, msg in _LABELED_FIELD_SPECS:
        allowed = _collect_field_floats(tool_results, fields)
        for m in pat.finditer(text or ""):
            raw = m.group(1)
            key = (fields[0], raw)
            if key in seen:
                continue
            seen.add(key)
            try:
                val = float(raw)
            except ValueError:
                continue
            if not allowed or not _approx_in(val, allowed, tol=0.01):
                issues.append(
                    GateIssue(
                        code="number_check",
                        message=f"{msg}（声明 `{raw}`，字段 {fields[0]}）",
                        severity="veto",
                    )
                )
    return issues


def _mask_labeled_number_spans(text: str) -> str:
    """Remove labeled numeric spans so generic number_check does not double-count them."""
    t = text or ""
    for pat, _fields, _msg in _LABELED_FIELD_SPECS:
        t = pat.sub(" ", t)
    return t


def check_freshness(
    tool_results: list[ToolResult],
    *,
    settings: Settings | None = None,
) -> list[GateIssue]:
    """Granularity × trading calendar freshness (see server.core.freshness_policy)."""
    from server.core.freshness_policy import evaluate_tool_freshness

    settings = settings or get_settings()
    issues: list[GateIssue] = []
    seen_asof_close = False
    for tr in tool_results:
        for raw in evaluate_tool_freshness(tr, settings=settings):
            code = str(raw["code"])
            # One gray session-close badge per answer is enough
            if code == "asof_close":
                if seen_asof_close:
                    continue
                seen_asof_close = True
            issues.append(
                GateIssue(
                    code=code,
                    message=str(raw["message"]),
                    severity=raw.get("severity") or "warn",  # type: ignore[arg-type]
                )
            )
    return issues


ANALYSIS_HINTS = [
    "分析",
    "结论",
    "研判",
    "基本面",
    "技术面",
    "汇总",
    "研究",
    "看法",
    "观点",
]


def check_zero_tool_evidence(text: str, tool_results: list[ToolResult]) -> list[GateIssue]:
    """Evidence chain #0: analysis-like conclusions with zero successful tool calls → VETO."""
    looks_like_analysis = any(h in (text or "") for h in (SELECTION_HINTS + STRATEGY_HINTS + ANALYSIS_HINTS))
    if not looks_like_analysis:
        return []
    ok_n = sum(1 for tr in tool_results if is_successful_tool_result(tr))
    if ok_n > 0:
        return []
    return [
        GateIssue(
            code="evidence_chain_zero",
            message="分析类结论但本轮工具调用数=0（证据链第0条），禁止无数据汇总",
            severity="veto",
        )
    ]


def check_evidence_chain(
    text: str,
    *,
    evidence_card_ids: list[str] | None,
    backtest_id: str | None = None,
) -> list[GateIssue]:
    issues: list[GateIssue] = []
    is_selection = any(h in text for h in SELECTION_HINTS)
    is_strategy = any(h in text for h in STRATEGY_HINTS)
    if is_selection and not (evidence_card_ids or []):
        issues.append(
            GateIssue(
                code="evidence_chain",
                message="选股/关注类结论缺少关联分析卡片（evidence_card_ids），证据链不完整",
                severity="veto",
            )
        )
    if is_strategy and not backtest_id:
        issues.append(
            GateIssue(
                code="evidence_chain",
                message="策略类结论缺少关联回测记录（backtest_id）",
                severity="veto",
            )
        )
    return issues


def check_factor_citation(
    text: str,
    *,
    factor_evaluation_ids: list[str] | None = None,
) -> list[GateIssue]:
    """Quant factor conclusions must cite factor_evaluation records (plan §7.2)."""
    if not any(h in text for h in FACTOR_HINTS):
        return []
    cited = list(factor_evaluation_ids or [])
    if not cited:
        cited = _EVAL_ID_RE.findall(text or "")
    if cited:
        return []
    return [
        GateIssue(
            code="factor_evaluation",
            message="量化因子结论缺少 factor_evaluation 评估记录引用",
            severity="veto",
        )
    ]


def check_plausibility(text: str, tool_results: list[ToolResult]) -> list[GateIssue]:
    """Metric sanity: ICIR magnitude + net-inflow vs market-cap ratio."""
    issues: list[GateIssue] = []
    t = text or ""

    # ICIR / |ICIR| claims
    for m in re.finditer(
        r"(?:\|?\s*ICIR\s*\|?|ICIR)\s*[=:：]?\s*([-+]?\d+(?:\.\d+)?)",
        t,
        flags=re.IGNORECASE,
    ):
        try:
            val = abs(float(m.group(1)))
        except ValueError:
            continue
        if val > 20:
            issues.append(
                GateIssue(
                    code="plausibility",
                    message=f"ICIR 声明值 {m.group(1)} 超出 [0,20]，疑似贴错标签",
                    severity="veto",
                )
            )
        elif val > 5:
            issues.append(
                GateIssue(
                    code="plausibility",
                    message="ICIR 数值异常，请核实量纲与来源",
                    severity="warn",
                )
            )

    # Net inflow vs market cap from tool rows (and text claims when symbol present)
    mcap_by_sym: dict[str, float] = {}
    inflow_by_sym: dict[str, float] = {}

    def walk(obj: Any, *, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(obj, dict):
            sym = str(obj.get("symbol") or obj.get("scope_key") or "")
            m = re.search(r"(\d{6})", sym)
            code = m.group(1) if m else ""
            tmv = obj.get("total_market_cap")
            if tmv is None and obj.get("total_market_cap_yi") is not None:
                try:
                    tmv = float(obj["total_market_cap_yi"]) * 1e8
                except (TypeError, ValueError):
                    tmv = None
            if code and tmv is not None:
                try:
                    mcap_by_sym[code] = float(tmv)
                except (TypeError, ValueError):
                    pass
            net = obj.get("net_inflow")
            if code and net is not None:
                try:
                    inflow_by_sym[code] = float(net)
                except (TypeError, ValueError):
                    pass
            for v in obj.values():
                walk(v, depth=depth + 1)
        elif isinstance(obj, list | tuple):
            for x in list(obj)[:80]:
                walk(x, depth=depth + 1)

    for tr in tool_results:
        walk(tr.data)

    for sym, net in inflow_by_sym.items():
        mcap = mcap_by_sym.get(sym)
        if not mcap or mcap <= 0:
            continue
        ratio = abs(net) / mcap
        if ratio > 0.30:
            pct = ratio * 100
            issues.append(
                GateIssue(
                    code="plausibility",
                    message=(
                        f"估算净流入占市值比例异常（{pct:.0f}%），"
                        "估算口径在放量上涨日会放大，请谨慎引用"
                    ),
                    severity="warn",
                )
            )

    # Text claims: 「净流入 X 亿」near a 6-digit code, compare to snapshot mcap if known
    for m in re.finditer(
        r"(\d{6})[^。\n]{0,40}?净流入\s*([-+]?\d+(?:\.\d+)?)\s*亿",
        t,
    ):
        sym = m.group(1)
        try:
            net = float(m.group(2)) * 1e8
        except ValueError:
            continue
        mcap = mcap_by_sym.get(sym)
        if not mcap or mcap <= 0:
            continue
        ratio = abs(net) / mcap
        if ratio > 0.30:
            pct = ratio * 100
            issues.append(
                GateIssue(
                    code="plausibility",
                    message=(
                        f"估算净流入占市值比例异常（{pct:.0f}%），"
                        "估算口径在放量上涨日会放大，请谨慎引用"
                    ),
                    severity="warn",
                )
            )

    # de-dupe by message
    seen: set[str] = set()
    uniq: list[GateIssue] = []
    for i in issues:
        if i.message in seen:
            continue
        seen.add(i.message)
        uniq.append(i)
    return uniq


def check_banned_phrases(text: str) -> tuple[list[GateIssue], str]:
    sanitized = text
    issues: list[GateIssue] = []
    for phrase in BANNED_PHRASES:
        if phrase in sanitized:
            issues.append(
                GateIssue(
                    code="risk_wording",
                    message=f"检测到违规措辞「{phrase}」",
                    severity="veto",
                )
            )
            sanitized = sanitized.replace(phrase, "【已屏蔽违规表述】")
    return issues, sanitized


async def risk_officer_review(
    text: str,
    *,
    tool_summaries: list[str],
    provider: ModelProvider | None = None,
) -> dict[str, Any]:
    """LLM assist for risk officer — still subordinate to code gates."""
    provider = provider or ModelProvider()
    try:
        data = await provider.complete_json(
            [
                {
                    "role": "system",
                    "content": (
                        "你是风控官。判断对外输出是否合规。"
                        '只输出 JSON：{"decision":"PASS"或"VETO","reason":"..."}。'
                        "关注：风险揭示、是否像荐股、数字是否离谱、"
                        "标的名称是否与工具一致（如 000688 股票=国城矿业，"
                        "若正文当科创50指数处理则 VETO）。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"工具摘要：\n" + "\n".join(tool_summaries[:8]) + f"\n\n待审正文：\n{text[:3000]}"
                    ),
                },
            ],
            temperature=0.0,
            max_tokens=512,
        )
        decision = str(data.get("decision") or "PASS").upper()
        if decision not in {"PASS", "VETO"}:
            decision = "PASS"
        return {"decision": decision, "reason": str(data.get("reason") or "")}
    except (ModelProviderError, Exception) as exc:  # noqa: BLE001
        # Soft-fail LLM review: do not block if code gates passed
        return {"decision": "PASS", "reason": f"风控官 LLM 复核跳过：{exc}"}


async def run_risk_gate(
    text: str,
    *,
    tool_results: list[ToolResult],
    evidence_card_ids: list[str] | None = None,
    backtest_id: str | None = None,
    factor_evaluation_ids: list[str] | None = None,
    allowed_context_card_ids: list[str] | None = None,
    task_text: str | None = None,
    settings: Settings | None = None,
    provider: ModelProvider | None = None,
    skip_llm: bool = False,
) -> GateResult:
    settings = settings or get_settings()
    if not settings.risk_gate_enabled:
        return GateResult(decision="pass", sanitized_text=text)

    issues: list[GateIssue] = []
    issues.extend(check_numbers(text, tool_results, task_text=task_text))
    fresh = check_freshness(tool_results, settings=settings)
    # Freshness: warn by default; escalate to veto only if settings want — plan says
    # "强制附警示或打回". For M3 we attach warn and let officer decide; if only freshness
    # warns, still pass code gate but annotate.
    issues.extend(fresh)
    issues.extend(check_zero_tool_evidence(text, tool_results))
    issues.extend(check_evidence_chain(text, evidence_card_ids=evidence_card_ids, backtest_id=backtest_id))
    issues.extend(check_factor_citation(text, factor_evaluation_ids=factor_evaluation_ids))
    cite_issues, verified_card_ids = await check_citations(
        text,
        allowed_context_ids=list(allowed_context_card_ids or [])
        + list(evidence_card_ids or []),
    )
    issues.extend(cite_issues)
    issues.extend(await check_constraints(text, task_text=task_text))
    issues.extend(check_plausibility(text, tool_results))
    wording_issues, sanitized = check_banned_phrases(text)
    issues.extend(wording_issues)

    hard = [i for i in issues if i.severity == "veto"]
    if hard:
        logger.warning(
            "risk_gate veto: %s",
            "; ".join(f"{x.code}:{x.message}" for x in hard[:5]),
        )
        return GateResult(
            decision="veto",
            issues=issues,
            sanitized_text=sanitized,
            verified_card_ids=verified_card_ids,
        )

    officer: dict[str, Any] = {"decision": "PASS", "reason": "skipped"}
    if not skip_llm:
        officer = await risk_officer_review(
            sanitized,
            tool_summaries=[t.summary for t in tool_results],
            provider=provider,
        )
        if str(officer.get("decision")).upper() == "VETO":
            issues.append(
                GateIssue(
                    code="risk_officer",
                    message=str(officer.get("reason") or "风控官 VETO"),
                    severity="veto",
                )
            )
            return GateResult(
                decision="veto",
                issues=issues,
                sanitized_text=sanitized,
                risk_officer=officer,
                verified_card_ids=verified_card_ids,
            )

    # Annotate true stale only (session-close asof_close is info → gray badge, not yellow)
    stale_issues = [i for i in issues if i.code in {"freshness", "report_stale"}]
    if any(i.code == "report_stale" for i in stale_issues):
        reasons = "；".join(i.message for i in stale_issues if i.code == "report_stale")
        sanitized = f"⚠️ 财报数据滞后\n{reasons}\n\n" + sanitized
    elif stale_issues:
        reasons = "；".join(i.message for i in stale_issues)
        sanitized = f"⚠️ 数据可能过期\n{reasons}\n\n" + sanitized

    # Plausibility warns: top-of-answer badge (non-blocking)
    plaus_warns = [i for i in issues if i.code == "plausibility" and i.severity == "warn"]
    if plaus_warns:
        reasons = "；".join(i.message for i in plaus_warns[:3])
        sanitized = f"⚠️ 指标合理性提示\n{reasons}\n\n" + sanitized

    return GateResult(
        decision="pass",
        issues=issues,
        sanitized_text=sanitized,
        risk_officer=officer,
        verified_card_ids=verified_card_ids,
    )
