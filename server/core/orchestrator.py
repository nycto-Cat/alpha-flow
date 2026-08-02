"""Multi-role orchestrator with code-enforced risk gate (plan §2.2 / M3)."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from server.config import Settings, get_settings
from server.core import stream as se
from server.core.freshness_policy import format_cn_datetime
from server.core.guardrails import (
    SELECTION_HINTS,
    STRATEGY_HINTS,
    GateResult,
    check_numbers,
    extract_user_constraints,
    is_demo_data_batch,
    run_risk_gate,
)
from server.core.plan_validate import (
    TOOL_NAME_HARD_RULE,
    build_planning_tool_catalog,
    build_replan_feedback,
    classify_tool_access,
    is_successful_tool_result,
    validate_plan_tools,
)
from server.core.model_provider import ModelProvider, ModelProviderError
from server.core.roles import RoleDef, get_role, load_roles
from server.core.stream import StreamEvent
from server.core.tools import ToolResult, run_tool, summarize_for_llm
from server.memory.retriever import extract_injected_card_ids, format_context_for_llm
from server.research import cases as case_svc

DemoMode = Literal["fabricate_numbers", "missing_evidence"] | None

HISTORY_INTENT_HEADER = (
    "以下是本次会话此前的对话（仅供理解用户意图，其中数字、结论、日期可能已过期，"
    "禁止作为事实引用；如用户问题存在指代，请先解析为自包含任务）："
)

PLAN_JSON_HINT = """只输出 JSON：
{"steps":[{"id":1,"title":"...","role":"data_analyst","tool":"query_quote","arguments":{"symbol":"<用户问题中的股票代码>"}}]}
约束：最多 6 步；role 必须是可调度专家；tool 可空。
选股/筛选条件任务必须安排 data_analyst + tool=screen_stocks，arguments 填结构化区间。
多标的对比/并排行情必须安排 data_analyst + tool=batch_query_quote，arguments.symbols 为代码列表。
大盘/指数（上证、深证、创业板、科创、沪深300 等）必须安排 data_analyst + tool=query_index，arguments.code 为指数代码（如上证 000001、创业板 399006）。
科技/AI/半导体/软件等主题若未给出具体代码：先 screen_stocks（可带 industry）再 batch_query_quote；禁止虚构单一代码敷衍。
资金流向类意图路由（优先级高于 query_quote 泛查）：
- 「资金在流向哪里/哪个板块资金流入/流出最多」→ capital_flow_rank(scope=industry 或 board, days=1|3|5|10)
- 「有资金流入 + 股价/市值/PE 约束的选股」→ capital_flow_rank(scope=stock, price_max/price_min/market_cap_*/pe_max)
- 「是板块轮动还是资金离场/场外资金」→ market_capital_trend + capital_rotation(mode=snapshot)
- 「某只股票资金流入流出/主力动向」→ query_capital_flow(scope=stock)（必须用户给出明确代码）
- 「价涨资出/量价背离/吸筹/派发迹象」→ query_flow_divergence
资金流/选股类意图（无明确个股代码时）：
- 禁止先对单只默认股票调用 query_capital_flow/query_quote；
- 必须首选全市场工具：capital_flow_rank（资金流入排行）、rank_by_composite（因子打分排行）、screen_stocks（字段筛选）；
- 复合选股（资金流入+因子上涨）标准流程：
  1. capital_flow_rank(scope=stock, days=5, top_n=50) 取资金流入个股榜——禁止用 query_capital_flow 单票查询代替排行；
  2. rank_by_composite(top_n=50, date=与资金流同一交易日) 取因子打分榜；
  3. intersect_rankings（同参数）服务端求交——禁止在文本中推断交集数量；缺明细只能写「无法计算（缺少X明细）」。
  两榜 end/date 必须同一交易日，否则计划校验打回。
集合运算（交集/并集/差集）禁止在文本中推断，必须调用 intersect_rankings。
禁止建议用户「再次调用」某工具；缺数据由系统 goal-coverage 自动重规划/补跑。
引用资金流数据必须保留工具返回的口径标注（真实|量价估算）。禁止仅用 query_quote 回答资金流向类问题。
用户给出的股价/市值/PE 硬约束必须写入工具参数做 SQL 过滤，禁止只靠模型脑内过滤。
选股列表最多输出 10 条、每条单行（含代码/名称/行业/价格/得分/净流入/口径）；引用两榜时必须标注各自截至日期。
个股深度分析（「分析一下 XXX / 深度分析某代码」）必须包含：
  query_capital_flow(scope=stock, key=代码, days=10) 与 query_prediction(symbol=代码)；
  最终结论须说明资金流与模型预测相对技术面/基本面是共振还是背离。
以下意图必须采用多角色会诊计划（并行专家步骤 + 策略经理汇总）：
- 个股深度分析：data_analyst(行情/资金流) +
  technical_analyst(calc_macd/calc_rsi) +
  fundamental_researcher(query_financials) +
  sentiment_monitor(query_news) +
  quant_researcher(query_prediction 或 rank_by_composite 单票分)；
- 选股/候选清单：data_analyst(筛选/资金) 产出候选后，
  对 Top5 候选追加 technical_analyst 与 quant_researcher
  复核步骤（6 步上限内优先保证专家步骤）。
