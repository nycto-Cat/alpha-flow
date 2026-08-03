"""Daily stock commentary pipeline orchestrator."""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from server.config import get_settings
from server.publish.settings import resolve_auto_publish
from server.core.model_provider import ModelProvider, ModelProviderError
from server.core.roles import get_role
from server.publish import charts, gzh_style, publish_router, store, validate, wechat_mp
from server.publish.stages import step_to_stage
from server.publish.validate import AI_LABEL, DISCLAIMER
from server.research.agent_predictions import list_daily_predictions
from server.storage.db import get_session_factory
from server.storage.models import AgentPrediction, CapitalFlow, StockDaily

logger = logging.getLogger(__name__)

AUTHOR = "AlphaFlow"
MAX_STOCKS = 6


async def _prev_trading_day(d: date) -> date | None:
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(
                select(StockDaily.trade_date)
                .where(StockDaily.trade_date < d)
                .distinct()
                .order_by(StockDaily.trade_date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    return row


async def _csi300_chg(trade_date: date) -> float | None:
    factory = get_session_factory()
    for sym in ("000300", "SH000300"):
        async with factory() as db:
            row = (
                await db.execute(
                    select(StockDaily).where(
                        StockDaily.symbol == sym,
                        StockDaily.trade_date == trade_date,
                    )
                )
            ).scalar_one_or_none()
        if row and row.change_pct is not None:
            return float(row.change_pct)
    return None


async def _stock_daily_row(symbol: str, trade_date: date) -> StockDaily | None:
    factory = get_session_factory()
    async with factory() as db:
        return (
            await db.execute(
                select(StockDaily).where(
                    StockDaily.symbol == symbol,
                    StockDaily.trade_date == trade_date,
                )
            )
        ).scalar_one_or_none()


async def _capital_flow_main_pct(symbol: str, trade_date: date) -> float | None:
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(
                select(CapitalFlow).where(
                    CapitalFlow.scope == "stock",
                    CapitalFlow.scope_key == symbol,
                    CapitalFlow.trade_date == trade_date,
                )
            )
        ).scalar_one_or_none()
    if not row or row.main_net_inflow is None:
        return None
    amt = float(row.amount or 0)
    if amt <= 0:
        return None
    return round(float(row.main_net_inflow) / amt * 100, 2)


async def _t1_hit_rate_20d(symbol: str, before: date) -> float | None:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(AgentPrediction.hit_t1)
                .where(
                    AgentPrediction.symbol == symbol,
                    AgentPrediction.predict_date <= before,
                    AgentPrediction.hit_t1.is_not(None),
                )
                .order_by(AgentPrediction.predict_date.desc())
                .limit(20)
            )
        ).all()
    if not rows:
        return None
    hits = sum(1 for r in rows if r[0] is True)
    return round(hits / len(rows), 4)


async def _yesterday_hit_stats(prev_day: date) -> tuple[int | None, int | None, float | None]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(AgentPrediction.hit_t1).where(AgentPrediction.predict_date == prev_day)
            )
        ).all()
    judged = [r[0] for r in rows if r[0] is not None]
    if not judged:
        return None, None, None
    hits = sum(1 for h in judged if h is True)
    rate = round(hits / len(judged), 4)
    return len(judged), hits, rate


async def collect_facts(pred_date: date) -> dict[str, Any]:
    board = await list_daily_predictions(day=pred_date, side="long")
    items = list(board.get("items") or [])[:MAX_STOCKS]
    stocks: list[dict[str, Any]] = []
    for it in items:
        sym = str(it.get("symbol") or "")
        daily = await _stock_daily_row(sym, pred_date) if sym else None
        close = float(daily.close) if daily and daily.close is not None else None
        chg = float(daily.change_pct) if daily and daily.change_pct is not None else None
        industry = (daily.industry if daily else "") or ""
        cf_pct = await _capital_flow_main_pct(sym, pred_date) if sym else None
        hit20 = await _t1_hit_rate_20d(sym, pred_date) if sym else None
        score = it.get("score")
        stocks.append(
            {
                "symbol": sym,
                "name": it.get("name") or (daily.name if daily else sym),
                "industry": industry,
                "close": close,
                "chg_pct": chg,
                "score": round(float(score), 4) if score is not None else None,
                "capital_flow_main_pct": cf_pct,
                "t1_hit_rate_20d": hit20,
                "pred_date": pred_date.isoformat(),
            }
        )

    prev = await _prev_trading_day(pred_date)
    judged_n, hits, hit_rate = (None, None, None)
    if prev:
        judged_n, hits, hit_rate = await _yesterday_hit_stats(prev)

    csi = await _csi300_chg(pred_date)
    hit_rate_pct = f"{hit_rate * 100:.1f}%" if hit_rate is not None else None

    return {
        "pub_date": pred_date.isoformat(),
        "pub_date_display": pred_date.isoformat(),
        "n_bullish": len(items),
        "yesterday_reviewed": judged_n,
        "yesterday_hits": hits,
        "yesterday_hit_rate": hit_rate,
        "yesterday_hit_rate_pct": hit_rate_pct,
        "csi300_chg_pct": csi,
        "stocks": stocks,
    }


