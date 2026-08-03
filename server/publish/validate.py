"""Hard gates for AI stock commentary before publish."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

AI_LABEL = "本文由 AI 生成，内容为量化系统信号实验记录"
DISCLAIMER = (
    "本文由 AI 自动生成，仅为个人量化策略实验记录，所列标的均为系统信号客观呈现，"
    "不构成任何投资建议。市场有风险，投资需谨慎。"
)

BANNED_WORDS = (
    "必涨",
    "稳赚",
    "抄底",
    "目标价",
    "包赚",
    "翻倍",
    "买入建议",
    "推荐买入",
    "满仓",
    "涨停板上见",
)

SUBJECTIVE_PATTERNS = (
    r"我觉得",
    r"我坚信",
    r"激动",
    r"遗憾",
)

ADVICE_PATTERNS = (
    r"可以买入",
    r"应该卖出",
    r"建议持有",
)

NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?%?")
TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
CN_DATE_RE = re.compile(r"\d{1,2}月\d{1,2}日")
RELATIVE_DAY_RE = re.compile(r"近\d+日")
T_PLUS_RE = re.compile(r"T\+\d+")
INDEX_NOUNS = ("沪深300", "中证500", "中证1000", "上证50", "创业板50", "科创50")


@dataclass
class ValidationIssue:
    level: str  # ERROR | WARN
    message: str


@dataclass
class ValidationResult:
    ok: bool
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[str]:
        return [i.message for i in self.issues if i.level == "ERROR"]

    @property
    def warnings(self) -> list[str]:
        return [i.message for i in self.issues if i.level == "WARN"]


def _fmt_number(value: Any) -> set[str]:
    """Canonical string forms allowed in commentary for a numeric fact."""
    if value is None:
        return set()
    out: set[str] = set()
    try:
        f = float(value)
    except (TypeError, ValueError):
        if isinstance(value, str) and value.strip():
            out.add(value.strip())
        return out
    if abs(f - round(f)) < 1e-9:
        iv = int(round(f))
        out.add(str(iv))
        out.add(f"{iv:,}")
        out.add(f"{iv}.0")
        if -100 <= iv <= 100:
            out.add(str(iv * 100))
            out.add(f"{iv * 100}%")
    else:
        for prec in (1, 2, 3, 4):
            s = f"{f:.{prec}f}".rstrip("0").rstrip(".")
            out.add(s)
            if prec <= 2:
                pct = f * 100
                ps = f"{pct:.{prec}f}".rstrip("0").rstrip(".")
                out.add(f"{ps}%")
    # percentage stored as percent value (e.g. 2.1 meaning 2.1%)
    if -100 <= f <= 100 and abs(f) >= 0.01:
        for prec in (1, 2):
            ps = f"{f:.{prec}f}".rstrip("0").rstrip(".")
            out.add(f"{ps}%")
            out.add(ps)
    return {x for x in out if x}


def build_allowed_numbers(facts: dict[str, Any]) -> set[str]:
    allowed: set[str] = set()
    allowed.update(_fmt_number(facts.get("n_bullish")))
    allowed.update(_fmt_number(facts.get("yesterday_hits")))
    allowed.update(_fmt_number(facts.get("yesterday_hit_rate")))
    allowed.update(_fmt_number(facts.get("csi300_chg_pct")))
    allowed.update(_fmt_number(facts.get("pub_date_display")))
    for stock in facts.get("stocks") or []:
        allowed.update(_fmt_number(stock.get("close")))
        allowed.update(_fmt_number(stock.get("chg_pct")))
        allowed.update(_fmt_number(stock.get("score")))
        allowed.update(_fmt_number(stock.get("capital_flow_main_pct")))
        allowed.update(_fmt_number(stock.get("t1_hit_rate_20d")))
        sym = str(stock.get("symbol") or "")
        if sym:
            allowed.add(sym)
    # date parts YYYY-MM-DD
    pub = str(facts.get("pub_date") or "")
    if pub:
        allowed.add(pub)
        allowed.add(pub.replace("-", "/"))
        allowed.add(pub.replace("-", "年", 1).replace("-", "月", 1) + "日")
        parts = pub.split("-")
        if len(parts) == 3:
            y, m, d = parts
            allowed.update(
                {
                    y,
                    str(int(m)),
                    str(int(d)),
                    m,
                    d,
                    f"{int(m)}月{int(d)}日",
                    f"{m}月{d}日",
                }
            )
    yr = str(facts.get("yesterday_hit_rate_pct") or "")
    if yr:
        allowed.add(yr)
    return {x for x in allowed if x}


def _normalize_token(raw: str) -> str:
    return raw.replace(",", "").strip()


def _strip_non_fact_numbers(text: str) -> str:
    """Remove dates, times, relative day phrases, and index nouns before numeric scan."""
    out = ISO_DATE_RE.sub(lambda m: " " * len(m.group(0)), text)
    out = CN_DATE_RE.sub(lambda m: " " * len(m.group(0)), out)
    out = TIME_RE.sub(" ", out)
    out = RELATIVE_DAY_RE.sub(lambda m: " " * len(m.group(0)), out)
    out = T_PLUS_RE.sub(lambda m: " " * len(m.group(0)), out)
    for noun in INDEX_NOUNS:
        out = out.replace(noun, " " * len(noun))
    return out


def _number_is_allowed(raw: str, allowed: set[str]) -> bool:
    token = _normalize_token(raw)
    if not token or token == "%":
        return True
    bare = token.rstrip("%")
    candidates = {token, bare}
    if token.endswith("%"):
        try:
            pct_val = float(bare)
            candidates.add(f"{pct_val / 100:.4f}".rstrip("0").rstrip("."))
        except ValueError:
            pass
    return any(c in allowed or _normalize_token(c) in allowed for c in candidates)


def validate_commentary(md: str, facts: dict[str, Any]) -> ValidationResult:
    issues: list[ValidationIssue] = []
    text = md or ""
    allowed = build_allowed_numbers(facts)
    stock_syms = {str(s.get("symbol") or "") for s in (facts.get("stocks") or [])}

    text_for_numbers = _strip_non_fact_numbers(text)
    for m in NUMBER_RE.finditer(text_for_numbers):
        raw = m.group(0)
        if _number_is_allowed(raw, allowed):
            continue
        ctx = text[max(0, m.start() - 15) : m.end() + 15].replace("\n", " ")
        issues.append(
            ValidationIssue("ERROR", f"数值未在事实块中：{raw}（上下文：…{ctx}…）")
        )

    for word in BANNED_WORDS:
        if word in text:
            issues.append(ValidationIssue("ERROR", f"违禁词：{word}"))

    for pat in SUBJECTIVE_PATTERNS:
        if re.search(pat, text):
            issues.append(ValidationIssue("WARN", f"主观表述：{pat}"))

    for pat in ADVICE_PATTERNS:
        if re.search(pat, text):
            issues.append(ValidationIssue("ERROR", f"操作建议：{pat}"))

    if AI_LABEL not in text and "AI 生成" not in text:
        issues.append(ValidationIssue("ERROR", "缺少 AI 生成标识"))

    if DISCLAIMER not in text:
        issues.append(ValidationIssue("ERROR", "缺少固定免责声明"))

    pub = str(facts.get("pub_date") or "")
    if pub and pub not in text and pub.replace("-", "/") not in text:
        issues.append(ValidationIssue("ERROR", f"正文未提及日期 {pub}"))

    mentioned = set(re.findall(r"\b[036]\d{5}\b", text))
    extra = mentioned - stock_syms
    if extra:
        issues.append(ValidationIssue("ERROR", f"提及未选材股票代码：{', '.join(sorted(extra))}"))

    char_len = len(re.sub(r"\s+", "", text))
    if char_len < 600:
        issues.append(ValidationIssue("ERROR", f"正文过短（{char_len} 字，需 600~1500）"))
    elif char_len > 1500:
        issues.append(ValidationIssue("ERROR", f"正文过长（{char_len} 字，需 600~1500）"))

    ok = not any(i.level == "ERROR" for i in issues)
    return ValidationResult(ok=ok, issues=issues)