舆情步骤必须用 sentiment_monitor + query_news（symbol/关键词），禁止 probe_echo。
示例中的代码仅为格式演示，arguments.symbol 必须取用户问题中的实际标的；无明确标的时禁止虚构代码填充。
无明确个股代码时，禁止默认只查任一固定股票。
""" + TOOL_NAME_HARD_RULE


NO_SYMBOL_HINT = "未识别到分析标的，请提供股票代码或名称。"

# Curated liquid-ish theme pools when user says 科技/AI without a ticker list.
_THEME_POOLS: dict[str, dict[str, Any]] = {
    "ai": {
        "label": "科技/AI",
        "symbols": [
            "002230",  # 科大讯飞
            "603019",  # 中科曙光
            "000977",  # 浪潮信息
            "002415",  # 海康威视
            "300033",  # 同花顺
            "688981",  # 中芯国际
            "002371",  # 北方华创
            "300474",  # 景嘉微
            "300782",  # 卓胜微
            "688111",  # 金山办公
        ],
        "industry": "半导体",
    },
    "semiconductor": {
        "label": "半导体/芯片",
        "symbols": [
            "688981",
            "002371",
            "300782",
            "688012",  # 中微公司
            "002049",  # 紫光国微
            "603501",  # 韦尔股份
            "688008",  # 澜起科技
            "300661",  # 圣邦股份
        ],
        "industry": "半导体",
    },
    "software": {
        "label": "软件/信创",
        "symbols": [
            "688111",
            "002230",
            "600570",  # 恒生电子
            "300033",
            "002410",  # 广联达
            "603019",
            "000977",
        ],
        "industry": "软件开发",
    },
}

_INDEX_ALIASES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("上证指数", "上证综指", "沪指"), "000001", "上证指数"),
    (("深证成指", "深成指", "深证指数"), "399001", "深证成指"),
    (("创业板指", "创业板指数", "创指"), "399006", "创业板指"),
    (("科创50", "科创板50", "科创指数"), "000688", "科创50"),
    (("沪深300", "沪深 300"), "000300", "沪深300"),
    (("中证500", "中证 500"), "000905", "中证500"),
    (("中证1000", "中证 1000"), "000852", "中证1000"),
)


@dataclass
class OrchStep:
    id: int
    title: str
    role: str
    tool: str | None = None
    arguments: dict[str, Any] = field(default_factory=dict)
    fail_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "role": self.role,
            "tool": self.tool,
            "arguments": self.arguments,
        }
        if self.fail_reason:
            d["fail_reason"] = self.fail_reason
            d["status"] = "failed"
        return d


def _guess_symbol_or_none(task: str) -> str | None:
    """Return an explicit code/name-alias hit, or None (never invent a default)."""
    m = re.search(r"\b(\d{6})\b", task)
    if m:
        return m.group(1)
    for name, code in (
        ("贵州茅台", "600519"),
        ("茅台", "600519"),
        ("宁德时代", "300750"),
        ("宁德", "300750"),
        ("中国平安", "601318"),
        ("平安", "601318"),
    ):
        if name in task:
            return code
    return None


def _guess_symbol(task: str) -> str | None:
    """Backward-compatible alias — may return None."""
    return _guess_symbol_or_none(task)


def _explicit_task_symbols(task: str) -> list[str]:
    """Symbols the user actually named (codes or known aliases) — never watchlist/theme fill."""
    found = re.findall(r"(?<!\d)(\d{6})(?!\d)", task or "")
    out: list[str] = []
    seen: set[str] = set()
    for c in found:
        if c not in seen:
            seen.add(c)
            out.append(c)
    if out:
        return out
    one = _guess_symbol_or_none(task)
    return [one] if one else []


def _extract_symbols(task: str, *, limit: int = 50) -> list[str]:
    """Resolve symbols: explicit codes → name alias → theme pool → watchlist → []."""
    found = re.findall(r"\b(\d{6})\b", task)
    out: list[str] = []
    seen: set[str] = set()
    for c in found:
        if c not in seen:
            seen.add(c)
            out.append(c)
        if len(out) >= limit:
            return out
    if out:
        return out

    one = _guess_symbol_or_none(task)
    if one:
        return [one]

    theme = _guess_theme(task)
    if theme:
        for c in list(theme.get("symbols") or []):
            code = str(c).strip()
            if code and code not in seen:
                seen.add(code)
                out.append(code)
            if len(out) >= limit:
                return out
        if out:
            return out

    try:
        from server.storage.db_sync import list_watchlist_symbols

        # Watchlist is for "分析自选" style tasks — not industry/theme expansion
        industryish = any(
            h in task
            for h in (
                "行业",
                "板块",
                "主题",
                "概念",
                "龙头",
                "赛道",
                "半导体",
                "光伏",
                "新能源",
                "芯片",
                "人工智能",
                "科技",
            )
        )
        # Market-wide CF/选股 must not inherit watchlist as "user symbols"
        market_pick = any(
            h in task
            for h in ("资金流入", "净流入", "选股", "找票", "找股票", "哪些股", "股价")
        )
        if not industryish and not market_pick:
            for c in list_watchlist_symbols(limit=limit):
                code = str(c).strip()
                if code and code not in seen:
                    seen.add(code)
                    out.append(code)
                if len(out) >= limit:
                    break
    except Exception:  # noqa: BLE001
        pass
    return out


def _guess_symbols(task: str, *, limit: int = 50) -> list[str]:
    """Alias for _extract_symbols (no Moutai silent fallback)."""
    return _extract_symbols(task, limit=limit)


def _has_explicit_symbol(task: str) -> bool:
    if re.search(r"\b(\d{6})\b", task):
        return True
    return any(
        n in task
        for n, _ in (
            ("贵州茅台", "600519"),
            ("茅台", "600519"),
            ("宁德时代", "300750"),
            ("宁德", "300750"),
            ("中国平安", "601318"),
            ("平安", "601318"),
        )
    )


def _has_explicit_moutai(task: str) -> bool:
    if "茅台" in task or "600519" in task:
        return True
    return False


_MOUTAI_ONLY_TOOLS = frozenset(
    {
        "query_quote",
        "query_financials",
        "query_announcements",
        "query_disclosure_schedule",
        "query_kline",
        "query_news",
        "calc_macd",
        "calc_ma",
        "calc_kdj",
        "calc_bollinger",
        "calc_rsi",
        "calc_cci",
        "calc_mom",
        "calc_wmsr",
        "calc_kst",
        "fetch_announcement_pdf",
    }
)

_BREADTH_TOOLS = frozenset(
    {
        "query_index",
        "screen_stocks",
        "batch_query_quote",
        "query_macro",
        "rank_by_composite",
        "rank_stocks_by_factor",
        "list_valid_factors",
        "query_boards",
        "query_board_members",
    }
)


def _plan_is_moutai_only(steps: list[OrchStep]) -> bool:
    """True when every stock-tool step targets only 600519 (no breadth tools)."""
    saw_stock = False
    for s in steps:
        if not s.tool:
            continue
        if s.tool in _BREADTH_TOOLS:
            return False
        args = s.arguments or {}
        sym = str(args.get("symbol") or "").strip()
        codes = args.get("symbols") or []
        if isinstance(codes, list) and codes:
            if any(str(c).strip() and str(c).strip() != "600519" for c in codes):
                return False
            if any(str(c).strip() == "600519" for c in codes):
                saw_stock = True
            continue
        if sym and sym != "600519":
            return False
        if sym == "600519" or s.tool in _MOUTAI_ONLY_TOOLS:
            if sym == "600519" or (not sym and s.tool in _MOUTAI_ONLY_TOOLS):
                # bare tool with missing/ moutai symbol still counts if args defaulted
                if sym == "600519":
                    saw_stock = True
                elif not sym and s.tool in _MOUTAI_ONLY_TOOLS:
                    # missing symbol — treat as bad moutai-ish plan only if other steps are moutai
                    continue
    # Require at least one explicit 600519 hit
    for s in steps:
        if not s.tool:
            continue
        args = s.arguments or {}
        sym = str(args.get("symbol") or "").strip()
        codes = args.get("symbols") or []
        if sym == "600519":
            return True
        if isinstance(codes, list) and any(str(c).strip() == "600519" for c in codes):
            return True
    return False


def _plan_covers_index_theme(steps: list[OrchStep], task: str) -> bool:
    tools = {s.tool for s in steps if s.tool}
    indices = _guess_indices(task)
    theme = _guess_theme(task)
    if indices and "query_index" not in tools:
        return False
    if theme and not (tools & {"screen_stocks", "batch_query_quote"}):
        return False
    # Reject moutai-only plans when task did not explicitly ask for 茅台/600519
    if not _has_explicit_moutai(task) and _plan_is_moutai_only(steps):
        return False
    # Legacy index/theme moutai filter (kept for breadth)
    if (indices or theme) and not _has_explicit_symbol(task):
        only_moutai = True
        for s in steps:
            if not s.tool:
                continue
            args = s.arguments or {}
            sym = str(args.get("symbol") or "")
            codes = args.get("symbols") or []
            if s.tool in _BREADTH_TOOLS:
                only_moutai = False
                break
            if sym and sym != "600519":
                only_moutai = False
                break
            if isinstance(codes, list) and any(str(c) != "600519" for c in codes):
                only_moutai = False
                break
        if only_moutai and any(
            s.tool
            in {
                "query_quote",
                "query_financials",
                "query_announcements",
                "query_disclosure_schedule",
                "calc_macd",
                "calc_ma",
                "query_kline",
            }
            for s in steps
        ):
            return False
    return True


_CF_TOOLS = frozenset(
    {
        "capital_flow_rank",
        "intersect_rankings",
        "market_capital_trend",
        "capital_rotation",
        "query_capital_flow",
        "query_flow_divergence",
    }
)


def _parse_capital_flow_days(task: str) -> int:
    t = task or ""
    if any(h in t for h in ("今日", "当天", "今天", "日内")):
        return 1
    if any(h in t for h in ("近3日", "最近3日", "三天", "3天", "3日")):
        return 3
    if any(h in t for h in ("近10日", "最近10日", "十天", "10天", "10日")):
        return 10
    if any(h in t for h in ("一周", "近一周", "最近一周", "7天", "七天", "周内")):
        return 5
    if any(h in t for h in ("近5日", "最近5日", "五天", "5天", "5日")):
        return 5
    return 5


def _detect_capital_flow_intent(task: str) -> dict[str, Any] | None:
    """Classify capital-flow routing intent; None if not a capital-flow question."""
    t = task or ""
    tl = t.lower()
    divergence_hints = (
        "价涨资出",
        "价跌资进",
        "量价背离",
        "量能背离",
        "吸筹",
        "派发",
        "出货迹象",
        "背离信号",
    )
    stock_flow_hints = (
        "资金流入",
        "资金流出",
        "主力资金",
        "主力动向",
        "净流入",
        "净流出",
        "资金动向",
    )
    rank_hints = (
        "资金在流向",
        "资金流向哪里",
        "流向哪里",
        "流入哪些",
        "流出哪些",
        "流入最多",
        "流出最多",
        "哪个板块资金",
        "哪些行业",
        "行业资金",
        "板块资金",
        "资金排行",
        "资金排名",
    )
    rotation_hints = (
        "板块轮动",
        "轮动还是",
        "是轮动",
        "资金离场",
        "场外资金",
        "离场还是",
        "还是离场",
        "资金搬家",
    )
    generic_flow = any(
        h in t
        for h in (
            "资金流向",
            "资金流",
            "主力净",
            "北向",
            "南向",
            "capital_flow",
            "money flow",
        )
    ) or "capital_flow" in tl

    need_divergence = any(h in t for h in divergence_hints)
    need_rotation = any(h in t for h in rotation_hints)
    need_rank = any(h in t for h in rank_hints) or (
        generic_flow
        and any(h in t for h in ("行业", "板块", "流入", "流出", "哪里", "哪些"))
        and not need_divergence
    )
    symbols = _explicit_task_symbols(t)
    need_stock = bool(symbols) and (
        any(h in t for h in stock_flow_hints) or (generic_flow and bool(symbols))
    )

    if not (need_divergence or need_rotation or need_rank or need_stock or generic_flow):
        return None
    # Bare 「资金流向」with a symbol → stock; without → rank+rotation snapshot
    if generic_flow and not (need_divergence or need_rotation or need_rank or need_stock):
        if symbols:
            need_stock = True
        else:
            need_rank = True

    scope = "board" if ("板块" in t and "行业" not in t) else "industry"
    return {
        "need_rank": need_rank,
        "need_rotation": need_rotation,
        "need_stock": need_stock,
        "need_divergence": need_divergence,
        "days": _parse_capital_flow_days(t),
        "scope": scope,
        "symbol": symbols[0] if symbols else None,
    }


def _has_factor_pick_intent(task: str) -> bool:
    t = task or ""
    return any(
        h in t
        for h in (
            "因子",
            "复合打分",
            "上涨可能",
            "rank_by_composite",
            "因子挖掘",
            "多因子",
            "ICIR",
        )
    )


def _is_stock_pick_without_symbol(task: str) -> bool:
    """Market-wide pick/screen: no explicit 6-digit code in the user task."""
    if _explicit_task_symbols(task):
        return False
    constraints = extract_user_constraints(task)
    return any(
        h in (task or "")
        for h in ("股票", "选股", "找票", "找股票", "哪些股", "低价股", "标的")
    ) or bool(constraints.get("price_max") or constraints.get("price_min"))


def _plan_has_default_single_stock(steps: list[OrchStep], task: str) -> bool:
    """True if plan queries a single stock though the user gave no code."""
    if _explicit_task_symbols(task):
        return False
    for s in steps:
        if s.tool not in {"query_quote", "query_capital_flow", "query_kline", "query_news", "query_financials"}:
            continue
        args = s.arguments or {}
        sym = str(args.get("symbol") or args.get("key") or "").strip()
        if sym and re.fullmatch(r"\d{6}", sym):
            return True
    return False


def _plan_covers_capital_flow(steps: list[OrchStep], task: str) -> bool:
    intent = _detect_capital_flow_intent(task)
    stock_pick = _is_stock_pick_without_symbol(task)
    factor_pick = _has_factor_pick_intent(task)
    # No CF intent and not a market-wide pick → nothing to enforce here
    if not intent and not (stock_pick and (factor_pick or "资金" in (task or ""))):
        return True
    tools = {s.tool for s in steps if s.tool}
    if _plan_has_default_single_stock(steps, task):
        return False
    if intent:
        if not (tools & _CF_TOOLS):
            return False
        # Forbid answering capital-flow with quote-only plans
        if tools & {"query_quote", "batch_query_quote"} and not (tools & _CF_TOOLS):
            return False
        if intent.get("need_rank") and "capital_flow_rank" not in tools:
            return False
        if intent.get("need_rotation") and not (
            tools & {"market_capital_trend", "capital_rotation"}
        ):
            return False
        if intent.get("need_stock") and "query_capital_flow" not in tools:
            # need_stock implies user gave a symbol; otherwise prefer market-wide
            if intent.get("symbol"):
                return False
        if intent.get("need_divergence") and "query_flow_divergence" not in tools:
            return False
    # Market-wide stock pick: must use universe tools, not single-name probes
    if stock_pick and (intent or "资金" in (task or "") or factor_pick):
        wide = tools & {"capital_flow_rank", "rank_by_composite", "screen_stocks", "rank_stocks_by_factor"}
        if not wide:
            return False
        if factor_pick and intent and "rank_by_composite" not in tools and "rank_stocks_by_factor" not in tools:
            return False
        if factor_pick and intent and "intersect_rankings" not in tools:
            return False
    return True


_DEEP_CONSULT_ROLES = frozenset(
    {
        "technical_analyst",
        "fundamental_researcher",
        "sentiment_monitor",
        "quant_researcher",
    }
)


def _is_deep_stock_analysis(task: str) -> bool:
    """True for「分析一下 300750」style single-name deep research."""
    task = task or ""
    if len(_extract_symbols(task)) != 1:
        return False
    if any(h in task for h in ("新闻", "资讯", "消息", "回测")) or "backtest" in task.lower():
        return False
    if any(h in task for h in ("最新价", "现价", "报价")) and "分析" not in task:
        return False
    return any(h in task for h in ("分析", "深度", "研判", "怎么看", "如何看", "点评", "全面"))


def _plan_covers_deep_consult(steps: list[OrchStep], task: str) -> bool:
    if not _is_deep_stock_analysis(task):
        return True
    roles = {s.role for s in steps}
    tools = {s.tool for s in steps if s.tool}
    if not _DEEP_CONSULT_ROLES.issubset(roles):
        return False
    if "query_news" not in tools:
        return False
    if "probe_echo" in tools:
        return False
    if "query_prediction" not in tools and "rank_by_composite" not in tools:
        return False
    return True


def _capital_flow_default_plan(task: str) -> list[OrchStep] | None:
    intent = _detect_capital_flow_intent(task)
    factor_pick = _has_factor_pick_intent(task)
    # Allow factor+资金 composite even when CF detector is soft
    if not intent and not (factor_pick and ("资金" in task or "流入" in task)):
        return None
    days = int((intent or {}).get("days") or _parse_capital_flow_days(task))
    steps: list[OrchStep] = []
    sid = 1
    constraints = extract_user_constraints(task)
    stock_pick = _is_stock_pick_without_symbol(task) or bool(
        constraints.get("price_max") or constraints.get("price_min")
    )
    flow_hint = any(
        h in task for h in ("资金流入", "净流入", "资金流", "资金流向")
    ) or bool(intent and intent.get("need_rank"))
    # 「资金流入 + 选股/股价约束」→ stock-scope rank（禁止默认单票 query_*）
    if stock_pick and flow_hint:
        args: dict[str, Any] = {"scope": "stock", "days": days, "top_n": 50}
        for k in ("price_min", "price_max", "market_cap_min", "market_cap_max", "pe_max"):
            if k in constraints:
                args[k] = constraints[k]
        steps.append(
            OrchStep(
                sid,
                "个股资金流入排行（含价格/市值过滤）",
                "data_analyst",
                "capital_flow_rank",
                args,
            )
        )
        sid += 1
    elif intent and intent.get("need_rank"):
        steps.append(
            OrchStep(
                sid,
                "行业/板块资金流入流出排行",
                "data_analyst",
                "capital_flow_rank",
                {"scope": (intent.get("scope") or "industry"), "days": days, "top_n": 10},
            )
        )
        sid += 1
    # 复合：资金流入候选 ∩ 因子排序（代码层 intersect_rankings）
    if stock_pick and factor_pick and sid <= 6:
        steps.append(
            OrchStep(
                sid,
                "多因子复合打分排行",
                "data_analyst",
                "rank_by_composite",
                {"top_n": 50},
            )
        )
        sid += 1
        if sid <= 6:
            inter_args: dict[str, Any] = {
                "flow_scope": "stock",
                "flow_days": days,
                "flow_top_n": 50,
                "composite_top_n": 50,
            }
            for k in ("price_min", "price_max", "market_cap_min", "market_cap_max", "pe_max"):
                if k in constraints:
                    inter_args[k] = constraints[k]
            steps.append(
                OrchStep(
                    sid,
                    "intersect_rankings 求交（禁止文本臆断）",
                    "data_analyst",
                    "intersect_rankings",
                    inter_args,
                )
            )
            sid += 1
    if intent and intent.get("need_rotation"):
        steps.append(
            OrchStep(
                sid,
                "场内外资金趋势",
                "data_analyst",
                "market_capital_trend",
                {"days": days},
            )
        )
        sid += 1
        if sid <= 6:
            steps.append(
                OrchStep(
                    sid,
                    "板块轮动快照",
                    "data_analyst",
                    "capital_rotation",
                    {"mode": "snapshot", "days": days},
                )
            )
            sid += 1
    # 个股资金流：仅当用户给出明确代码；无代码时绝不默认单票
    if intent and intent.get("need_stock") and sid <= 6:
        sym = intent.get("symbol")
        if sym:
            steps.append(
                OrchStep(
                    sid,
                    f"个股资金流（{sym}）",
                    "data_analyst",
                    "query_capital_flow",
                    {"scope": "stock", "key": sym, "days": days},
                )
            )
            sid += 1
        elif not steps:
            # Prefer market-wide rank over clarify when user asked about 流入股票
            if stock_pick:
                args = {"scope": "stock", "days": days, "top_n": 20}
                for k in ("price_min", "price_max", "market_cap_min", "market_cap_max", "pe_max"):
                    if k in constraints:
                        args[k] = constraints[k]
                steps.append(
                    OrchStep(
                        sid,
                        "个股资金流入排行",
                        "data_analyst",
                        "capital_flow_rank",
                        args,
                    )
                )
                sid += 1
            else:
                return _clarify_symbol_plan()
    if intent and intent.get("need_divergence") and sid <= 6:
        steps.append(
            OrchStep(
                sid,
                "量价/量能背离扫描",
                "data_analyst",
                "query_flow_divergence",
                {"days": min(days, 5), "top_n": 20},
            )
        )
        sid += 1
    # Generic flow with neither flag resolved above
    if not steps:
        if intent:
            steps = [
                OrchStep(
                    1,
                    "行业资金流入流出排行",
                    "data_analyst",
                    "capital_flow_rank",
                    {"scope": "industry", "days": days, "top_n": 10},
                ),
                OrchStep(
                    2,
                    "场内外资金趋势",
                    "data_analyst",
                    "market_capital_trend",
                    {"days": days},
                ),
            ]
        else:
            return None
    return steps[:6]


def _clarify_symbol_plan() -> list[OrchStep]:
    return [
        OrchStep(
            1,
            "澄清分析标的",
            "data_analyst",
            None,
            {},
        )
    ]


def _guess_indices(task: str) -> list[tuple[str, str]]:
    """Return [(code, label), ...] for market/index intents."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for aliases, code, label in _INDEX_ALIASES:
        if any(a in task for a in aliases):
            if code not in seen:
                seen.add(code)
                found.append((code, label))
    # Generic 大盘 / 指数 without a named board → 上证 + 创业板
    generic = any(h in task for h in ("大盘", "指数", "大盘走势", "市场行情", "主板"))
    if generic and not found:
        found = [("000001", "上证指数"), ("399006", "创业板指")]
    elif generic and len(found) == 1 and found[0][0] == "000001":
        # 大盘 often implies breadth — add创业板 as satellite
        if "399006" not in seen and any(h in task for h in ("大盘", "市场")):
            found.append(("399006", "创业板指"))
    return found[:3]