async def write_commentary(facts: dict[str, Any]) -> str:
    try:
        role = get_role("stock_commentator")
    except KeyError as exc:
        raise RuntimeError("未找到 stock_commentator 角色，请检查 agents/stock_commentator.yaml") from exc

    facts_json = json.dumps(facts, ensure_ascii=False, indent=2)
    user_msg = (
        "请根据以下事实块 JSON 撰写今日量化实验记录 Markdown。\n"
        "硬性要求：\n"
        "1. 任何数字必须逐字来自事实块；未提供的指标（换手率、北向、消息面等）禁止提及\n"
        "2. 卷首必须包含：「本文由 AI 生成，内容为量化系统信号实验记录」\n"
        f"3. 卷尾必须包含固定免责声明：「{DISCLAIMER}」\n"
        "4. 第三人称客观记录，禁止第一人称抒情与操作建议\n"
        "5. 正文 600~1500 字\n\n"
        f"事实块：\n```json\n{facts_json}\n```"
    )
    messages = [
        {"role": "system", "content": role.system_prompt or ""},
        {"role": "user", "content": user_msg},
    ]
    provider = ModelProvider()
    model = role.model or provider.model
    try:
        text = await provider.complete_text(messages, temperature=0.3, max_tokens=4096)
    except ModelProviderError as exc:
        raise RuntimeError(str(exc)) from exc
    if AI_LABEL not in text:
        text = f"{AI_LABEL}\n\n{text}"
    if DISCLAIMER not in text:
        text = f"{text}\n\n{DISCLAIMER}"
    return text.strip()


async def revise_commentary(facts: dict[str, Any], md: str, errors: list[str]) -> str:
    """One-shot LLM revision after validation failure."""
    try:
        role = get_role("stock_commentator")
    except KeyError as exc:
        raise RuntimeError("未找到 stock_commentator 角色，请检查 agents/stock_commentator.yaml") from exc

    facts_json = json.dumps(facts, ensure_ascii=False, indent=2)
    err_block = "\n".join(f"- {e}" for e in errors)
    user_msg = (
        "请根据以下事实块 JSON 修订已有 Markdown 股评。\n"
        "以下为校验错误清单，请仅修改违规之处（删除或改用事实块中的数值），"
        "保持其余内容与结构不变：\n"
        f"{err_block}\n\n"
        f"原稿：\n```markdown\n{md}\n```\n\n"
        f"事实块：\n```json\n{facts_json}\n```"
    )
    messages = [
        {"role": "system", "content": role.system_prompt or ""},
        {"role": "user", "content": user_msg},
    ]
    provider = ModelProvider()
    try:
        text = await provider.complete_text(messages, temperature=0.2, max_tokens=4096)
    except ModelProviderError as exc:
        raise RuntimeError(str(exc)) from exc
    if AI_LABEL not in text:
        text = f"{AI_LABEL}\n\n{text}"
    if DISCLAIMER not in text:
        text = f"{text}\n\n{DISCLAIMER}"
    return text.strip()


async def _validate_with_revision(
    run_id: str,
    md: str,
    facts: dict[str, Any],
    *,
    title: str,
) -> tuple[str, bool, str]:
    """Validate commentary; on failure attempt one LLM revision."""
    v = validate.validate_commentary(md, facts)
    if v.ok:
        return md, True, ""

    if not md.strip():
        return md, False, "; ".join(v.errors)

    try:
        md_rev = await revise_commentary(facts, md, v.errors)
    except Exception as exc:  # noqa: BLE001
        logger.warning("commentary revision failed run=%s: %s", run_id, exc)
        return md, False, "; ".join(v.errors)

    await store.update_run(run_id, article_md=md_rev)
    v2 = validate.validate_commentary(md_rev, facts)
    if v2.ok:
        rev_title = title if title.startswith("[已修订] ") else f"[已修订] {title}"
        await store.update_run(run_id, title=rev_title)
        return md_rev, True, ""

    combined = "; ".join(v.errors) + " | 修订后: " + "; ".join(v2.errors)
    return md_rev, False, combined


