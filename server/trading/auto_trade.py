"""Daily auto-trade orchestration: data → LLM → guard → execute → cards → log."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.market.symbol_sources import normalize_symbol
from server.storage.db import get_session_factory
from server.storage.models import AutoTradeLog, StockDaily, StockSnapshot
from server.trading import auto_config as acfg
from server.trading import engine as te
from server.trading.engine import LOT_SIZE, cn_trade_date
from server.trading.guard import (
    GuardContext,
    ProposedOrder,
    apply_verdict_to_ctx,
    forced_stop_orders,
    guard_order,
)
from server.trading.llm_decision_parse import normalize_action_side

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

DECISION_SCHEMA_HINT = """只输出 JSON（不要 markdown）：
{
  "summary": "一句话策略意图",
  "actions": [
    {"symbol":"600519","side":"buy|sell|hold|reject","quantity_pct":20,"rationale":"必填理由","pool_override":false}
  ]
}
约束：actions 可为空数组，但若当日无交易必须含一条 side=hold 或 reject 且 rationale 非空；
side 仅允许 buy/sell/hold/reject（英文小写，勿用「买入」等中文替代字段值）；
quantity_pct 为相对可用资金(买入)或持仓(卖出)的百分比；
symbol 必须选自下方候选池；池外买入仅当 pool_override=true 且 rationale 超过 200 字。
rationale 要求：
- buy：必须含四要素（用中文连贯表述，非分点也可）——①池内对比（为什么选它而不是池内其他，至少引用得分/行业/估值PE/资金流/技术位置ma5之一）；②买入逻辑（至少2个独立证据维度）；③仓位逻辑（quantity_pct 与目标进度、单票仓位上限、当前持仓结构的关系）；④失效条件（出现什么情况说明判断错误、将触发卖出审查）。
- sell：必须说明止盈/止损/调仓的定性 + 成本与现价对比（用持仓行的 pnl）。
- hold：必须说明为什么现在不动作（不能只是「观望」）。
引用数值必须与候选池/持仓中给出的数字原样一致（含小数点），不得换算或放大。"""


def _cfg_int(cfg: dict[str, Any], key: str, default: int) -> int:
    """Read int config; preserve 0 (do not treat as missing)."""
    if key not in cfg or cfg.get(key) is None or cfg.get(key) == "":
        return int(default)
    return int(cfg[key])


async def _latest_auto_log_created_at() -> datetime | None:
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(select(AutoTradeLog).order_by(AutoTradeLog.created_at.desc()).limit(1))
        ).scalar_one_or_none()
        return row.created_at if row else None


async def _load_last_decision(quotes: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Latest AutoTradeLog snapshot for prompt review; None if no history."""
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(select(AutoTradeLog).order_by(AutoTradeLog.created_at.desc()).limit(1))
        ).scalar_one_or_none()
        if row is None:
            return None
        decision = row.decision if isinstance(row.decision, dict) else {}
        executed_out: list[dict[str, Any]] = []
        for e in row.executed or []:
            if not isinstance(e, dict):
                continue
            code = normalize_symbol(str(e.get("symbol") or ""))
            side = str(e.get("side") or "").lower()
            try:
                px = float(e.get("price")) if e.get("price") is not None else None
            except (TypeError, ValueError):
                px = None
            item: dict[str, Any] = {
                "symbol": code or e.get("symbol"),
                "side": side,
                "quantity": e.get("quantity"),
                "price": px,
            }
            if side == "buy" and code and px and px > 0:
                last = (quotes.get(code) or {}).get("last")
                try:
                    last_f = float(last) if last is not None else None
                except (TypeError, ValueError):
                    last_f = None
                if last_f is not None and last_f > 0:
                    item["pnl_pct"] = round((last_f - px) / px * 100.0, 2)
                    item["last"] = last_f
            executed_out.append(item)
        trade_date = row.trade_date.isoformat() if row.trade_date else None
        return {
            "trade_date": trade_date,
            "summary": decision.get("summary"),
            "executed": executed_out,
        }


def _fmt_pnl_pct(last: Any, cost: Any) -> str:
    try:
        c = float(cost)
        l = float(last)
    except (TypeError, ValueError):
        return "未知"
    if c <= 0:
        return "未知"
    pct = (l - c) / c * 100.0
    sign = "+" if pct >= 0 else ""
    return f"{sign}{pct:.1f}%"


def _fmt_score(score: Any) -> str:
    if score is None:
        return "未知"
    try:
        return f"{float(score):.3f}"
    except (TypeError, ValueError):
        return "未知"


