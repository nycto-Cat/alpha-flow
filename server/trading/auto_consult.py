"""Parallel expert consult + risk officer review for paper auto-trade."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select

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
      "cites": ["ma5=10.5"]
    }
  ],
  "summary": "一句话整池观点"
}
约束：opinions 须覆盖消息中每一只股票；无数据时 rating=neutral 并说明缺失；数值原样引用；禁止凭记忆补充。"""

RISK_REVIEW_HINT = """只输出 JSON（不要 markdown）：
{
  "decision": "pass|veto",
  "reason": "审核结论",
  "flags": ["可选问题标签"]
}
veto 条件示例：策略与专家意见严重冲突且无说明；买卖理由引用池外字段；明显量纲错误；收益承诺。"""

_FIELD_DISCIPLINE = (
    "仅基于本消息给出的字段与摘要作答；"
    "引用数值必须原样引用（含小数点与单位），不得换算或放大；"
    "禁止凭记忆补充行业、市值、业务等信息。"
)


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


def _normalize_expert_result(role_id: str, data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {"role_id": role_id, "opinions": [], "summary": "", "error": "invalid_json"}
    opinions = data.get("opinions") if isinstance(data.get("opinions"), list) else []
    clean: list[dict[str, Any]] = []
    for op in opinions:
        if not isinstance(op, dict):
            continue
        sym = normalize_symbol(str(op.get("symbol") or ""))
        if not sym:
            continue
        clean.append(
            {
                "symbol": sym,
                "rating": str(op.get("rating") or "neutral"),
                "score": op.get("score"),
                "rationale": str(op.get("rationale") or ""),
                "cites": list(op.get("cites") or []) if isinstance(op.get("cites"), list) else [],
            }
        )
    return {
        "role_id": role_id,
        "opinions": clean,
        "summary": str(data.get("summary") or ""),
    }


async def _call_one_expert(role_id: str, user: str, provider: Any) -> dict[str, Any]:
    from server.core.model_provider import ModelProviderError

    load_roles()
    role = get_role(role_id)
    system = (role.system_prompt or "") + "\n" + _FIELD_DISCIPLINE
    try:
        data = await provider.complete_json(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.1,
            max_tokens=2048,
        )
        return _normalize_expert_result(role_id, data)
    except ModelProviderError as exc:
        logger.warning("expert %s failed: %s", role_id, exc)
        return {"role_id": role_id, "opinions": [], "summary": "", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.warning("expert %s error: %s", role_id, exc)
        return {"role_id": role_id, "opinions": [], "summary": "", "error": str(exc)}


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
        return {"experts": [], "by_symbol": {}, "summaries": {}, "top_n": top_n}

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
    }


def format_expert_consult_block(consult: dict[str, Any] | None) -> str:
    """Render expert consult for strategy manager user prompt."""
    if not consult:
        return ""
    if consult.get("disabled"):
        reason = consult.get("skipped_reason")
        if consult.get("skipped"):
            return f"【专家会诊】会诊已跳过（{reason or 'disabled'}）\n"
        return "【专家会诊】会诊已关闭\n"
    summaries = consult.get("summaries") if isinstance(consult.get("summaries"), dict) else {}
    by_sym = consult.get("by_symbol") if isinstance(consult.get("by_symbol"), dict) else {}
    if not summaries and not by_sym:
        return ""
    lines = ["【专家会诊】"]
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
        out: dict[str, Any] = {"disabled": True}
        if consult.get("skipped"):
            out["skipped"] = True
            if consult.get("skipped_reason"):
                out["skipped_reason"] = consult["skipped_reason"]
        return out
    return {
        "summaries": dict(consult.get("summaries") or {}),
        "expert_count": len(consult.get("experts") or []),
        "symbol_count": len(consult.get("by_symbol") or {}),
        "top_n": consult.get("top_n"),
    }


async def review_decision(
    decision: dict[str, Any],
    consult: dict[str, Any],
    *,
    bundle: dict[str, Any],
    progress: dict[str, Any],
    candidate_pool: dict[str, Any],
) -> dict[str, Any]:
    """Risk officer LLM review; default pass on failure."""
    from server.config import get_settings
    from server.core.model_provider import ModelProvider, ModelProviderError

    load_roles()
    role = get_role("risk_officer")
    system = (role.system_prompt or "") + "\n" + _FIELD_DISCIPLINE + "\n" + RISK_REVIEW_HINT

    acc = bundle.get("account") or {}
    expert_blob = format_expert_consult_block(consult).strip() or "（无专家会诊）"
    actions = decision.get("actions") or []
    user = (
        f"【目标进度】收益 {progress.get('current_return_pct')}% / 目标 {progress.get('target_return_pct')}%\n"
        f"【账户】现金 {acc.get('cash')} 总资产 {acc.get('total_assets')}\n"
        f"【候选池数量】{candidate_pool.get('count')}\n"
        f"{expert_blob}\n"
        f"【策略经理决策 JSON】\n{decision}\n"
        "请审核上述决策是否可执行；若存在严重问题输出 veto。"
    )

    settings = get_settings()
    provider = ModelProvider(settings)
    try:
        data = await provider.complete_json(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.0,
            max_tokens=1024,
        )
        if not isinstance(data, dict):
            return {"decision": "pass", "reason": "风控返回非对象，默认放行", "flags": [], "risk_review_error": "invalid_json"}
        decision_s = str(data.get("decision") or "pass").lower()
        if decision_s not in {"pass", "veto"}:
            decision_s = "pass"
        return {
            "decision": decision_s,
            "reason": str(data.get("reason") or ""),
            "flags": list(data.get("flags") or []) if isinstance(data.get("flags"), list) else [],
        }
    except ModelProviderError as exc:
        logger.warning("risk_officer review failed: %s", exc)
        return {"decision": "pass", "reason": "", "flags": [], "risk_review_error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.warning("risk_officer review error: %s", exc)
        return {"decision": "pass", "reason": "", "flags": [], "risk_review_error": str(exc)}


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