def _build_title(facts: dict[str, Any]) -> str:
    d = str(facts.get("pub_date") or "")
    n = int(facts.get("n_bullish") or 0)
    return f"AlphaFlow 量化实验日报 {d}（看多 {n} 只）"


def _build_digest(facts: dict[str, Any]) -> str:
    n = int(facts.get("n_bullish") or 0)
    hr = facts.get("yesterday_hit_rate")
    hr_txt = f"{hr * 100:.1f}%" if hr is not None else "—"
    return f"系统今日标记看多 {n} 只；昨日预测命中率 {hr_txt}。AI 生成实验记录。"


async def _upload_images(local_images: dict[str, str]) -> dict[str, str]:
    uploaded: dict[str, str] = {}
    for key, path in local_images.items():
        p = Path(path)
        if not p.exists():
            continue
        url = await wechat_mp.upload_body_image(p)
        uploaded[key] = url
    return uploaded


RETRY_FROM_ERROR = {
    "collect": "pending",
    "validated": "written",
    "illustrated": "validated",
    "styled": "illustrated",
    "drafted": "styled",
    "published": "styled",
    "pipeline": "pending",
}


async def _fail(
    run_id: str,
    step: str,
    message: str,
    *,
    stage: str | None = None,
) -> dict[str, Any]:
    failed_stage = stage or step_to_stage(step)
    logger.error(
        "publish run failed: run_id=%s step=%s error=%s",
        run_id,
        step,
        message[:500],
    )
    await store.set_stage(run_id, failed_stage, "failed", message)
    await store.update_run(run_id, status="failed", error=f"[{step}] {message}")
    return {"ok": False, "run_id": run_id, "step": step, "error": message}