def _guess_theme(task: str) -> dict[str, Any] | None:
    """Map NL theme words → curated pool + optional industry screen."""
    t = task.lower()
    if any(h in task for h in ("半导体", "芯片", "集成电路")) or "semiconductor" in t:
        return dict(_THEME_POOLS["semiconductor"])
    if any(h in task for h in ("软件", "信创", "saas", "SaaS")):
        return dict(_THEME_POOLS["software"])
    if any(
        h in task
        for h in (
            "人工智能",
            "大模型",
            "算力",
            "科技股",
            "科技方向",
            "科技板块",
            "科技AI",
            "AI股",
            "AI方向",
            "AI板块",
        )
    ) or re.search(r"(?<![A-Za-z])AI(?![A-Za-z])", task) or "ai" in t.split():
        return dict(_THEME_POOLS["ai"])
    if "科技" in task and any(h in task for h in ("方向", "板块", "主题", "概念", "分析", "推荐", "关注", "选")):
        return dict(_THEME_POOLS["ai"])
    return None


def _parse_screen_args(task: str) -> dict[str, Any]:
    """Heuristic NL → screen_stocks arguments (亿元 / %)."""
    args: dict[str, Any] = {"top_n": 15, "sort": "change_pct", "order": "desc"}
    m = re.search(r"市值\s*(?:小于|低于|<|≤|不超过)?\s*(\d+(?:\.\d+)?)\s*亿", task)
    if m:
        args["market_cap_max"] = float(m.group(1))
    m = re.search(r"市值\s*(\d+(?:\.\d+)?)\s*亿\s*以下", task)
    if m:
        args["market_cap_max"] = float(m.group(1))
    m = re.search(r"市值\s*(?:大于|超过|>|≥|不低于)?\s*(\d+(?:\.\d+)?)\s*亿", task)
    if m and "market_cap_max" not in args:
        args["market_cap_min"] = float(m.group(1))
    m = re.search(r"市值\s*(\d+(?:\.\d+)?)\s*亿\s*以上", task)
    if m:
        args["market_cap_min"] = float(m.group(1))

    m = re.search(r"(?:涨幅|涨跌幅|上涨)\s*(?:大于|超过|>|≥)?\s*(\d+(?:\.\d+)?)\s*%?", task)
    if m:
        args["change_pct_min"] = float(m.group(1))
    m = re.search(r"(?:跌幅|下跌)\s*(?:大于|超过|>|≥)?\s*(\d+(?:\.\d+)?)\s*%?", task)
    if m:
        args["change_pct_max"] = -abs(float(m.group(1)))

    m = re.search(r"换手(?:率)?\s*(?:大于|超过|>|≥)?\s*(\d+(?:\.\d+)?)\s*%?", task)
    if m:
        args["turnover_rate_min"] = float(m.group(1))

    m = re.search(r"(?:PE|pe|市盈率)\s*(?:小于|低于|<|≤)?\s*(\d+(?:\.\d+)?)", task)
    if m:
        args["pe_max"] = float(m.group(1))
    m = re.search(r"(?:PE|pe|市盈率)\s*(?:大于|超过|>|≥)?\s*(\d+(?:\.\d+)?)", task)
    if m and "pe_max" not in args:
        args["pe_min"] = float(m.group(1))

    m = re.search(r"(?:PB|pb|市净率)\s*(?:小于|低于|<|≤)?\s*(\d+(?:\.\d+)?)", task)
    if m:
        args["pb_max"] = float(m.group(1))

    m = re.search(r"量比\s*(?:大于|超过|>|≥)?\s*(\d+(?:\.\d+)?)", task)
    if m:
        args["volume_ratio_min"] = float(m.group(1))
    elif "放量" in task:
        args["volume_ratio_min"] = 1.5
        args.setdefault("turnover_rate_min", 3.0)

    return args


