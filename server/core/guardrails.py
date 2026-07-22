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
    severity: Literal["veto", "warn"] = "veto"


@dataclass
class GateResult:
    decision: Literal["pass", "veto"]
    issues: list[GateIssue] = field(default_factory=list)
    sanitized_text: str = ""
    risk_officer: dict[str, Any] = field(default_factory=dict)

    @property
    def reason(self) -> str:
        if not self.issues:
            return "PASS"
        return "；".join(f"[{i.code}] {i.message}" for i in self.issues)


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


def allowed_number_set(tool_results: list[ToolResult]) -> set[str]:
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


def check_numbers(text: str, tool_results: list[ToolResult]) -> list[GateIssue]:
    settings = get_settings()
    if not settings.number_check_enabled:
        return []
    allowed = allowed_number_set(tool_results)
    issues: list[GateIssue] = []
    for raw in extract_numbers(text):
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


def check_freshness(
    tool_results: list[ToolResult],
    *,
    settings: Settings | None = None,
) -> list[GateIssue]:
    settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    issues: list[GateIssue] = []
    for tr in tool_results:
        src = (tr.source or "").lower()
        data = tr.data if isinstance(tr.data, dict) else {}

        # Financials: A-share report disclosure calendar (not minute-age)
        if "financial" in src or data.get("report_stale") is not None:
            if data.get("report_stale") is True:
                got = data.get("report_period_label") or data.get("report_date") or "未知"
                exp = data.get("expected_period_label") or data.get("expected_period") or "应披露期"
                issues.append(
                    GateIssue(
                        code="report_stale",
                        message=(
                            f"财报数据滞后：最新可得 {got}，应披露 {exp}"
                            f"（源 `{tr.source}`）"
                        ),
                        severity="warn",
                    )
                )
            continue

        asof = tr.data_asof
        if asof.tzinfo is None:
            asof = asof.replace(tzinfo=timezone.utc)
        age_min = (now - asof).total_seconds() / 60.0
        if "news" in src or "rss" in src or "sentiment" in src:
            limit = settings.freshness_news_min
            kind = "news"
        else:
            limit = settings.freshness_quote_min
            kind = "quote"
        if age_min > limit:
            issues.append(
                GateIssue(
                    code="freshness",
                    message=(
                        f"数据源 `{tr.source}` 已过期 {age_min:.0f} 分钟"
                        f"（阈值 {limit} 分钟，类型 {kind}），须警示或打回"
                    ),
                    severity="warn",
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
                        "关注：风险揭示、是否像荐股、数字是否离谱。"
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
    settings: Settings | None = None,
    provider: ModelProvider | None = None,
    skip_llm: bool = False,
) -> GateResult:
    settings = settings or get_settings()
    if not settings.risk_gate_enabled:
        return GateResult(decision="pass", sanitized_text=text)

    issues: list[GateIssue] = []
    issues.extend(check_numbers(text, tool_results))
    fresh = check_freshness(tool_results, settings=settings)
    # Freshness: warn by default; escalate to veto only if settings want — plan says
    # "强制附警示或打回". For M3 we attach warn and let officer decide; if only freshness
    # warns, still pass code gate but annotate.
    issues.extend(fresh)
    issues.extend(check_zero_tool_evidence(text, tool_results))
    issues.extend(check_evidence_chain(text, evidence_card_ids=evidence_card_ids, backtest_id=backtest_id))
    issues.extend(check_factor_citation(text, factor_evaluation_ids=factor_evaluation_ids))
    wording_issues, sanitized = check_banned_phrases(text)
    issues.extend(wording_issues)

    hard = [i for i in issues if i.severity == "veto"]
    if hard:
        logger.warning(
            "risk_gate veto: %s",
            "; ".join(f"{x.code}:{x.message}" for x in hard[:5]),
        )
        return GateResult(decision="veto", issues=issues, sanitized_text=sanitized)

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
            )

    # Annotate stale quote/news vs financial report calendar lag
    if any(i.code == "report_stale" for i in issues):
        sanitized = "⚠️ 财报数据滞后\n\n" + sanitized
    elif any(i.code == "freshness" for i in issues):
        sanitized = "⚠️ 数据可能过期\n\n" + sanitized

    return GateResult(
        decision="pass",
        issues=issues,
        sanitized_text=sanitized,
        risk_officer=officer,
    )