async def run_pipeline(
    pub_date: date,
    *,
    run_id: str | None = None,
    overwrite: bool = False,
    resume_from: str | None = None,
    auto_publish: bool | None = None,
) -> dict[str, Any]:
    """Execute pending → published state machine."""
    if run_id:
        row = await store.get_run(run_id)
        if row is None:
            return {"ok": False, "error": "记录不存在"}
    else:
        row = await store.create_run(pub_date, overwrite=overwrite)
        run_id = row.id

    facts: dict[str, Any] | None = None
    md: str | None = row.article_md
    html: str | None = row.article_html
    local_images: dict[str, str] = {}
    title = row.title or ""
    digest = ""

    start = resume_from or row.status
    if start == "failed" and row.error:
        for step, resume in RETRY_FROM_ERROR.items():
            if row.error.startswith(f"[{step}]"):
                start = resume
                break
        else:
            start = "pending"

    try:
        if start in ("pending", "failed"):
            await store.set_stage(run_id, "generate", "running")

        # Collect facts (always refresh)
        facts = await collect_facts(pub_date)
        if not facts.get("stocks"):
            return await _fail(
                run_id,
                "collect",
                f"{pub_date.isoformat()} 无看多预测（当日预测由 T+1 预测任务 19:00 生成）；"
                f"可 19:00 后重试，或以 run-now?date= 指定已有预测的日期",
                stage="generate",
            )

        if start in ("pending", "failed"):
            md = await write_commentary(facts)
            title = _build_title(facts)
            digest = _build_digest(facts)
            await store.update_run(
                run_id,
                status="written",
                article_md=md,
                title=title,
                error=None,
            )
            start = "written"

        if start == "written":
            assert md is not None
            if not title:
                title = _build_title(facts)
            md, validated, val_err = await _validate_with_revision(
                run_id, md, facts, title=title
            )
            if not validated:
                return await _fail(run_id, "validated", val_err, stage="generate")
            await store.update_run(
                run_id, status="validated", article_md=md, error=None
            )
            start = "validated"

        if start == "validated":
            local_images = await charts.render_charts(facts, run_id=run_id)
            await store.update_run(run_id, status="illustrated", error=None)
            start = "illustrated"

        if start == "illustrated":
            assert md is not None
            html = gzh_style.render_gzh_html(md, local_images)
            hv = gzh_style.validate_gzh_html(html, allow_pending=True)
            if not hv.ok:
                return await _fail(
                    run_id,
                    "styled",
                    "; ".join(i.message for i in hv.issues if i.level == "ERROR"),
                    stage="generate",
                )
            await store.update_run(run_id, status="styled", article_html=html, error=None)
            start = "styled"

        if start == "styled":
            assert html is not None
            await store.set_stage(run_id, "generate", "success")

            settings = get_settings()
            mode = publish_router.resolve_publish_mode(settings.wechat_publish_mode)
            appid = (settings.wechat_appid or "").strip()
            secret = (settings.wechat_appsecret or "").strip()

            await store.set_stage(run_id, "connect", "running")
            conn = await publish_router.check_connect(
                mode=settings.wechat_publish_mode,
                appid=appid,
                secret=secret,
            )
            if not conn.get("ok"):
                err = str(conn.get("error") or "连接公众号失败")
                return await _fail(run_id, "connect", err, stage="connect")
            effective_mode = str(conn.get("publish_mode") or mode)
            await store.set_stage(run_id, "connect", "success")

            publish_html = html
            cover_path = Path(local_images.get("cover", ""))
            if not cover_path.exists() and facts:
                local_images = await charts.render_charts(facts, run_id=run_id)
                cover_path = Path(local_images.get("cover", ""))

            # Upload body images for API path
            if effective_mode == "api" and appid and secret:
                try:
                    uploaded = await _upload_images(
                        {k: v for k, v in local_images.items() if k != "cover"}
                    )
                    publish_html = gzh_style.replace_pending_images(html, uploaded)
                    hv2 = gzh_style.validate_gzh_html(publish_html, allow_pending=False)
                    if not hv2.ok:
                        return await _fail(
                            run_id,
                            "drafted",
                            "; ".join(i.message for i in hv2.issues if i.level == "ERROR"),
                            stage="draft",
                        )
                except wechat_mp.WeChatMpError as exc:
                    return await _fail(run_id, "drafted", str(exc), stage="draft")

            if not title:
                title = _build_title(facts)
            if not digest:
                digest = _build_digest(facts)

            resolved_auto, _auto_src = await resolve_auto_publish(override=auto_publish)
            draft_only = not resolved_auto

            if draft_only:
                await store.set_stage(
                    run_id,
                    "publish",
                    "skipped",
                    "自动发布已关闭，仅存草稿",
                )

            await store.set_stage(run_id, "draft", "running")

            pub = await publish_router.publish_article(
                run_id=run_id,
                title=title,
                author=AUTHOR,
                digest=digest,
                html=publish_html,
                cover_path=cover_path,
                draft_only=draft_only,
            )
            if not pub.get("ok"):
                failed_stage = str(pub.get("failed_stage") or "draft")
                err = str(pub.get("error") or "发布失败")
                step = "drafted" if failed_stage == "draft" else "published"
                return await _fail(run_id, step, err, stage=failed_stage)

            draft_detail = ""
            if pub.get("draft_id"):
                draft_detail = f"draft_id={pub.get('draft_id')}"
            await store.set_stage(run_id, "draft", "success", draft_detail)

            terminal_status = "drafted" if draft_only else "published"
            if not draft_only:
                await store.set_stage(run_id, "publish", "success")

            await store.update_run(
                run_id,
                status=terminal_status,
                publish_mode=str(pub.get("publish_mode") or effective_mode),
                draft_id=pub.get("draft_id"),
                publish_id=pub.get("publish_id"),
                article_html=publish_html,
                error=None,
            )
            return {
                "ok": True,
                "run_id": run_id,
                "status": terminal_status,
                "publish_mode": pub.get("publish_mode"),
                "draft_only": draft_only,
            }

        return {"ok": True, "run_id": run_id, "status": start}
    except Exception as exc:  # noqa: BLE001
        logger.exception("publish pipeline failed run=%s", run_id)
        await store.set_stage(run_id, "generate", "failed", str(exc))
        await store.update_run(run_id, status="failed", error=f"[pipeline] {exc}")
        return {"ok": False, "run_id": run_id, "error": str(exc)}


async def retry_run(run_id: str) -> dict[str, Any]:
    row = await store.get_run(run_id)
    if row is None:
        return {"ok": False, "error": "记录不存在"}
    if row.status == "drafted":
        auto, _ = await resolve_auto_publish()
        if not auto:
            return {
                "ok": False,
                "error": "自动发布已关闭；开启后可从草稿续发",
            }
        logger.info(
            "retry drafted run=%s: re-running publish from styled (will re-save draft)",
            run_id,
        )
        return await run_pipeline(row.pub_date, run_id=run_id, resume_from="styled")
    resume = row.status if row.status != "failed" else "failed"
    return await run_pipeline(row.pub_date, run_id=run_id, resume_from=resume)