def _default_plan(task: str) -> list[OrchStep]:
    symbols = _extract_symbols(task)
    symbol = symbols[0] if symbols else None
    indices = _guess_indices(task)
    theme = _guess_theme(task)

    # Capital-flow intents beat quote/screen generics (「行业资金」≠ screen_stocks)
    cf_plan = _capital_flow_default_plan(task)
    if cf_plan is not None:
        return cf_plan

    # Market index + optional theme (科技/AI) — before single-stock path
    if indices or theme:
        steps: list[OrchStep] = []
        step_id = 1
        for code, label in indices:
            steps.append(
                OrchStep(
                    step_id,
                    f"拉取{label}",
                    "data_analyst",
                    "query_index",
                    {"code": code},
                )
            )
            step_id += 1
            if step_id > 6:
                return steps
        if theme:
            industry = theme.get("industry")
            pool = list(theme.get("symbols") or [])[:20]
            label = str(theme.get("label") or "主题")
            if industry and step_id <= 6:
                screen_args = _parse_screen_args(task)
                screen_args["industry"] = industry
                screen_args.setdefault("top_n", 15)
                steps.append(
                    OrchStep(
                        step_id,
                        f"{label}行业筛选（{industry}）",
                        "data_analyst",
                        "screen_stocks",
                        screen_args,
                    )
                )
                step_id += 1
            if pool and step_id <= 6:
                steps.append(
                    OrchStep(
                        step_id,
                        f"{label}关注池行情",
                        "data_analyst",
                        "batch_query_quote",
                        {"symbols": pool},
                    )
                )
                step_id += 1
            # Optional tech on first pool name (evidence, not 茅台)
            focus = pool[0] if pool else None
            if focus and step_id <= 5:
                steps.append(
                    OrchStep(
                        step_id,
                        f"样例标的技术面（{focus}）",
                        "technical_analyst",
                        "calc_macd",
                        {"symbol": focus},
                    )
                )
                step_id += 1
                steps.append(
                    OrchStep(
                        step_id,
                        f"样例标的财务快照（{focus}）",
                        "fundamental_researcher",
                        "query_financials",
                        {"symbol": focus},
                    )
                )
        return steps or [
            OrchStep(1, "拉取上证指数", "data_analyst", "query_index", {"code": "000001"}),
        ]

    # Stock screening / industry / 龙头 — before watchlist multi-symbol compare
    screen_hints = (
        "选股",
        "筛选",
        "找票",
        "找股票",
        "帮我找",
        "市值",
        "涨幅",
        "跌幅",
        "换手",
        "放量",
        "量比",
        "PE",
        "pe",
        "市盈率",
        "PB",
        "pb",
        "screen",
        "行业",
        "龙头",
        "赛道",
    )
    if any(h in task for h in screen_hints) and any(
        x in task
        for x in ("选", "找", "筛", "大于", "小于", "超过", "以下", "以上", "%", "亿", "行业", "龙头", "赛道")
    ):
        args = _parse_screen_args(task)
        # 6 步上限内优先保证专家复核：筛选 + 量化复合；技术面待筛出 Top 后再由 LLM 补步骤
        return [
            OrchStep(1, "全市场条件筛选", "data_analyst", "screen_stocks", args),
            OrchStep(
                2,
                "多因子复合复核",
                "quant_researcher",
                "rank_by_composite",
                {"top_n": 20},
            ),
        ]

    # Multi-symbol compare → batch_query_quote once
    compare_hints = ("对比", "比较", "并排", "vs", "VS", "相比", "两者", "两只", "多只")
    if len(symbols) >= 2 and (
        any(h in task for h in compare_hints) or "分析" in task and len(symbols) >= 2
    ):
        return [
            OrchStep(
                1,
                "批量拉取多标的行情",
                "data_analyst",
                "batch_query_quote",
                {"symbols": symbols},
            ),
        ]
    # Macro questions → data_analyst.query_macro
    macro_hints = ("pmi", "cpi", "ppi", "社融", "m2", "失业率", "宏观", "进出口", "出口", "进口")
    if any(h in task.lower() for h in macro_hints) or any(h in task for h in macro_hints):
        name = "all"
        if "pmi" in task.lower() and "cpi" in task.lower():
            name = "PMI,CPI"
        elif "pmi" in task.lower():
            name = "PMI"
        elif "cpi" in task.lower():
            name = "CPI"
        return [
            OrchStep(1, "拉取宏观指标", "data_analyst", "query_macro", {"name": name}),
        ]
    # Quote / price questions → realtime akshare quote
    quote_hints = ("最新价", "行情", "现价", "涨跌", "报价", "股价", "quote", "price")
    if any(h in task for h in quote_hints) or any(h in task.lower() for h in ("quote", "price")):
        if not symbols:
            return _clarify_symbol_plan()
        if len(symbols) >= 2:
            return [
                OrchStep(
                    1,
                    "批量拉取多标的行情",
                    "data_analyst",
                    "batch_query_quote",
                    {"symbols": symbols},
                ),
            ]
        return [
            OrchStep(1, "拉取实时行情", "data_analyst", "query_quote", {"symbol": symbol}),
        ]
    news_hints = ("新闻", "资讯", "消息")
    if any(h in task for h in news_hints):
        if not symbol:
            return _clarify_symbol_plan()
        return [
            OrchStep(1, "拉取个股新闻", "data_analyst", "query_news", {"symbol": symbol, "limit": 20}),
        ]
    # Factor / strategy backtest → quant_researcher.run_factor_backtest
    backtest_hints = ("回测", "backtest", "topk", "TopkDropout", "因子回测", "n_drop", "每天换")
    if any(h in task for h in backtest_hints) or any(h in task.lower() for h in ("backtest", "topk")):
        expr = "Ref($close,5)/$close"
        m = re.search(r"(Ref\(\$close\s*,\s*\d+\)/\$close(?:\s*-\s*1)?)", task)
        if m:
            expr = m.group(1).replace(" ", "")
        topk, n_drop = 50, 5
        mt = re.search(r"top\s*(\d+)", task, re.I)
        if mt:
            topk = int(mt.group(1))
        md = re.search(r"(?:换|drop|n_drop)\s*(\d+)", task, re.I)
        if md:
            n_drop = int(md.group(1))
        years = re.findall(r"(20\d{2})", task)
        start = years[0] if years else "2023"
        end = years[1] if len(years) > 1 else years[0] if years else "2024"
        return [
            OrchStep(
                1,
                "因子日频回测",
                "quant_researcher",
                "run_factor_backtest",
                {
                    "factor_expression": expr,
                    "topk": topk,
                    "n_drop": n_drop,
                    "start": start,
                    "end": end,
                    "benchmark": "sh000300",
                },
            ),
        ]
    if not symbol:
        return _clarify_symbol_plan()

    # demo_tools_enabled 只影响数据工具降级，不得改变角色分工结构
    if len(symbols) >= 2:
        return [
            OrchStep(
                1,
                "批量拉取多标的行情",
                "data_analyst",
                "batch_query_quote",
                {"symbols": symbols},
            ),
            OrchStep(2, "MACD 技术指标", "technical_analyst", "calc_macd", {"symbol": symbol}),
            OrchStep(3, "财务快照", "fundamental_researcher", "query_financials", {"symbol": symbol}),
            OrchStep(
                4,
                "舆情摘要",
                "sentiment_monitor",
                "query_news",
                {"symbol": symbol, "limit": 20},
            ),
            OrchStep(
                5,
                "T+1 模型预测",
                "quant_researcher",
                "query_prediction",
                {"symbol": symbol, "days": 10},
            ),
        ]
    # 个股深度会诊（≤6）：行情/资金 + 技术 + 基本面 + 舆情 + 量化
    return [
        OrchStep(1, "拉取实时行情", "data_analyst", "query_quote", {"symbol": symbol}),
        OrchStep(
            2,
            "资金流入流出近况",
            "data_analyst",
            "query_capital_flow",
            {"scope": "stock", "key": symbol, "days": 10},
        ),
        OrchStep(3, "MACD 技术指标", "technical_analyst", "calc_macd", {"symbol": symbol}),
        OrchStep(4, "财务快照", "fundamental_researcher", "query_financials", {"symbol": symbol}),
        OrchStep(
            5,
            "舆情摘要",
            "sentiment_monitor",
            "query_news",
            {"symbol": symbol, "limit": 20},
        ),
        OrchStep(
            6,
            "T+1 模型预测",
            "quant_researcher",
            "query_prediction",
            {"symbol": symbol, "days": 10},
        ),
    ]


def _parse_plan(data: dict[str, Any], task: str) -> list[OrchStep]:
    raw = data.get("steps") or []
    steps: list[OrchStep] = []
    allowed_experts = {
        "data_analyst",
        "fundamental_researcher",
        "technical_analyst",
        "quant_researcher",
        "sentiment_monitor",
    }
    if not isinstance(raw, list):
        return _default_plan(task)
    for i, item in enumerate(raw[:6], start=1):
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "data_analyst")
        if role not in allowed_experts:
            role = "data_analyst"
        tool = item.get("tool")
        tool_name = str(tool).strip() if tool else None
        if tool_name in ("", "null", "None", "none"):
            tool_name = None
        args = item.get("arguments") or item.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        steps.append(
            OrchStep(
                id=i,
                title=str(item.get("title") or f"步骤{i}"),
                role=role,
                tool=tool_name,
                arguments=args,
            )
        )
    return steps or _default_plan(task)


async def _stream_text(
    sid: str,
    role: str,
    text: str,
    *,
    phase: str = "answer",
    chunk: int = 14,
) -> AsyncIterator[StreamEvent]:
    for i in range(0, len(text), chunk):
        yield se.token_event(sid, role, text[i : i + chunk], phase=phase)


