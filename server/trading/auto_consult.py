"""Parallel expert consult + risk officer review for paper auto-trade."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select

from server.core.llm_json import REASON_LLM_UNAVAILABLE, REASON_PARSE_ERROR, llm_json
from server.core.llm_schemas import ExpertConsultOutput, RiskOfficerOutput, StrategyManagerDecision
from server.core.roles import get_role, load_roles
from server.market.symbol_sources import normalize_symbol
from server.storage.db import get_session_factory
from server.storage.models import KnowledgeItem

logger = logging.getLogger(__name__)

EXPERT_ROLE_IDS = (
    "technical_analyst",
    "fundamental_researcher",
    "data_analyst",
    "sentiment_monitor",
)

EXPERT_OUTPUT_HINT = """只输出 JSON（不要 markdown）：
{
  "role_id": "<本角色 id>",
  "opinions": [
    {
      "symbol": "600519",
      "rating": "bullish|neutral|bearish",
      "score": 0,
      "rationale": "简短依据，引用给定字段",
      "confidence": 0.8,
      "cites": ["ma5=10.5"]
    }
  ],
  "summary": "一句话整池观点"
}
约束：opinions 须覆盖消息中每一只股票；无数据时 rating=neutral 并说明缺失；数值原样引用；禁止凭记忆补充。"""

RISK_REVIEW_HINT = """只输出 JSON（不要 markdown）：
{
  "verdict": "approve|veto",
  "reason": "审核结论",
  "flags": ["可选问题标签"]
}
verdict=approve 表示可执行；verdict=veto 表示一票否决。
veto 条件示例：策略与专家意见严重冲突且无说明；买卖理由引用池外字段；明显量纲错误；收益承诺。"""

_FIELD_DISCIPLINE = (
    "仅基于本消息给出的字段与摘要作答；"
    "引用数值必须原样引用（含小数点与单位），不得换算或放大；"
    "禁止凭记忆补充行业、市值、业务等信息。"
)

RISK_STATUS_PASS = "risk_officer_pass"
RISK_STATUS_VETO = "risk_officer_veto"
RISK_STATUS_UNAVAILABLE = "risk_officer_unavailable"


async def _load_symbol_news(symbols: list[str], *, per_symbol: int = 3) -> dict[str, list[dict[str, str]]]:
    """Local knowledge_items tagged by symbol; empty list if none."""
    codes = [normalize_symbol(s) for s in symbols if s]
    if not codes:
        return {}
    out: dict[str, list[dict[str, str]]] = {c: [] for c in codes}
    factory = get_session_factory()
    async with factory() as db:
        for code in codes:
            rows = (
                await db.execute(
                    select(KnowledgeItem)
                    .where(
                        KnowledgeItem.status == "active",
                        KnowledgeItem.symbols.contains([code]),
                    )
                    .order_by(KnowledgeItem.data_asof.desc())
                    .limit(per_symbol)
                )
            ).scalars().all()
            for r in rows:
                body = (r.body or "")[:200].replace("\n", " ")
                out[code].append(
                    {
                        "title": (r.title or "")[:120],
                        "snippet": body,
                        "source": (r.source or "")[:80],
                    }
                )
    return out


def _pool_items(candidate_pool: dict[str, Any]) -> list[dict[str, Any]]:
    return [x for x in (candidate_pool.get("items") or []) if isinstance(x, dict)]


def _divergence_by_symbol(bundle: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    block = bundle.get("flow_divergence") or {}
    data = block.get("data") if isinstance(block.get("data"), dict) else block
    for item in (data or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        sym = normalize_symbol(str(item.get("symbol") or item.get("code") or ""))
        if not sym:
            continue
        direction = item.get("direction") or item.get("label") or item.get("type")
        if direction:
            out[sym] = str(direction)
    return out


def _fmt_score(score: Any) -> str:
    if score is None:
        return "未知"
    try:
        return f"{float(score):.3f}"
    except (TypeError, ValueError):
        return "未知"


def _build_technical_user(items: list[dict[str, Any]]) -> str:
    lines = ["【候选池·技术面字段】对每票独立评级。"]
    for it in items:
        sym = it.get("symbol") or ""
        lines.append(
            f"- {sym} score={_fmt_score(it.get('score'))} rank={it.get('rank')} "
            f"close={it.get('latest_close')} ma5={it.get('support_ma5') if it.get('support_ma5') is not None else '未知'}"
        )
    return "\n".join(lines) + "\n" + EXPERT_OUTPUT_HINT


def _build_fundamental_user(
    items: list[dict[str, Any]],
    segment_summaries: dict[str, str] | None = None,
) -> str:
    lines = ["【候选池·基本面字段】对每票独立评级。"]
    seg_map = segment_summaries or {}
    for it in items:
        mcap = it.get("market_cap")
        if mcap is None:
            mcap = it.get("total_market_cap")
        sym = str(it.get("symbol") or "")
        code = normalize_symbol(sym)
        seg_line = seg_map.get(code)
        lines.append(
            f"- {it.get('symbol')} {it.get('name') or ''} industry={it.get('industry') or '未知'} "
            f"pe={it.get('pe') if it.get('pe') is not None else '未知'} "
            f"pb={it.get('pb') if it.get('pb') is not None else '未知'} "
            f"market_cap={mcap if mcap is not None else '未知'}"
        )
        if seg_line:
            lines.append(f"  {seg_line}")
    return "\n".join(lines) + "\n" + EXPERT_OUTPUT_HINT


def _build_data_user(items: list[dict[str, Any]], divergence: dict[str, str]) -> str:
    lines = ["【候选池·资金面字段】对每票独立评级。"]
    for it in items:
        sym = str(it.get("symbol") or "")
        code = normalize_symbol(sym)
        div = divergence.get(code)
        div_s = div if div else "无背离记录"
        net = it.get("net_inflow")
        lines.append(
            f"- {sym} flow_direction={it.get('flow_direction') or '无数据'} "
            f"net_inflow={net if net is not None else '未知'} divergence={div_s}"
        )
    return "\n".join(lines) + "\n" + EXPERT_OUTPUT_HINT


def _build_sentiment_user(items: list[dict[str, Any]], news: dict[str, list[dict[str, str]]]) -> str:
    lines = ["【候选池·本地舆情（knowledge_items）】对每票独立评级；无新闻写「无本地新闻」。"]
    for it in items:
        sym = str(it.get("symbol") or "")
        code = normalize_symbol(sym)
        hits = news.get(code) or []
        if not hits:
            lines.append(f"- {sym} 无本地新闻")
            continue
        for h in hits:
            lines.append(f"- {sym} 「{h.get('title')}」 {h.get('snippet') or ''} [{h.get('source')}]")
    return "\n".join(lines) + "\n" + EXPERT_OUTPUT_HINT


def _user_for_role(
    role_id: str,
    items: list[dict[str, Any]],
    bundle: dict[str, Any],
    news: dict[str, list[dict[str, str]]],
    segment_summaries: dict[str, str] | None = None,
) -> str:
    if role_id == "technical_analyst":
        return _build_technical_user(items)
    if role_id == "fundamental_researcher":
        return _build_fundamental_user(items, segment_summaries)
    if role_id == "data_analyst":
        return _build_data_user(items, _divergence_by_symbol(bundle))
    if role_id == "sentiment_monitor":
        return _build_sentiment_user(items, news)
    return EXPERT_OUTPUT_HINT


def _normalize_expert_result(role_id: str, data: ExpertConsultOutput | None) -> dict[str, Any]:
    if data is None:
        return {
            "role_id": role_id,
            "opinions": [],
            "summary": "",
            "absent": True,
            "error_code": REASON_PARSE_ERROR,
        }
    opinions = data.opinions
    clean: list[dict[str, Any]] = []
    for op in opinions:
        sym = normalize_symbol(str(op.symbol or ""))
        if not sym:
            continue
        clean.append(
            {
                "symbol": sym,
                "rating": op.rating,
                "score": op.score,
                "rationale": op.rationale,
                "confidence": op.confidence,
                "cites": list(op.cites or []),
            }
        )
    return {
        "role_id": role_id,
        "opinions": clean,
        "summary": data.summary,
        "role_id_declared": data.role_id,
    }


async def _call_one_expert(role_id: str, user: str, provider: Any) -> dict[str, Any]:
    load_roles()
    role = get_role(role_id)
    system = (role.system_prompt or "") + "\n" + _FIELD_DISCIPLINE
    parsed = await llm_json(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        ExpertConsultOutput,
        retries=1,
        context=f"auto_consult.expert.{role_id}",
        temperature=0.1,
        max_tokens=2048,
        provider=provider,
    )
    if parsed is None:
        logger.warning("expert %s absent: %s", role_id, REASON_PARSE_ERROR)
        return _normalize_expert_result(role_id, None)
    return _normalize_expert_result(role_id, parsed)


async def run_expert_consult(
    candidate_pool: dict[str, Any],
    bundle: dict[str, Any],
    *,
    quotes: dict[str, dict[str, Any]] | None = None,
    top_n: int = 5,
) -> dict[str, Any]:
    """Four parallel batch consults over the candidate pool."""
    from server.config import get_settings
    from server.core.model_provider import ModelProvider

    _ = quotes  # reserved for future quote enrichment
    items = _pool_items(candidate_pool)[: max(3, min(10, int(top_n)))]
    if not items:
        return {"experts": [], "by_symbol": {}, "summaries": {}, "top_n": top_n, "absent_roles": []}

    symbols = [str(it.get("symbol") or "") for it in items if it.get("symbol")]
    news = await _load_symbol_news(symbols)

    from server.market.business_segments import load_latest_segments, summarize_for_consult

    segment_summaries: dict[str, str] = {}
    for sym in symbols:
        code = normalize_symbol(sym)
        try:
            payload = await load_latest_segments(code)
            segment_summaries[code] = summarize_for_consult(code, payload)
        except Exception as exc:  # noqa: BLE001
            logger.info("consult segment soft-fail %s: %s", code, exc)

    settings = get_settings()
    provider = ModelProvider(settings)

    tasks = [
        _call_one_expert(
            role_id,
            _user_for_role(role_id, items, bundle, news, segment_summaries),
            provider,
        )
        for role_id in EXPERT_ROLE_IDS
    ]
    results = await asyncio.gather(*tasks)

    absent_roles = [str(r.get("role_id") or "") for r in results if r.get("absent")]
    by_symbol: dict[str, dict[str, dict[str, Any]]] = {}
    summaries: dict[str, str] = {}
    for r in results:
        rid = str(r.get("role_id") or "")
        if rid:
            summaries[rid] = str(r.get("summary") or "")
        for op in r.get("opinions") or []:
            sym = str(op.get("symbol") or "")
            if not sym:
                continue
            by_symbol.setdefault(sym, {})[rid] = op

    return {
        "experts": list(results),
        "by_symbol": by_symbol,
        "summaries": summaries,
        "top_n": top_n,
        "absent_roles": absent_roles,
    }


def format_expert_consult_block(consult: dict[str, Any] | None) -> str:
    """Render expert consult for strategy manager user prompt."""
    if not consult:
        return ""
    if consult.get("disabled"):
        return "【专家会诊】会诊已关闭\n"
    summaries = consult.get("summaries") if isinstance(consult.get("summaries"), dict) else {}
    by_sym = consult.get("by_symbol") if isinstance(consult.get("by_symbol"), dict) else {}
    if not summaries and not by_sym:
        return ""
    lines = ["【专家会诊】"]
    absent = consult.get("absent_roles") or []
    if absent:
        lines.append(f"- 缺席专家（解析失败）: {', '.join(absent)}")
    for rid in EXPERT_ROLE_IDS:
        summary = (consult.get("summaries") or {}).get(rid)
        if summary:
            lines.append(f"- {rid}: {summary}")
    by_sym = consult.get("by_symbol") if isinstance(consult.get("by_symbol"), dict) else {}
    for sym in sorted(by_sym.keys()):
        parts = []
        role_ops = by_sym[sym]
        if not isinstance(role_ops, dict):
            continue
        for rid in EXPERT_ROLE_IDS:
            op = role_ops.get(rid)
            if not isinstance(op, dict):
                continue
            parts.append(f"{rid}={op.get('rating')}")
        if parts:
            lines.append(f"  {sym}: " + " ".join(parts))
    return "\n".join(lines) + "\n"


def consult_meta_light(consult: dict[str, Any] | None) -> dict[str, Any]:
    """Lightweight meta for logs/API."""
    if not consult:
        return {}
    if consult.get("disabled"):
        return {"disabled": True}
    return {
        "summaries": dict(consult.get("summaries") or {}),
        "expert_count": len(consult.get("experts") or []),
        "symbol_count": len(consult.get("by_symbol") or {}),
        "top_n": consult.get("top_n"),
        "absent_roles": list(consult.get("absent_roles") or []),
    }


def _risk_review_from_output(data: RiskOfficerOutput | None) -> dict[str, Any]:
    if data is None:
        return {
            "decision": "unavailable",
            "status": RISK_STATUS_UNAVAILABLE,
            "verdict": None,
            "reason": "风控官输出解析失败",
            "flags": [],
            "error_code": REASON_PARSE_ERROR,
        }
    verdict = data.verdict
    if verdict == "veto":
        return {
            "decision": "veto",
            "status": RISK_STATUS_VETO,
            "verdict": verdict,
            "reason": data.reason,
            "flags": list(data.flags or []),
        }
    return {
        "decision": "pass",
        "status": RISK_STATUS_PASS,
        "verdict": verdict,
        "reason": data.reason,
        "flags": list(data.flags or []),
    }


def _risk_unavailable_review(reason: str, *, error_code: str) -> dict[str, Any]:
    return {
        "decision": "unavailable",
        "status": RISK_STATUS_UNAVAILABLE,
        "verdict": None,
        "reason": reason,
        "flags": [],
        "error_code": error_code,
    }


async def review_decision(
    decision: dict[str, Any],
    consult: dict[str, Any],
    *,
    bundle: dict[str, Any],
    progress: dict[str, Any],
    candidate_pool: dict[str, Any],
    timeout_s: float = 90.0,
) -> dict[str, Any]:
    """Risk officer LLM review — fail-closed on failure/timeout/parse error."""
    from server.config import get_settings
    from server.core.model_provider import ModelProvider, ModelProviderError

    load_roles()
    role = get_role("risk_officer")
    system = (role.system_prompt or "") + "\n" + _FIELD_DISCIPLINE + "\n" + RISK_REVIEW_HINT

    acc = bundle.get("account") or {}
    expert_blob = format_expert_consult_block(consult).strip() or "（无专家会诊）"
    user = (
        f"【目标进度】收益 {progress.get('current_return_pct')}% / 目标 {progress.get('target_return_pct')}%\n"
        f"【账户】现金 {acc.get('cash')} 总资产 {acc.get('total_assets')}\n"
        f"【候选池数量】{candidate_pool.get('count')}\n"
        f"{expert_blob}\n"
        f"【策略经理决策 JSON】\n{decision}\n"
        "请审核上述决策是否可执行；若存在严重问题输出 verdict=veto。"
    )

    settings = get_settings()
    provider = ModelProvider(settings)

    async def _run_review() -> dict[str, Any]:
        parsed = await llm_json(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            RiskOfficerOutput,
            retries=1,
            context="auto_consult.risk_officer",
            temperature=0.0,
            max_tokens=1024,
            provider=provider,
        )
        return _risk_review_from_output(parsed)

    try:
        return await asyncio.wait_for(_run_review(), timeout=timeout_s)
    except asyncio.TimeoutError:
        logger.warning("risk_officer review timeout (fail-closed)")
        return _risk_unavailable_review(
            f"风控官调用超时（>{timeout_s}s）",
            error_code=REASON_LLM_UNAVAILABLE,
        )
    except ModelProviderError as exc:
        logger.warning("risk_officer review failed (fail-closed): %s", exc)
        return _risk_unavailable_review(str(exc), error_code=REASON_LLM_UNAVAILABLE)
    except Exception as exc:  # noqa: BLE001
        logger.warning("risk_officer review error (fail-closed): %s", exc)
        return _risk_unavailable_review(str(exc), error_code=REASON_LLM_UNAVAILABLE)


def apply_risk_veto(decision: dict[str, Any], review: dict[str, Any]) -> dict[str, Any]:
    """Replace actions with single hold when risk officer vetoes."""
    if str(review.get("decision") or "").lower() != "veto":
        return decision
    reason = str(review.get("reason") or "风控官否决").strip()
    hold_rationale = f"风控官一票否决：{reason}。当日不执行买卖，维持观望。"
    out = dict(decision)
    out["actions"] = [
        {
            "symbol": "",
            "side": "hold",
            "quantity_pct": 0,
            "rationale": hold_rationale,
            "pool_override": False,
        }
    ]
    out["summary"] = f"风控否决 — {reason or '见 rationale'}"
    out["risk_review"] = review
    return out


def apply_risk_unavailable(decision: dict[str, Any], review: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed: all hold when risk officer unavailable."""
    reason = str(review.get("reason") or "风控官不可用").strip()
    hold_rationale = f"风控官不可用（fail-closed）：{reason}。当日不执行买卖，维持观望。"
    out = dict(decision)
    out["actions"] = [
        {
            "symbol": "",
            "side": "hold",
            "quantity_pct": 0,
            "rationale": hold_rationale,
            "pool_override": False,
        }
    ]
    out["summary"] = f"风控不可用 — {reason or '见 rationale'}"
    out["risk_review"] = review
    return out


def apply_risk_gate(decision: dict[str, Any], review: dict[str, Any]) -> dict[str, Any]:
    """Apply veto or fail-closed unavailable semantics."""
    status = str(review.get("status") or "")
    decision_s = str(review.get("decision") or "").lower()
    if decision_s == "veto" or status == RISK_STATUS_VETO:
        return apply_risk_veto(decision, review)
    if decision_s == "unavailable" or status == RISK_STATUS_UNAVAILABLE:
        return apply_risk_unavailable(decision, review)
    out = dict(decision)
    out["risk_review"] = review
    return out


def risk_review_label(review: dict[str, Any] | None) -> str:
    """Human-readable risk review status for UI/logs."""
    if not review:
        return "未知"
    status = str(review.get("status") or "")
    if status == RISK_STATUS_VETO:
        return "风控 veto"
    if status == RISK_STATUS_UNAVAILABLE:
        return "风控不可用"
    if status == RISK_STATUS_PASS:
        return "风控通过"
    decision = str(review.get("decision") or "").lower()
    if decision == "veto":
        return "风控 veto"
    if decision == "unavailable":
        return "风控不可用"
    return "风控通过"