def _format_last_decision_block(last_decision: dict[str, Any] | None) -> str:
    if not last_decision:
        return ""
    td = str(last_decision.get("trade_date") or "")
    # MM-DD for display
    td_short = td[5:10] if len(td) >= 10 else td
    summary = last_decision.get("summary") or "—"
    lines = [f"【上次决策回顾】{td_short or '—'} · {summary}"]
    for e in last_decision.get("executed") or []:
        if not isinstance(e, dict):
            continue
        side = e.get("side") or ""
        sym = e.get("symbol") or ""
        qty = e.get("quantity")
        px = e.get("price")
        base = f"上次({td_short}) {side} {sym} ×{qty} @{px}"
        if side == "buy" and e.get("pnl_pct") is not None and e.get("last") is not None:
            pnl = e["pnl_pct"]
            sign = "+" if float(pnl) >= 0 else ""
            lines.append(f"- {base} → 现价 {e['last']}（{sign}{float(pnl):.1f}%）")
        else:
            lines.append(f"- {base}")
    if len(lines) == 1:
        lines.append("- （上次无成交动作）")
    return "\n".join(lines) + "\n"


def _throttle_skip(
    *,
    min_interval_minutes: int,
    last_at: datetime | None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Return skipped payload when within min interval; else None."""
    if min_interval_minutes <= 0 or last_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    last = last_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    elapsed = (now - last.astimezone(timezone.utc)).total_seconds()
    need = float(min_interval_minutes) * 60.0
    if elapsed >= need:
        return None
    next_after = last.astimezone(timezone.utc) + timedelta(minutes=min_interval_minutes)
    return {
        "ok": True,
        "skipped": "throttled",
        "next_after": next_after.isoformat(),
        "min_interval_minutes": min_interval_minutes,
    }


async def _tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    import asyncio

    from server.core.tools import run_tool

    tr = await asyncio.to_thread(run_tool, name, args)
    data = tr.data if isinstance(tr.data, dict) else {"summary": tr.summary}
    return {"ok": bool(getattr(tr, "ok", True) or data), "data": data, "summary": tr.summary, "source": tr.source}


async def collect_market_bundle() -> dict[str, Any]:
    """Pure tool calls for the decision context."""
    account = await te.account_summary()
    positions = await te.list_positions_paper()
    composite = await _tool("rank_by_composite", {"top_n": 20})
    flow = await _tool("capital_flow_rank", {"scope": "stock", "days": 5, "top_n": 20})
    div = await _tool("query_flow_divergence", {"limit": 20, "top_n": 20})
    return {
        "account": account,
        "positions": positions,
        "rank_by_composite": composite,
        "capital_flow_rank": flow,
        "flow_divergence": div,
    }


async def _load_quotes(symbols: list[str], as_of: date) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    factory = get_session_factory()
    async with factory() as db:
        for sym in symbols:
            code = normalize_symbol(sym)
            snap = await db.get(StockSnapshot, code)
            name = (snap.name if snap else "") or ""
            last = float(snap.latest) if snap and snap.latest is not None else None
            chg = float(snap.change_pct) if snap and snap.change_pct is not None else None
            vol = float(snap.volume) if snap and snap.volume is not None else None
            # prev close from stock_daily
            prev = None
            rows = (
                await db.execute(
                    select(StockDaily)
                    .where(StockDaily.symbol == code, StockDaily.trade_date <= as_of)
                    .order_by(StockDaily.trade_date.desc())
                    .limit(2)
                )
            ).scalars().all()
            close_today = None
            if rows:
                close_today = float(rows[0].close) if rows[0].close is not None else None
                if last is None:
                    last = close_today
                if len(rows) >= 2 and rows[1].close is not None:
                    prev = float(rows[1].close)
                elif rows[0].trade_date < as_of and rows[0].close is not None:
                    prev = float(rows[0].close)
            suspended = bool(vol is not None and vol <= 0 and last is not None)
            # name heuristic
            if "停牌" in name:
                suspended = True
            out[code] = {
                "name": name,
                "last": last,
                "prev_close": prev,
                "change_pct": chg,
                "volume": vol,
                "suspended": suspended,
            }
    return out


def _pct_to_shares(
    *,
    side: str,
    quantity_pct: float,
    price: float,
    cash: float,
    position_qty: float,
    sellable: float,
) -> int:
    pct = max(0.0, min(100.0, float(quantity_pct)))
    if side == "buy":
        budget = cash * (pct / 100.0)
        if price <= 0:
            return 0
        raw = budget / price
        return int(raw // LOT_SIZE) * LOT_SIZE
    # sell
    base = sellable if sellable > 0 else position_qty
    raw = base * (pct / 100.0)
    q = int(raw // LOT_SIZE) * LOT_SIZE
    return min(q, int(base // LOT_SIZE) * LOT_SIZE)


def _clamp_consult_top_n(n: int) -> int:
    return max(3, min(10, int(n)))


def _cfg_bool(cfg: dict[str, Any], key: str, default: bool) -> bool:
    if key not in cfg or cfg.get(key) is None:
        return default
    return bool(cfg[key])


async def llm_decide(
    bundle: dict[str, Any],
    progress: dict[str, Any],
    candidate_pool: dict[str, Any],
    *,
    llm_model: str | None = None,
) -> dict[str, Any]:
    from server.config import get_settings
    from server.core.model_provider import ModelProvider, ModelProviderError
    from server.research.composite import enrich_prediction_market_fields
    from server.trading.auto_consult import format_expert_consult_block

    settings = get_settings()
    if llm_model:
        settings = settings.model_copy(update={"llm_model": llm_model})
    provider = ModelProvider(settings)
    acc = bundle.get("account") or {}

    positions = list(bundle.get("positions") or [])
    pos_syms = [str(p.get("symbol") or "") for p in positions if p.get("symbol")]
    pos_market: dict[str, Any] = {}
    if pos_syms:
        try:
            pos_market = await asyncio.to_thread(enrich_prediction_market_fields, pos_syms)
        except Exception as exc:  # noqa: BLE001
            logger.info("auto_trade position enrich soft-fail: %s", exc)
            pos_market = {}

    def _mcap_yi(v: Any) -> str:
        if v is None:
            return "未知"
        try:
            return f"{float(v) / 1e8:.1f}"
        except (TypeError, ValueError):
            return "未知"

    def _fmt_net(net: Any) -> str:
        if net is None:
            return ""
        try:
            n = float(net)
        except (TypeError, ValueError):
            return ""
        if abs(n) >= 1e8:
            return f"{n / 1e8:.2f}亿"
        if abs(n) >= 1e4:
            return f"{n / 1e4:.1f}万"
        return f"{n:.0f}"

    pos_lines = []
    for p in positions:
        code = str(p.get("symbol") or "")
        m = pos_market.get(code) or {}
        name = m.get("name") if m.get("name") is not None else p.get("name")
        industry = m.get("industry") if m.get("industry") is not None else p.get("industry")
        pnl_s = _fmt_pnl_pct(p.get("last"), p.get("cost"))
        pos_lines.append(
            f"- {code} {name or ''} industry={industry or '未知'} "
            f"qty={p.get('quantity')} sellable={p.get('sellable')} "
            f"cost={p.get('cost')} last={p.get('last')} pnl={pnl_s}"
        )
    pool_lines = []
    for it in candidate_pool.get("items") or []:
        mcap = it.get("market_cap")
        if mcap is None:
            mcap = it.get("total_market_cap")
        flow_dir = it.get("flow_direction") or "无数据"
        net_s = _fmt_net(it.get("net_inflow"))
        flow_s = f"{flow_dir}{net_s}" if net_s else str(flow_dir)
        pe = it.get("pe")
        ma5 = it.get("support_ma5")
        pool_lines.append(
            f"- {it.get('symbol')} {it.get('name') or ''} "
            f"industry={it.get('industry') or '未知'} "
            f"score={_fmt_score(it.get('score'))} rank={it.get('rank')} "
            f"close={it.get('latest_close')} "
            f"mcap亿={_mcap_yi(mcap)} "
            f"pe={pe if pe is not None else '未知'} "
            f"资金={flow_s} "
            f"ma5={ma5 if ma5 is not None else '未知'}"
        )
    last_block = _format_last_decision_block(
        bundle.get("last_decision") if isinstance(bundle.get("last_decision"), dict) else None
    )
    user = (
        f"【目标进度】收益 {progress.get('current_return_pct')}% / 目标 {progress.get('target_return_pct')}%；"
        f"时间进度 {float(progress.get('time_progress') or 0)*100:.0f}%；"
        f"剩余 {progress.get('days_remaining')} 天；"
        f"预计需日均 {progress.get('daily_return_needed_pct')}%。\n"
        f"【账户】现金 {acc.get('cash')} 总资产 {acc.get('total_assets')} "
        f"累计收益 {acc.get('cumulative_pnl')}\n"
        f"【持仓】\n" + ("\n".join(pos_lines) or "（空仓）") + "\n"
        f"【候选池】（代码生成，仅可从此池选股买入；含分数）\n"
        + ("\n".join(pool_lines) or "（空池，请 hold）")
        + "\n"
        + last_block
        + format_expert_consult_block(
            bundle.get("expert_consult") if isinstance(bundle.get("expert_consult"), dict) else None
        )
        + f"{DECISION_SCHEMA_HINT}"
    )
    system = (
        "你是 AlphaFlow 模拟盘策略经理。基于候选池、持仓、目标进度、上次决策结果与专家会诊意见给出交易意图。"
        "输出必须符合 JSON schema。定位研究辅助，禁止收益承诺。"
        "理由（rationale）只能基于候选池与工具给出的字段，禁止凭记忆补充行业、市值、业务等信息；"
        "引用数值必须原样引用（含小数点与单位），不得换算或放大。"
        "池内字段为 null 时不得在理由中断言该字段。"
        "综合专家意见做决策；多角色冲突时须在 rationale 中说明取舍依据。"
    )
    try:
        from server.core.llm_json import llm_json
        from server.core.llm_schemas import StrategyManagerDecision

        parsed = await llm_json(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            StrategyManagerDecision,
            retries=1,
            context="auto_trade.strategy_manager",
            temperature=0.2,
            max_tokens=2048,
            provider=provider,
        )
        if parsed is None:
            return {
                "summary": "模型输出解析失败",
                "actions": [
                    {
                        "symbol": "",
                        "side": "hold",
                        "quantity_pct": 0,
                        "rationale": "决策 JSON 未通过 schema 校验（parse_error），今日观望",
                    }
                ],
                "_parse_failed": True,
            }
        return parsed.model_dump()
    except ModelProviderError as exc:
        logger.warning("auto_trade LLM failed: %s", exc)
        return {
            "summary": "LLM 不可用",
            "actions": [
                {
                    "symbol": "",
                    "side": "hold",
                    "quantity_pct": 0,
                    "rationale": f"模型调用失败，今日观望：{exc}",
                }
            ],
        }


async def _save_decision_card(*, symbol: str, side: str, rationale: str, meta: dict[str, Any]) -> str:
    from server.memory import cards as cards_mem

    view = "看多" if side == "buy" else ("看空" if side == "sell" else "中性")
    card = await cards_mem.save_card(
        {
            "id": uuid4().hex,
            "symbol": symbol or None,
            "title": f"自动交易决策 {side} {symbol or '组合'}",
            "view": view,
            "evidence": [
                f"[alphaflow.auto_trade, {cn_trade_date().isoformat()}] {rationale}",
            ],
            "confidence": 0.55,
            "created_by": "strategy_manager",
            "meta": {"kind": "auto_trade", **meta},
        }
    )
    return str(card.get("id") or "")


async def run_auto_trade(*, as_of: date | None = None, force: bool = False) -> dict[str, Any]:
    """Main entry for builtin_auto_trade job (session + interval gated unless force)."""
    from server.plugins.akshare_bridge import is_cn_a_session
    from server.trading.auto_consult import (
        apply_risk_gate,
        consult_meta_light,
        review_decision,
        run_expert_consult,
        risk_review_label,
    )
    from server.trading.candidate_pool import build_candidate_pool, clamp_quantity_pct
    from server.trading import mechanical as mech

    cfg = await acfg.get_auto_config()
    if not cfg.get("enabled") and not force:
        return {"ok": True, "skipped": True, "reason": "auto_trade disabled"}

    if not force and not is_cn_a_session():
        return {"ok": True, "skipped": "off_hours"}

    min_interval = _cfg_int(cfg, "min_interval_minutes", 30)
    if not force and min_interval > 0:
        last_at = await _latest_auto_log_created_at()
        throttled = _throttle_skip(min_interval_minutes=min_interval, last_at=last_at)
        if throttled:
            return throttled

    day = as_of or cn_trade_date()
    await te.ensure_mechanical_account()
    bundle = await collect_market_bundle()
    candidate_pool = build_candidate_pool(bundle)
    account = bundle["account"]
    equity = float(account.get("total_assets") or 0)
    cfg = await acfg.maybe_close_round_on_progress(cfg, equity=equity)
    progress = acfg.progress_snapshot(cfg, equity=equity, as_of=day)

    # Quotes for positions + candidate + holdings
    symbols: set[str] = {normalize_symbol(p["symbol"]) for p in bundle.get("positions") or []}
    symbols.update(candidate_pool.get("symbols") or [])
    for block_key in ("rank_by_composite", "capital_flow_rank"):
        data = ((bundle.get(block_key) or {}).get("data") or {})
        for item in data.get("long") or data.get("top") or data.get("items") or []:
            if isinstance(item, dict):
                s = item.get("symbol") or item.get("code") or item.get("key") or item.get("scope_key")
                if s:
                    symbols.add(normalize_symbol(str(s)))
    quotes = await _load_quotes(sorted(symbols), day)

    # Mechanical baseline (no LLM) — same candidate universe / Top-K
    mechanical_result = await mech.run_mechanical_rebalance(
        candidate_pool=candidate_pool,
        top_k=int(cfg.get("mechanical_top_k") or cfg.get("max_positions") or 4),
        max_position_pct=float(cfg.get("max_position_pct") or 40),
        quotes=quotes,
        as_of=day,
    )

    positions_map: dict[str, dict[str, Any]] = {}
    for p in bundle.get("positions") or []:
        code = normalize_symbol(p["symbol"])
        positions_map[code] = {
            **p,
            "last": (quotes.get(code) or {}).get("last") or p.get("last"),
        }
    # Sync last into bundle positions for prompt pnl
    for p in bundle.get("positions") or []:
        code = normalize_symbol(str(p.get("symbol") or ""))
        if code and code in positions_map:
            p["last"] = positions_map[code].get("last")

    # Also load quotes for symbols in last AutoTradeLog buys (for review pnl)
    last_decision = await _load_last_decision(quotes)
    if last_decision:
        need: list[str] = []
        for e in last_decision.get("executed") or []:
            if not isinstance(e, dict):
                continue
            if str(e.get("side") or "").lower() != "buy":
                continue
            code = normalize_symbol(str(e.get("symbol") or ""))
            if code and code not in quotes:
                need.append(code)
        if need:
            extra = await _load_quotes(need, day)
            quotes.update(extra)
            last_decision = await _load_last_decision(quotes)
    bundle["last_decision"] = last_decision

    consult_enabled = _cfg_bool(cfg, "consult_enabled", True)
    consult_top_n = _clamp_consult_top_n(_cfg_int(cfg, "consult_top_n", 5))
    if consult_enabled:
        expert_consult = await run_expert_consult(
            candidate_pool, bundle, quotes=quotes, top_n=consult_top_n
        )
    else:
        expert_consult = {
            "disabled": True,
            "experts": [],
            "by_symbol": {},
            "summaries": {},
        }
    bundle["expert_consult"] = expert_consult

    today_orders = await te.list_orders(days=1)
    today_count = sum(1 for o in today_orders if o.get("trade_date") == day.isoformat())

    pool_set = set(candidate_pool.get("symbols") or [])
    max_pos_pct = float(cfg.get("max_position_pct") or 40)
    qty_min = float(cfg.get("qty_pct_min") or 5.0)

    ctx = GuardContext(
        cash=float(account.get("cash") or 0),
        total_assets=max(equity, 1.0),
        max_positions=int(cfg.get("max_positions") or 4),
        max_position_pct=max_pos_pct,
        max_daily_orders=_cfg_int(cfg, "max_daily_orders", 0),
        today_order_count=today_count,
        positions=positions_map,
        quotes=quotes,
        candidate_pool=pool_set,
    )

    forced = forced_stop_orders(
        ctx,
        stop_loss_pct=float(cfg.get("stop_loss_pct") or -8),
        take_profit_pct=float(cfg.get("take_profit_pct") or 15),
    )

    decision = await llm_decide(bundle, progress, candidate_pool)
    risk_review = await review_decision(
        decision,
        expert_consult,
        bundle=bundle,
        progress=progress,
        candidate_pool=candidate_pool,
    )
    decision = apply_risk_gate(decision, risk_review)
    if "risk_review" not in decision:
        decision["risk_review"] = risk_review
    logger.info("auto_trade risk_review status=%s", risk_review_label(risk_review))

    actions_raw = list(decision.get("actions") or [])
    if not actions_raw:
        actions_raw = [
            {"symbol": "", "side": "hold", "quantity_pct": 0, "rationale": "模型未给出动作，今日观望"}
        ]

    clamps: list[dict[str, Any]] = []
    proposed: list[ProposedOrder] = list(forced)
    for a in actions_raw:
        if not isinstance(a, dict):
            continue
        side_raw = a.get("side")
        side, recognized = normalize_action_side(side_raw)
        if not recognized or side is None:
            logger.warning("auto_trade unparseable side=%r", side_raw)
            continue
        if side == "reject":
            side = "hold"
        code = normalize_symbol(str(a.get("symbol") or ""))
        rationale = str(a.get("rationale") or "").strip()
        pool_override = bool(a.get("pool_override"))
        raw_pct = float(a.get("quantity_pct") or 0)
        if side == "hold":
            proposed.append(ProposedOrder(symbol=code or "", side="hold", rationale=rationale or "观望"))
            continue
        pct, was_clamped, original = clamp_quantity_pct(
            raw_pct, min_pct=qty_min, max_pct=max_pos_pct
        )
        if was_clamped:
            clamps.append(
                {
                    "symbol": code,
                    "side": side,
                    "original_quantity_pct": original,
                    "clamped_quantity_pct": pct,
                    "range": [qty_min, max_pos_pct],
                }
            )
        qinfo = quotes.get(code) or {}
        price = float(qinfo.get("last") or 0)
        pos = positions_map.get(code) or {}
        qty = _pct_to_shares(
            side=side,
            quantity_pct=pct,
            price=price,
            cash=ctx.cash,
            position_qty=float(pos.get("quantity") or 0),
            sellable=float(
                pos.get("sellable") if pos.get("sellable") is not None else pos.get("quantity") or 0
            ),
        )
        proposed.append(
            ProposedOrder(
                symbol=code,
                side=side,
                quantity=qty,
                quantity_pct=pct,
                rationale=rationale,
                price=price or None,
                source="llm",
                pool_override=pool_override,
                qty_pct_clamped=was_clamped,
                original_quantity_pct=original if was_clamped else None,
            )
        )

    blocked: list[dict[str, Any]] = []
    accepted: list[ProposedOrder] = []
    holds: list[dict[str, Any]] = []

    for order in proposed:
        verdict = guard_order(order, ctx)
        if not verdict.ok:
            blocked.append(
                {
                    "symbol": order.symbol,
                    "side": order.side,
                    "quantity": order.quantity,
                    "code": verdict.code,
                    "reason": verdict.message,
                    "rationale": order.rationale,
                    "source": order.source,
                    "pool_override": order.pool_override,
                }
            )
            continue
        assert verdict.order is not None
        if verdict.order.side == "hold":
            holds.append({"rationale": verdict.order.rationale, "summary": decision.get("summary")})
            continue
        apply_verdict_to_ctx(verdict, ctx)
        accepted.append(verdict.order)

    executed: list[dict[str, Any]] = []
    for order in accepted:
        price = order.price
        if price is None or price <= 0:
            blocked.append(
                {
                    "symbol": order.symbol,
                    "side": order.side,
                    "quantity": order.quantity,
                    "code": "no_price",
                    "reason": "无收盘价",
                    "source": order.source,
                }
            )
            continue
        if not (order.rationale or "").strip():
            blocked.append(
                {
                    "symbol": order.symbol,
                    "side": order.side,
                    "quantity": order.quantity,
                    "code": "empty_rationale",
                    "reason": "rationale 为空",
                    "source": order.source,
                }
            )
            continue
        try:
            card_id = await _save_decision_card(
                symbol=order.symbol,
                side=order.side,
                rationale=order.rationale,
                meta={
                    "source": order.source,
                    "trade_date": day.isoformat(),
                    "forced": order.forced,
                    "pool_override": order.pool_override,
                    "qty_pct_clamped": order.qty_pct_clamped,
                },
            )
            if not card_id:
                raise RuntimeError("决策卡片未返回 id")
            result = await te.place_order(
                account_id=te.DEFAULT_ACCOUNT_ID,
                symbol=order.symbol,
                side=order.side,
                quantity=order.quantity,
                price=price,
                card_id=card_id,
                note=f"auto_trade:{order.source}",
                require_card=True,
            )
            executed.append(
                {
                    "symbol": order.symbol,
                    "side": order.side,
                    "quantity": order.quantity,
                    "price": price,
                    "card_id": card_id,
                    "order_id": (result.get("order") or {}).get("id"),
                    "rationale": order.rationale,
                    "source": order.source,
                    "pool_override": order.pool_override,
                    "qty_pct_clamped": order.qty_pct_clamped,
                    "quantity_pct": order.quantity_pct,
                    "original_quantity_pct": order.original_quantity_pct,
                }
            )
        except Exception as exc:  # noqa: BLE001
            blocked.append(
                {
                    "symbol": order.symbol,
                    "side": order.side,
                    "quantity": order.quantity,
                    "code": "exec_error",
                    "reason": str(exc),
                    "source": order.source,
                }
            )

    hold_cards: list[str] = []
    if not executed and holds:
        for h in holds[:1]:
            cid = await _save_decision_card(
                symbol="",
                side="hold",
                rationale=str(h.get("rationale") or "观望"),
                meta={"trade_date": day.isoformat(), "kind": "auto_trade_hold"},
            )
            hold_cards.append(cid)

    log_id = await _persist_log(
        day=day,
        decision={
            **decision,
            "candidate_pool": {
                "symbols": candidate_pool.get("symbols"),
                "count": candidate_pool.get("count"),
                "meta": candidate_pool.get("meta"),
            },
            "quantity_pct_clamps": clamps,
        },
        progress=progress,
        executed=executed,
        blocked=blocked,
        holds=holds,
        hold_cards=hold_cards,
        meta_extra={
            "mechanical": mechanical_result,
            "clamps": clamps,
            "expert_consult": consult_meta_light(expert_consult),
            "risk_review": risk_review,
        },
    )

    push_body = _format_push(progress, executed, blocked, holds, decision)
    if clamps:
        push_body += "\n仓位截断：" + "; ".join(
            f"{c['symbol']} {c['original_quantity_pct']}%→{c['clamped_quantity_pct']}%" for c in clamps
        )
    if mechanical_result.get("executed"):
        push_body += f"\n机械基准成交 {len(mechanical_result['executed'])} 笔（Top-{mechanical_result.get('top_k')}）"

    return {
        "ok": True,
        "trade_date": day.isoformat(),
        "log_id": log_id,
        "progress": progress,
        "decision": decision,
        "candidate_pool": candidate_pool,
        "executed": executed,
        "blocked": blocked,
        "holds": holds,
        "clamps": clamps,
        "mechanical": mechanical_result,
        "push_body": push_body,
    }


def _format_push(
    progress: dict[str, Any],
    executed: list[dict[str, Any]],
    blocked: list[dict[str, Any]],
    holds: list[dict[str, Any]],
    decision: dict[str, Any],
) -> str:
    lines = [
        f"【自动交易】收益进度 {progress.get('current_return_pct')}% / 目标 {progress.get('target_return_pct')}%"
        f"（{float(progress.get('return_progress') or 0)*100:.0f}%）· "
        f"时间进度 {float(progress.get('time_progress') or 0)*100:.0f}% · 剩余 {progress.get('days_remaining')} 天",
        f"策略摘要：{decision.get('summary') or '—'}",
    ]
    if executed:
        lines.append("成交：")
        for e in executed:
            lines.append(
                f"- {e['side']} {e['symbol']} ×{e['quantity']} @{e['price']} "
                f"卡片 {str(e.get('card_id') or '')[:8]} · {e.get('rationale')}"
            )
    if holds and not executed:
        lines.append(f"观望：{holds[0].get('rationale')}")
    if blocked:
        lines.append("风控拦截：")
        for b in blocked:
            lines.append(f"- {b.get('side')} {b.get('symbol')}：{b.get('reason')} ({b.get('code')})")
    return "\n".join(lines)


async def _persist_log(
    *,
    day: date,
    decision: dict[str, Any],
    progress: dict[str, Any],
    executed: list[dict[str, Any]],
    blocked: list[dict[str, Any]],
    holds: list[dict[str, Any]],
    hold_cards: list[str],
    meta_extra: dict[str, Any] | None = None,
) -> str:
    lid = uuid4().hex
    factory = get_session_factory()
    meta = {"hold_cards": hold_cards}
    if meta_extra:
        meta.update(meta_extra)
    async with factory() as db:
        row = AutoTradeLog(
            id=lid,
            account_id=te.DEFAULT_ACCOUNT_ID,
            trade_date=day,
            decision=decision,
            executed=executed,
            blocked=blocked,
            holds=holds,
            progress=progress,
            meta=meta,
            created_at=datetime.now(timezone.utc),
        )
        db.add(row)
        await db.commit()
    return lid


async def list_auto_logs(*, days: int = 60, limit: int = 60) -> list[dict[str, Any]]:
    from datetime import timedelta

    start = cn_trade_date() - timedelta(days=max(1, days))
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(AutoTradeLog)
                .where(AutoTradeLog.trade_date >= start)
                .order_by(AutoTradeLog.trade_date.desc(), AutoTradeLog.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        return [
            {
                "id": r.id,
                "trade_date": r.trade_date.isoformat(),
                "decision": r.decision,
                "executed": r.executed,
                "blocked": r.blocked,
                "holds": r.holds,
                "progress": r.progress,
                "meta": r.meta,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]


async def experiment_stats() -> dict[str, Any]:
    """Historical target rounds vs HS300 / rough Top20 composite narrative."""
    cfg = await acfg.get_auto_config()
    rounds = list(cfg.get("history_rounds") or [])
    # include active round snapshot
    try:
        summary = await te.account_summary()
        equity = float(summary.get("total_assets") or 0)
        if cfg.get("enabled") and cfg.get("round_id"):
            start_eq = float(cfg.get("round_start_equity") or equity)
            ret = ((equity - start_eq) / start_eq) if start_eq else 0.0
            rounds = rounds + [
                {
                    "round_id": cfg.get("round_id"),
                    "started_at": cfg.get("round_started_at"),
                    "ended_at": None,
                    "target_return_pct": cfg.get("target_return_pct"),
                    "start_equity": start_eq,
                    "end_equity": equity,
                    "realized_return": round(ret, 6),
                    "hit_target": ret >= float(cfg.get("target_return_pct") or 10) / 100.0,
                    "reason": "active",
                }
            ]
    except Exception:  # noqa: BLE001
        pass

    n = len(rounds)
    hits = sum(1 for r in rounds if r.get("hit_target"))
    rets = [float(r.get("realized_return") or 0) for r in rounds]
    avg_ret = sum(rets) / n if n else 0.0
    # max drawdown proxy: worst round return
    worst = min(rets) if rets else 0.0

    # HS300 over same windows (best-effort)
    hs_comps: list[float] = []
    factory = get_session_factory()
    async with factory() as db:
        for r in rounds:
            try:
                s = datetime.fromisoformat(str(r.get("started_at") or "").replace("Z", "+00:00")).date()
            except ValueError:
                continue
            end_s = r.get("ended_at")
            try:
                e = (
                    datetime.fromisoformat(str(end_s).replace("Z", "+00:00")).date()
                    if end_s
                    else cn_trade_date()
                )
            except ValueError:
                e = cn_trade_date()
            first = (
                await db.execute(
                    select(StockDaily)
                    .where(StockDaily.symbol == te.HS300_SYMBOL, StockDaily.trade_date >= s)
                    .order_by(StockDaily.trade_date.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            last = (
                await db.execute(
                    select(StockDaily)
                    .where(StockDaily.symbol == te.HS300_SYMBOL, StockDaily.trade_date <= e)
                    .order_by(StockDaily.trade_date.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if first and last and first.close and last.close and float(first.close) > 0:
                hs_comps.append(float(last.close) / float(first.close) - 1.0)

    hs_avg = sum(hs_comps) / len(hs_comps) if hs_comps else None
    return {
        "rounds": rounds,
        "count": n,
        "hit_rate": (hits / n) if n else None,
        "avg_return": round(avg_ret, 6),
        "worst_return": round(worst, 6),
        "hs300_avg_return": round(hs_avg, 6) if hs_avg is not None else None,
        "excess_vs_hs300": round(avg_ret - hs_avg, 6) if hs_avg is not None else None,
        "note": "Top20 复合回测对比可在研究页核对同期 rank_by_composite；此处给沪深300同期对照。",
        "pool_override": await pool_override_stats(),
    }


async def pool_override_stats() -> dict[str, Any]:
    """Win-rate of pool_override buys (MTM vs cost for open; realized if fully sold)."""
    logs = await list_auto_logs(days=365, limit=200)
    overrides: list[dict[str, Any]] = []
    for log in logs:
        for e in log.get("executed") or []:
            if not e.get("pool_override"):
                continue
            if str(e.get("side") or "").lower() != "buy":
                continue
            overrides.append(
                {
                    "trade_date": log.get("trade_date"),
                    "symbol": e.get("symbol"),
                    "price": e.get("price"),
                    "quantity": e.get("quantity"),
                    "card_id": e.get("card_id"),
                    "rationale": e.get("rationale"),
                }
            )

    positions = {p["symbol"]: p for p in await te.list_positions_paper(te.DEFAULT_ACCOUNT_ID)}
    wins = 0
    settled = 0
    details: list[dict[str, Any]] = []
    for o in overrides:
        sym = normalize_symbol(str(o.get("symbol") or ""))
        entry = float(o.get("price") or 0)
        pos = positions.get(sym)
        last = float((pos or {}).get("last") or entry)
        # Open mark: win if last > entry
        pnl_pct = ((last - entry) / entry) if entry > 0 else 0.0
        win = pnl_pct > 0
        settled += 1
        if win:
            wins += 1
        details.append(
            {
                **o,
                "mark_price": last,
                "pnl_pct": round(pnl_pct, 6),
                "win": win,
                "open": bool(pos and float(pos.get("quantity") or 0) > 0),
            }
        )
    return {
        "count": len(overrides),
        "evaluated": settled,
        "wins": wins,
        "win_rate": (wins / settled) if settled else None,
        "items": details[:50],
    }