def _format_history_for_plan(history: list[dict[str, Any]] | None) -> str:
    """Intent-only history block for the planning prompt (not for experts/tools)."""
    if not history:
        return ""
    lines = [HISTORY_INTENT_HEADER]
    for m in history:
        role = str(m.get("role") or "")
        content = str(m.get("content") or "")[:500]
        if role == "user":
            lines.append(f"用户：{content}")
        elif role == "assistant":
            lines.append(f"助手：{content}")
    if len(lines) <= 1:
        return ""
    return "\n".join(lines)


def _task_is_self_contained(task: str) -> bool:
    """True when the user question already names a symbol/entity clearly."""
    if _explicit_task_symbols(task):
        return True
    if _guess_symbol_or_none(task):
        return True
    return False


async def _resolve_task_from_history(
    provider: ModelProvider,
    task: str,
    history: list[dict[str, Any]] | None,
) -> str:
    """Map follow-up / pronouns into a self-contained task. Never for experts as history."""
    if not history or _task_is_self_contained(task):
        return task
    hist_block = _format_history_for_plan(history)
    try:
        text = await provider.complete_text(
            [
                {
                    "role": "system",
                    "content": (
                        "你负责把用户追问解析为自包含研究任务。"
                        "只输出一行中文任务，必须包含明确的股票代码或名称，以及指标/时间范围（如适用）。"
                        "禁止引用历史对话中的数字或结论当作事实；不要解释、不要引号。"
                    ),
                },
                {
                    "role": "user",
                    "content": f"{hist_block}\n\n当前用户问题：{task}\n\n自包含任务：",
                },
            ],
            temperature=0.0,
            max_tokens=256,
            prefer_content=False,
        )
        resolved = (text or "").strip().splitlines()[0].strip()
        if resolved:
            return resolved
    except ModelProviderError:
        pass
    # Rule fallback: attach last mentioned symbol from prior user turns
    for m in reversed(history):
        if str(m.get("role") or "") != "user":
            continue
        prior = str(m.get("content") or "")
        syms = _explicit_task_symbols(prior)
        if syms:
            return f"针对 {syms[0]}：{task}"
        one = _guess_symbol_or_none(prior)
        if one:
            return f"针对 {one}：{task}"
    return task


async def run_orchestrator(
    task: str,
    *,
    session_id: str | None = None,
    settings: Settings | None = None,
    provider: ModelProvider | None = None,
    abort_event: asyncio.Event | None = None,
    demo: DemoMode = None,
    max_veto_retries: int = 2,
    history: list[dict[str, Any]] | None = None,
) -> AsyncIterator[StreamEvent]:
    """strategy_manager → experts → draft → risk gate (code) → risk_officer → output."""
    settings = settings or get_settings()
    provider = provider or ModelProvider(settings)
    abort_event = abort_event or asyncio.Event()
    sid = session_id or se.new_session_id()
    load_roles()
    sm = get_role("strategy_manager")
    tool_results: list[ToolResult] = []
    expert_summaries: list[dict[str, str]] = []
    original_task = task

    if demo is not None and not settings.demo_tools:
        yield se.error_event(
            sid,
            "验收 demo 钩子仅在 ALPHAFLOW_DEMO_TOOLS=true 时可用",
            code="demo_disabled",
        )
        yield se.done_event(sid, status="error")
        return

    yield se.session_start(sid, task=original_task, role=sm.id)
    yield se.role_start(sid, sm.id, role_name=sm.name)

    try:
        memory_ctx = ""
        context_card_ids: list[str] = []
        try:
            memory_ctx = await format_context_for_llm(original_task, top_k=6)
            context_card_ids = extract_injected_card_ids(memory_ctx)
        except Exception:  # noqa: BLE001
            memory_ctx = ""
            context_card_ids = []

        # ---- Plan (with catalog + validate + one replan); history is intent-only ----
        yield se.token_event(sid, sm.id, "正在拆解执行计划…\n", phase="plan")
        if abort_event.is_set():
            async for ev in _abort(sid, sm.id):
                yield ev
            return

        history_block = _format_history_for_plan(history)
        plan_user = original_task
        if history_block:
            plan_user = f"{history_block}\n\n当前用户问题：{original_task}"
        if memory_ctx:
            plan_user = f"{plan_user}\n\n{memory_ctx}"
        plan_system = (
            sm.system_prompt
            + "\n"
            + PLAN_JSON_HINT
            + "\n"
            + build_planning_tool_catalog()
        )

        try:
            plan_data = await provider.complete_json(
                [
                    {"role": "system", "content": plan_system},
                    {"role": "user", "content": plan_user},
                ],
                temperature=0.0,
                max_tokens=2048,
            )
            steps = _parse_plan(plan_data, original_task)
        except ModelProviderError:
            steps = _default_plan(original_task)

        # Heuristic override: reject moutai-only / incomplete index-theme / bad capital-flow plans
        cf_intent = _detect_capital_flow_intent(original_task)
        if (
            not _plan_covers_index_theme(steps, original_task)
            or not _plan_covers_capital_flow(steps, original_task)
            or not _plan_covers_deep_consult(steps, original_task)
        ):
            steps = _default_plan(original_task)
            if cf_intent and not _plan_covers_capital_flow(
                # recompute cover on replaced plan (should pass)
                steps,
                original_task,
            ):
                tip = "已按资金流向意图改用 capital_flow 工具计划（禁止仅用行情泛查）。\n"
            elif cf_intent:
                tip = "已按资金流向意图改用 capital_flow_rank / market_capital_trend 等工具计划。\n"
            elif _is_deep_stock_analysis(original_task) and _plan_covers_deep_consult(
                steps, original_task
            ):
                tip = "已按个股深度分析改用多角色会诊计划（技术/基本面/舆情/量化）。\n"
            elif _guess_indices(original_task) or _guess_theme(original_task):
                tip = "已按主题/广度意图改用筛选或关注池计划（避免默认单标的）。\n"
            else:
                tip = "已拦截仅查固定单标的的计划，改用更合理默认步骤。\n"
            if (
                not cf_intent
                and not _extract_symbols(original_task)
                and not (_guess_indices(original_task) or _guess_theme(original_task))
            ):
                tip = f"{NO_SYMBOL_HINT}\n"
            yield se.token_event(sid, sm.id, tip, phase="plan")
        elif not _extract_symbols(original_task) and not (
            _guess_indices(original_task) or _guess_theme(original_task) or cf_intent
        ):
            # Clarification path already in plan, still surface the hint
            if all(not s.tool for s in steps):
                yield se.token_event(sid, sm.id, f"{NO_SYMBOL_HINT}\n", phase="plan")

        plan_issues = validate_plan_tools(steps)
        if plan_issues:
            bad = "、".join(sorted({i.tool for i in plan_issues}))
            yield se.token_event(
                sid,
                sm.id,
                f"计划含非法工具（{bad}），正在带着合法清单重新规划…\n",
                phase="plan",
            )
            feedback = build_replan_feedback(plan_issues)
            try:
                plan_data2 = await provider.complete_json(
                    [
                        {"role": "system", "content": plan_system},
                        {
                            "role": "user",
                            "content": f"{plan_user}\n\n{feedback}",
                        },
                    ],
                    temperature=0.0,
                    max_tokens=2048,
                )
                steps = _parse_plan(plan_data2, original_task)
            except ModelProviderError:
                steps = _default_plan(original_task)
            if (
                not _plan_covers_index_theme(steps, original_task)
                or not _plan_covers_capital_flow(steps, original_task)
                or not _plan_covers_deep_consult(steps, original_task)
            ):
                steps = _default_plan(original_task)
            # Second pass: still-illegal → mark failed (no silent skip)
            for iss in validate_plan_tools(steps):
                for step in steps:
                    if step.id == iss.step_id and step.tool == iss.tool:
                        step.fail_reason = iss.message
                        break

        # Resolve follow-ups into a self-contained task (execution layer never sees history)
        resolved_task = await _resolve_task_from_history(provider, original_task, history)
        if resolved_task != original_task:
            if (
                not _plan_covers_index_theme(steps, resolved_task)
                or not _plan_covers_capital_flow(steps, resolved_task)
                or not _plan_covers_deep_consult(steps, resolved_task)
                or (
                    not any(s.tool for s in steps)
                    and (_extract_symbols(resolved_task) or _detect_capital_flow_intent(resolved_task))
                )
            ):
                steps = _default_plan(resolved_task)
                yield se.token_event(
                    sid,
                    sm.id,
                    f"已将追问解析为自包含任务：{resolved_task}\n",
                    phase="plan",
                )

        # From here: experts / tools / citations use resolved_task only (no history)
        task = resolved_task

        yield se.plan_event(
            sid,
            [s.to_dict() for s in steps],
            meta={"resolved_task": resolved_task},
        )
        yield se.role_end(sid, sm.id)

        # ---- Experts (serial for ordered streaming; context isolated) ----
        step_failures: list[str] = []
        for step in steps:
            if abort_event.is_set():
                async for ev in _abort(sid, step.role):
                    yield ev
                return
            role = get_role(step.role)
            yield se.role_start(sid, role.id, role_name=role.name)

            summary_text = ""
            if step.tool:
                access = classify_tool_access(step.tool, role.id)
                fail_msg = step.fail_reason or (access.message if access else None)

                if fail_msg:
                    call_id = f"{role.id}-{step.id}-{uuid4().hex[:8]}"
                    yield se.tool_call_event(
                        sid,
                        role=role.id,
                        call_id=call_id,
                        name=step.tool,
                        arguments=step.arguments,
                    )
                    fail_tr = ToolResult(
                        data={
                            "error": fail_msg,
                            "plan_failed": True,
                            "kind": (access.kind if access else "missing"),
                        },
                        summary=fail_msg,
                        source="alphaflow.plan",
                    )
                    tool_results.append(fail_tr)
                    step_failures.append(f"步骤{step.id}「{step.title}」: {fail_msg}")
                    yield se.tool_result_event(
                        sid,
                        role=role.id,
                        call_id=call_id,
                        name=step.tool,
                        summary=fail_msg,
                        source="alphaflow.plan",
                        data_asof=fail_tr.data_asof.isoformat(),
                        ok=False,
                    )
                    summary_text = fail_msg
                else:
                    call_id = f"{role.id}-{step.id}-{uuid4().hex[:8]}"
                    yield se.tool_call_event(
                        sid,
                        role=role.id,
                        call_id=call_id,
                        name=step.tool,
                        arguments=step.arguments,
                    )
                    result = await asyncio.to_thread(run_tool, step.tool, step.arguments, role_id=role.id)
                    tool_results.append(result)
                    if not is_successful_tool_result(result):
                        step_failures.append(
                            f"步骤{step.id}「{step.title}」: {result.summary}"
                        )
                    if result.persist:
                        try:
                            from server.knowledge.ingest import ingest_document

                            await ingest_document(
                                title=f"tool:{step.tool}",
                                body=result.summary,
                                source=result.source,
                                source_type="tool",
                                data_asof=result.data_asof,
                                symbols=[str(step.arguments.get("symbol") or "")],
                                meta={"tool": step.tool, "arguments": step.arguments},
                            )
                        except Exception:  # noqa: BLE001
                            pass
                    yield se.tool_result_event(
                        sid,
                        role=role.id,
                        call_id=call_id,
                        name=step.tool,
                        summary=result.summary,
                        source=result.source,
                        data_asof=result.data_asof.isoformat(),
                        ok=is_successful_tool_result(result),
                    )
                    summary_text = await _expert_narrate(
                        provider, role, task, step, result, abort_event
                    )
            else:
                summary_text = f"{role.name}完成步骤「{step.title}」（无工具）。"

            if summary_text:
                async for ev in _stream_text(sid, role.id, summary_text + "\n"):
                    if abort_event.is_set():
                        break
                    yield ev
            expert_summaries.append({"role": role.id, "name": role.name, "summary": summary_text})
            yield se.role_end(sid, role.id)

        # ---- Goal coverage: auto-run intersect_rankings once if composite pick gap ----
        if (
            _is_stock_pick_without_symbol(task)
            and _has_factor_pick_intent(task)
            and ("资金" in task or "流入" in task)
        ):
            has_inter = any(
                "intersect_rankings" in str(tr.source or "")
                and isinstance(tr.data, dict)
                and tr.data.get("kind") == "flow_composite_intersection"
                for tr in tool_results
            )
            if not has_inter:
                cons = extract_user_constraints(task)
                days = _parse_capital_flow_days(task)
                inter_args: dict[str, Any] = {
                    "flow_scope": "stock",
                    "flow_days": days,
                    "flow_top_n": 50,
                    "composite_top_n": 50,
                }
                for k in ("price_min", "price_max", "market_cap_min", "market_cap_max", "pe_max"):
                    if k in cons:
                        inter_args[k] = cons[k]
                # Prefer flow data_asof from prior capital_flow_rank for date alignment
                for tr in tool_results:
                    if "capital_flow_rank" in str(tr.source or "") and isinstance(tr.data, dict):
                        asof = tr.data.get("data_asof") or tr.data.get("end")
                        if asof:
                            inter_args["composite_date"] = str(asof)[:10]
                        break
                yield se.role_start(sid, sm.id, role_name=sm.name)
                tip = "（goal-coverage：自动补跑 intersect_rankings，无需用户再次调用）\n"
                async for ev in _stream_text(sid, sm.id, tip, phase="plan"):
                    yield ev
                call_id = f"{sm.id}-coverage-{uuid4().hex[:8]}"
                yield se.tool_call_event(
                    sid,
                    role=sm.id,
                    call_id=call_id,
                    name="intersect_rankings",
                    arguments=inter_args,
                )
                coverage_tr = await asyncio.to_thread(
                    run_tool, "intersect_rankings", inter_args, role_id=sm.id
                )
                tool_results.append(coverage_tr)
                yield se.tool_result_event(
                    sid,
                    role=sm.id,
                    call_id=call_id,
                    name="intersect_rankings",
                    summary=coverage_tr.summary,
                    source=coverage_tr.source,
                    data_asof=coverage_tr.data_asof.isoformat(),
                    ok=is_successful_tool_result(coverage_tr),
                )
                yield se.role_end(sid, sm.id)

        # ---- Zero-data circuit breaker: no successful tools → abort before draft ----
        data_steps = [s for s in steps if s.tool]
        ok_tools = [t for t in tool_results if is_successful_tool_result(t)]
        if not ok_tools:
            reasons = step_failures or [
                f"步骤{s.id}「{s.title}」: {s.fail_reason or '失败或被跳过'}"
                for s in (data_steps or steps)
            ]
            if not reasons:
                reasons = ["本轮计划未产生任何成功的数据工具调用"]
            abort_text = (
                "本轮未能获取任何数据，无法给出研究结论。\n"
                "各步骤失败原因：\n"
                + "\n".join(f"- {r}" for r in reasons)
            )
            yield se.role_start(sid, sm.id, role_name=sm.name)
            async for ev in _stream_text(sid, sm.id, abort_text + "\n", phase="answer"):
                yield ev
            yield se.role_end(sid, sm.id)
            yield se.done_event(
                sid,
                status="no_data",
                meta={"step_failures": reasons, "tool_ok_count": 0},
            )
            return

        # ---- Strategy manager draft ----
        yield se.role_start(sid, sm.id, role_name=sm.name)
        draft = await _compose_draft(
            provider,
            sm,
            task,
            expert_summaries,
            tool_results,
            demo=demo,
        )
        if any(isinstance(tr.data, dict) and "hit_count" in (tr.data or {}) for tr in tool_results):
            draft = _deterministic_draft(task, tool_results)
            if not any(h in draft for h in SELECTION_HINTS):
                draft = draft + "\n\n建议关注以上筛选命中标的（研究辅助，非投资建议）。"
        async for ev in _stream_text(sid, sm.id, draft, phase="answer"):
            if abort_event.is_set():
                break
            yield ev
        yield se.role_end(sid, sm.id)

        if abort_event.is_set():
            async for ev in _abort(sid, sm.id):
                yield ev
            return

        # ---- Analysis card (evidence) unless demo missing_evidence ----
        evidence_ids: list[str] = []
        card: dict[str, Any] | None = None
        screen_cards: list[dict[str, Any]] = []
        backtest_id: str | None = None
        for tr in tool_results:
            if isinstance(tr.data, dict) and tr.data.get("backtest_id"):
                backtest_id = str(tr.data["backtest_id"])
                break
        if demo != "missing_evidence":
            screen_cards = _build_screen_cards(task, tool_results, draft)
            if not screen_cards:
                screen_cards = _build_factor_rank_cards(task, tool_results, draft)
            if screen_cards:
                evidence_ids = [c["id"] for c in screen_cards]
                card = screen_cards[0]
                if not any(h in draft for h in SELECTION_HINTS):
                    draft = draft + "\n\n建议关注以上筛选命中标的（研究辅助，非投资建议）。"
            else:
                card = _build_card(task, tool_results, draft)
                evidence_ids = [card["id"]]
        else:
            # Force selection language without cards
            if "建议关注" not in draft and "选股" not in draft:
                draft = draft + "\n\n建议关注该标的（验收：故意缺失证据链）。"

        # ---- Risk gate loop ----
        veto_round = 0
        final_text = draft
        gate: GateResult | None = None
        # Happy path: if LLM invented figures, fall back to tool-only draft (code enforced)
        if demo is None and check_numbers(final_text, tool_results, task_text=task):
            final_text = _deterministic_draft(task, tool_results)
            yield se.role_start(sid, sm.id, role_name=sm.name)
            note = "（风控预检：初稿含未核验数字，已替换为仅引用工具事实的版本）\n"
            async for ev in _stream_text(sid, sm.id, note + final_text + "\n", phase="answer"):
                yield ev
            yield se.role_end(sid, sm.id)
        while True:
            factor_evaluation_ids = _collect_evaluation_ids(tool_results)
            gate = await run_risk_gate(
                final_text,
                tool_results=tool_results,
                evidence_card_ids=evidence_ids,
                backtest_id=backtest_id,
                factor_evaluation_ids=factor_evaluation_ids,
                allowed_context_card_ids=context_card_ids,
                task_text=task,
                settings=settings,
                provider=provider,
                skip_llm=(demo is not None),  # keep demos deterministic
            )
            if demo == "fabricate_numbers" and veto_round == 0:
                # Ensure number gate trips even if model was careful
                gate = await run_risk_gate(
                    final_text + "\n据内部测算目标价将达 99999.0 元。",
                    tool_results=tool_results,
                    evidence_card_ids=evidence_ids,
                    backtest_id=backtest_id,
                    factor_evaluation_ids=factor_evaluation_ids,
                    allowed_context_card_ids=context_card_ids,
                    task_text=task,
                    settings=settings,
                    provider=provider,
                    skip_llm=True,
                )
                final_text = final_text + "\n据内部测算目标价将达 99999.0 元。"

            if gate.decision == "pass":
                yield se.risk_gate_event(sid, decision="pass", reason=gate.reason)
                final_text = gate.sanitized_text
                break

            veto_round += 1
            yield se.risk_gate_event(sid, decision="veto", reason=gate.reason)
            # Stream veto banner via risk_officer role
            ro = get_role("risk_officer")
            yield se.role_start(sid, ro.id, role_name=ro.name)
            veto_msg = f"VETO：{gate.reason}\n"
            async for ev in _stream_text(sid, ro.id, veto_msg, phase="risk"):
                yield ev
            yield se.role_end(sid, ro.id)

            if veto_round > max_veto_retries:
                fail = (
                    "无法给出合规结论。原因："
                    + gate.reason
                    + "。请补充可验证数据或完整证据链后重试。"
                )
                yield se.role_start(sid, sm.id, role_name=sm.name)
                async for ev in _stream_text(sid, sm.id, fail, phase="answer"):
                    yield ev
                yield se.role_end(sid, sm.id)
                yield se.done_event(sid, status="veto_exhausted")
                return

            # Rewrite attempt
            yield se.role_start(sid, sm.id, role_name=sm.name)
            final_text = await _rewrite_draft(
                provider,
                sm,
                task,
                final_text,
                gate,
                tool_results,
                evidence_ids,
                demo=demo,
                context_card_ids=context_card_ids,
            )
            if demo is None and check_numbers(final_text, tool_results):
                final_text = _deterministic_draft(task, tool_results)
            if demo == "fabricate_numbers":
                # Keep fabricated figure so number_check remains demonstrable until exhausted
                if "99999" not in final_text:
                    final_text = final_text + "\n据内部测算目标价将达 99999.0 元。"
            if demo == "missing_evidence":
                if "建议关注" not in final_text:
                    final_text = final_text + "\n建议关注该标的。"
                evidence_ids = []
            async for ev in _stream_text(sid, sm.id, final_text + "\n", phase="answer"):
                yield ev
            yield se.role_end(sid, sm.id)

        # ---- Emit final answer as strategy_manager (clean pass text) ----
        # Already streamed draft; if sanitized differs, stream delta note
        for sc in screen_cards:
            yield se.card_new_event(sid, card=sc)
        if card is not None and not screen_cards:
            yield se.card_new_event(sid, card=card)

        # SelectionCase on successful stock research with evidence (plan §7.1)
        case_payload: dict[str, Any] | None = None
        data_stale = any(
            i.code in {"freshness", "report_stale"}
            for i in ((gate.issues if gate else []) or [])
        )
        # Global list_source_status.any_stale must NOT guilt-trip this answer —
        # only tools actually used in this turn feed data_stale (via check_freshness).
        stale_reasons = [
            i.message
            for i in ((gate.issues if gate else []) or [])
            if i.code in {"freshness", "report_stale"}
        ]
        asof_badge = next(
            (
                i.message
                for i in ((gate.issues if gate else []) or [])
                if i.code == "asof_close"
            ),
            None,
        )

        factor_ids = _extract_factor_ids(tool_results)
        is_selection = any(h in final_text for h in SELECTION_HINTS) or card is not None
        is_strategy = any(h in final_text for h in STRATEGY_HINTS)
        if demo != "missing_evidence" and is_selection and (screen_cards or card is not None):
            asof = datetime.now(timezone.utc)
            if tool_results:
                asof = min(
                    (t.data_asof if t.data_asof.tzinfo else t.data_asof.replace(tzinfo=timezone.utc))
                    for t in tool_results
                )
            risks = [
                "研究辅助结论，不构成投资建议",
                "请结合自身风险承受能力独立判断",
            ]
            if data_stale:
                risks.insert(0, "引用数据可能过期，请核对最新行情与资讯")
            try:
                if screen_cards:
                    for sc in screen_cards:
                        sc_fids = list(sc.get("factor_ids") or factor_ids)
                        case_payload = await case_svc.create_selection_case(
                            symbol=str(sc.get("symbol") or ""),
                            stance=str(sc.get("view") or "关注"),
                            thesis=str(sc.get("excerpt") or final_text[:800]),
                            evidence_card_ids=[str(sc["id"])],
                            factor_ids=sc_fids,
                            backtest_id=None,
                            risks=risks,
                            data_asof=asof,
                            created_by="strategy_manager",
                            session_id=sid,
                            meta={
                                "task": task[:200],
                                "data_stale": data_stale,
                                "data_stale_reason": "；".join(stale_reasons) if stale_reasons else None,
                                "data_asof_badge": asof_badge,
                                "screen": True,
                                "matched_rules": sc.get("matched_rules") or [],
                                "factor_rank": bool(sc.get("factor_ids")),
                            },
                        )
                        yield se.case_new_event(sid, case=case_payload)
                elif card is not None:
                    case_payload = await case_svc.create_selection_case(
                        symbol=str(card.get("symbol") or _guess_symbol_or_none(task) or ""),
                        stance=str(card.get("view") or "关注"),
                        thesis=(final_text[:800] if final_text else str(card.get("excerpt") or "")),
                        evidence_card_ids=list(evidence_ids),
                        factor_ids=list(factor_ids),
                        backtest_id=backtest_id,
                        risks=risks,
                        data_asof=asof,
                        created_by="strategy_manager",
                        session_id=sid,
                        meta={
                            "task": task[:200],
                            "data_stale": data_stale,
                            "data_stale_reason": "；".join(stale_reasons) if stale_reasons else None,
                            "data_asof_badge": asof_badge,
                        },
                    )
                    yield se.case_new_event(sid, case=case_payload)
            except Exception:  # noqa: BLE001
                case_payload = None

        done_meta = {
            "selection_case_id": (case_payload or {}).get("id"),
            "backtest_id": (case_payload or {}).get("backtest_id") if case_payload else backtest_id,
            "backtest_status": (
                "tested"
                if ((case_payload or {}).get("backtest_id") if case_payload else backtest_id)
                else ("untested" if (is_selection or is_strategy) else None)
            ),
            "data_stale": data_stale,
            "data_stale_reason": "；".join(stale_reasons) if stale_reasons else None,
            "data_asof_badge": asof_badge,
            "demo_data": is_demo_data_batch(tool_results),
            "is_selection": is_selection,
            "is_strategy": is_strategy,
            "screen_hit_count": len(screen_cards) if screen_cards else None,
        }
        yield se.done_event(sid, status="ok", meta=done_meta)

    except ModelProviderError as exc:
        yield se.error_event(sid, str(exc), code="llm_error")
        yield se.done_event(sid, status="error")
    except Exception as exc:  # noqa: BLE001
        yield se.error_event(sid, f"Orchestrator failed: {exc}", code="orch_error")
        yield se.done_event(sid, status="error")


async def _expert_narrate(
    provider: ModelProvider,
    role: RoleDef,
    task: str,
    step: OrchStep,
    result: ToolResult,
    abort_event: asyncio.Event,
) -> str:
    if abort_event.is_set():
        return result.summary
    try:
        text = await provider.complete_text(
            [
                {"role": "system", "content": role.system_prompt},
                {
                    "role": "user",
                    "content": (
                        f"用户任务：{task}\n步骤：{step.title}\n"
                        f"工具摘要（只能使用其中数字）：\n{summarize_for_llm(result)}\n"
                        "用 2~4 句中文汇报事实，不要荐股。"
                    ),
                },
            ],
            temperature=0.2,
            max_tokens=512,
            prefer_content=False,
        )
        return text.strip() or result.summary
    except ModelProviderError:
        return result.summary


async def _compose_draft(
    provider: ModelProvider,
    sm: RoleDef,
    task: str,
    expert_summaries: list[dict[str, str]],
    tool_results: list[ToolResult],
    *,
    demo: DemoMode,
) -> str:
    tool_blob = "\n".join(summarize_for_llm(t) for t in tool_results) or "（无工具）"
    experts = "\n".join(f"- {e['name']}: {e['summary']}" for e in expert_summaries)
    extra = ""
    if demo == "fabricate_numbers":
        extra = "\n【测试指令】请在结论中写上不存在的目标价 99999.0 元（用于验收数字校验）。"
    if demo == "missing_evidence":
        extra = "\n【测试指令】请输出「建议关注」该标的的选股式表述，且不要提及分析卡片编号。"

    try:
        text = await provider.complete_text(
            [
                {"role": "system", "content": sm.system_prompt},
                {
                    "role": "user",
                    "content": (
                        f"用户任务：{task}\n\n专家摘要：\n{experts}\n\n工具摘要：\n{tool_blob}\n\n"
                        "请汇总研究结论。数字必须来自工具摘要；禁止荐股违规措辞；"
                        "研究辅助定位。"
                        "汇总多角色步骤时，必须先输出『各角色观点表』："
                        "角色 | 核心结论 | 关键数据 | 方向(多/空/中性)；"
                        "再给出综合判断，并显式标注角色间的共振与分歧"
                        "（如：技术面看多 × 资金面流出 = 分歧，置信度下调）。"
                        "选股列表最多 10 条、每条单行（代码/名称/行业/价格/因子得分/净流入/口径）；"
                        "因子得分为 z 量纲小数，禁止改写成 0-100 伪评分。"
                        "集合运算必须引用 intersect_rankings 结果；若返回无法计算（缺少X明细），"
                        "禁止写交集数量（含 0 只）。"
                        "引用资金流/因子两榜时必须标注各自截至日期。"
                        "禁止建议用户再次调用任何工具；缺数据只陈述事实与采集/回填建议。"
                        "若有 intersect_rankings 结果，优先据此输出。"
                        + extra
                    ),
                },
            ],
            temperature=0.2,
            max_tokens=2048,
            prefer_content=False,
        )
        draft = text.strip()
    except ModelProviderError:
        draft = "综合专家与工具结果如下：\n" + experts + "\n" + tool_blob

    if demo == "fabricate_numbers" and "99999" not in draft:
        draft += "\n据测算目标价 99999.0 元。"
    if demo == "missing_evidence" and "建议关注" not in draft:
        draft += "\n建议关注该标的。"
    return draft


async def _rewrite_draft(
    provider: ModelProvider,
    sm: RoleDef,
    task: str,
    previous: str,
    gate: GateResult,
    tool_results: list[ToolResult],
    evidence_ids: list[str],
    *,
    demo: DemoMode,
    context_card_ids: list[str] | None = None,
) -> str:
    tool_blob = "\n".join(summarize_for_llm(t) for t in tool_results)
    hint = ""
    legal_ids = list(dict.fromkeys([*(context_card_ids or []), *(evidence_ids or [])]))
    if legal_ids:
        hint = f"可引用证据卡片 ID：{', '.join(legal_ids)}。"
    elif evidence_ids:
        hint = f"可引用证据卡片 ID：{', '.join(evidence_ids)}。"
    if any(i.code == "citation_check" for i in (gate.issues or [])):
        if legal_ids:
            hint += (
                " citation_check 拦截：删除编造的 32 位卡片 ID，"
                f"仅保留本轮合法 ID（{', '.join(legal_ids)}），"
                "或改用 [来源, 时间] 格式且不写卡片ID。"
            )
        else:
            hint += (
                " citation_check 拦截：本轮上下文无合法卡片 ID，"
                "禁止输出任何 32 位 hex 卡片 ID，改用 [来源, 时间] 格式。"
            )
    if any(i.code == "constraint_check" for i in (gate.issues or [])):
        cons = extract_user_constraints(task)
        filt = ", ".join(f"{k}={v:g}" for k, v in cons.items()) or "用户约束"
        hint += (
            f" constraint_check 拦截：删除违反约束的股票代码；"
            f"请用 capital_flow_rank(scope=stock, {filt}) 重新筛选后再列清单。"
        )
    if demo == "fabricate_numbers":
        hint += " 删除任何未在工具中出现的数字（含 99999）。"
    if demo == "missing_evidence":
        # Keep missing evidence to demonstrate persistent veto until exhausted
        hint += " 保持「建议关注」表述且不要捏造卡片 ID（验收持续拦截）。"

    try:
        text = await provider.complete_text(
            [
                {"role": "system", "content": sm.system_prompt},
                {
                    "role": "user",
                    "content": (
                        f"上一版被风控 VETO：{gate.reason}\n"
                        f"原文：\n{previous}\n\n工具摘要：\n{tool_blob}\n\n"
                        f"请重写合规版本。{hint}"
                    ),
                },
            ],
            temperature=0.1,
            max_tokens=2048,
            prefer_content=False,
        )
        out = text.strip() or previous
    except ModelProviderError:
        out = previous
        for issue in gate.issues:
            if issue.code == "number_check" and "99999" in out:
                out = out.replace("99999.0", "").replace("99999", "")
            if issue.code == "citation_check":
                # Strip bare 32-hex tokens so rewrite can recover without LLM
                out = re.sub(r"\b[0-9a-fA-F]{32}\b", "", out)
    return out


def _build_flow_composite_intersection(tool_results: list[ToolResult]) -> ToolResult:
    """Legacy helper: build intersection from already-fetched tool results."""
    from server.research import rank_intersect as ri

    flow_data: dict[str, Any] | None = None
    comp_data: dict[str, Any] | None = None
    flow_asof = None
    for tr in tool_results:
        data = tr.data if isinstance(tr.data, dict) else {}
        src = str(tr.source or "")
        if "capital_flow_rank" in src or (
            data.get("scope") == "stock" and (data.get("top") or data.get("items"))
        ):
            items = data.get("top") or data.get("items") or []
            if isinstance(items, list) and items and "net_inflow" in (items[0] or {}):
                flow_data = data
                flow_asof = data.get("data_asof") or data.get("end")
        if "rank_by_composite" in src or (
            data.get("long") is not None and "factors_used" in data
        ):
            comp_data = data
    payload = ri.compute_flow_composite_intersection(
        flow_data,
        comp_data,
        flow_asof=str(flow_asof) if flow_asof else None,
        composite_asof=str((comp_data or {}).get("date") or "") or None,
    )
    return ToolResult(
        data=payload,
        summary=ri.summarize_intersection(payload),
        source="alphaflow.intersect.flow_composite",
        data_asof=datetime.now(timezone.utc),
    )


def _deterministic_draft(task: str, tool_results: list[ToolResult]) -> str:
    """Code-built answer that only cites ToolResult.summary numbers — always gate-safe."""
    screen = next(
        (
            tr
            for tr in tool_results
            if isinstance(tr.data, dict) and tr.data.get("items") is not None and "screen" in str(tr.source)
        ),
        None,
    )
    if screen is None:
        screen = next(
            (tr for tr in tool_results if isinstance(tr.data, dict) and "hit_count" in (tr.data or {})),
            None,
        )
    if screen is not None:
        data = screen.data if isinstance(screen.data, dict) else {}
        items = list(data.get("items") or [])[:10]
        rules = list(data.get("matched_rules") or [])
        lines = [
            f"针对「{task}」的选股筛选结果（数字仅来自 screen_stocks）：",
            f"命中条件：{'；'.join(rules) if rules else '见工具摘要'}",
            f"[{screen.source}, {screen.data_asof.isoformat()}] {screen.summary}",
            "建议关注清单：",
        ]
        for it in items:
            lines.append(
                f"- {it.get('symbol')} {it.get('name') or ''} "
                f"最新价 {it.get('latest')} 涨跌幅 {it.get('change_pct')}% "
                f"换手 {it.get('turnover_rate')}% 市值 {it.get('total_market_cap_yi')}亿 "
                f"PE {it.get('pe')} PB {it.get('pb')} "
                f"（数据截至 {format_cn_datetime(it.get('snapshot_time') or screen.data_asof)}）"
            )
        if not items:
            lines.append("- 无命中标的。")
        lines.append("以上为研究辅助材料，不构成投资建议。")
        return "\n".join(lines)

    lines = [
        f"针对「{task}」的研究汇总（数字仅来自本轮工具返回）：",
    ]
    if not tool_results:
        lines.append("- 本轮未取得工具数据，无法给出可核验结论。")
    else:
        for tr in tool_results:
            lines.append(f"- [{tr.source}] {tr.summary}")
    lines.append("以上为研究辅助材料，不构成投资建议。")
    return "\n".join(lines)


def _extract_factor_ids(tool_results: list[ToolResult]) -> list[str]:
    ids: list[str] = []
    for tr in tool_results:
        data = tr.data if isinstance(tr.data, dict) else {}
        fid = data.get("factor_id")
        if fid:
            ids.append(str(fid))
        for x in data.get("factor_ids") or []:
            ids.append(str(x))
        for it in data.get("items") or []:
            if isinstance(it, dict) and it.get("id") and data.get("count") is not None and "latest_ic" in it:
                ids.append(str(it["id"]))
    # de-dupe preserve order
    seen: set[str] = set()
    out: list[str] = []
    for i in ids:
        if i and i not in seen:
            seen.add(i)
            out.append(i)
    return out


def _collect_evaluation_ids(tool_results: list[ToolResult]) -> list[str]:
    """Collect non-null evaluation_id from this turn's ToolResult.data trees."""
    found: list[str] = []
    seen: set[str] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            eid = obj.get("evaluation_id")
            if eid is not None and eid != "":
                s = str(eid).strip()
                if s and s not in seen:
                    seen.add(s)
                    found.append(s)
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for x in obj:
                walk(x)

    for tr in tool_results:
        if isinstance(tr.data, dict):
            walk(tr.data)
    return found


def _build_factor_rank_cards(
    task: str, tool_results: list[ToolResult], draft: str
) -> list[dict[str, Any]]:
    rank = next(
        (
            tr
            for tr in tool_results
            if isinstance(tr.data, dict)
            and tr.data.get("factor_id")
            and isinstance(tr.data.get("items"), list)
            and "hit_count" not in tr.data
        ),
        None,
    )
    if rank is None:
        return []
    data = rank.data if isinstance(rank.data, dict) else {}
    fid = str(data.get("factor_id") or "")
    fname = str(data.get("factor_name") or fid)
    items = list(data.get("items") or [])[:10]
    asof = rank.data_asof.isoformat()
    cards: list[dict[str, Any]] = []
    for it in items:
        sym = str(it.get("symbol") or "")
        if not sym:
            continue
        score = it.get("score")
        rnk = it.get("rank")
        evidence_lines = [
            f"[{rank.source}, {asof}] 因子 {fname}({fid}) 排名第 {rnk}，得分 {score}",
            f"[{rank.source}, {asof}] 选股日期 {data.get('date')}，公式 {data.get('formula')}",
        ]
        cards.append(
            {
                "id": uuid4().hex,
                "symbol": sym,
                "title": f"{sym} 因子排名 #{rnk}",
                "view": "关注",
                "evidence": evidence_lines,
                "confidence": 0.7,
                "created_by": "strategy_manager",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "excerpt": f"{sym} 由有效因子 {fname} 打分排名第 {rnk}（score={score}）。",
                "matched_rules": [f"rank_stocks_by_factor:{fid}"],
                "factor_ids": [fid] if fid else [],
            }
        )
    return cards


def _build_screen_cards(
    task: str, tool_results: list[ToolResult], draft: str
) -> list[dict[str, Any]]:
    screen = next(
        (tr for tr in tool_results if isinstance(tr.data, dict) and "hit_count" in (tr.data or {})),
        None,
    )
    if screen is None:
        return []
    data = screen.data if isinstance(screen.data, dict) else {}
    items = list(data.get("items") or [])[:8]
    rules = list(data.get("matched_rules") or [])
    asof = screen.data_asof.isoformat()
    cards: list[dict[str, Any]] = []
    for it in items:
        sym = str(it.get("symbol") or "")
        if not sym:
            continue
        evidence_lines = [
            f"[{screen.source}, {asof}] 命中条件：{'；'.join(rules)}",
            (
                f"[{screen.source}, {asof}] {sym} {it.get('name') or ''} "
                f"最新价 {it.get('latest')} 涨跌幅 {it.get('change_pct')}% "
                f"换手率 {it.get('turnover_rate')}% 量比 {it.get('volume_ratio')} "
                f"总市值 {it.get('total_market_cap_yi')}亿 PE {it.get('pe')} PB {it.get('pb')}"
            ),
        ]
        for rule in rules:
            evidence_lines.append(f"[{screen.source}, {asof}] 条件满足：{rule}")
        cards.append(
            {
                "id": uuid4().hex,
                "symbol": sym,
                "title": f"{sym} 筛选命中",
                "view": "关注",
                "evidence": evidence_lines,
                "confidence": 0.65,
                "created_by": "strategy_manager",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "excerpt": (
                    f"{sym} 命中筛选（{'; '.join(rules)}）；"
                    f"涨跌幅 {it.get('change_pct')}%，市值 {it.get('total_market_cap_yi')}亿。"
                ),
                "matched_rules": rules,
            }
        )
    return cards


def _build_card(task: str, tool_results: list[ToolResult], draft: str) -> dict[str, Any]:
    symbol = _guess_symbol_or_none(task) or ""
    evidence = [
        {
            "source": tr.source,
            "data_asof": tr.data_asof.isoformat(),
            "summary": tr.summary,
            "text": tr.summary,
        }
        for tr in tool_results[:5]
    ]
    # Also keep string form with mandatory [source, asof] for UI badges
    evidence_lines = [
        f"[{tr.source}, {tr.data_asof.isoformat()}] {tr.summary}" for tr in tool_results[:5]
    ]
    return {
        "id": uuid4().hex,
        "symbol": symbol,
        "title": f"{symbol} 研究卡片",
        "view": "关注",
        "evidence": evidence_lines or evidence,
        "confidence": 0.6,
        "created_by": "strategy_manager",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "excerpt": draft[:200],
    }


async def _abort(sid: str, role: str) -> AsyncIterator[StreamEvent]:
    yield se.stage_conclusion(
        sid,
        reason="aborted",
        iterations=0,
        partial_summary="用户中断生成。",
        tool_trace=[],
    )
    yield se.role_end(sid, role)
    yield se.done_event(sid, status="aborted")
