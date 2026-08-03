"""Eight builtin job handlers (plan §5.1)."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from server.config import get_settings
from server.core.freshness_policy import format_cn_datetime
from server.core.tools import ToolResult, run_tool
from server.knowledge.connectors import announcement as ann_conn
from server.knowledge.connectors import rss as rss_conn
from server.market.data_reconcile import run_startup_reconcile
from server.memory import cards as cards_mem
from server.memory import working
from server.research.freshness import append_status_history
from server.scheduler.publish import append_run_log, publish_proactive
from server.storage.db import get_session_factory
from server.storage.models import DataSourceStatus, RoleGrowth

logger = logging.getLogger("alphaflow.scheduler")


async def job_premarket_brief(job_id: str, **_kw: Any) -> dict[str, Any]:
    wl = await working.list_watchlist()
    symbols = [w["symbol"] for w in wl] or ["600519"]
    lines = ["【开盘前简报】隔夜要点与自选关注（研究辅助，非投资建议）："]
    tools: list[ToolResult] = []
    for sym in symbols[:8]:
        tr = await asyncio.to_thread(run_tool, "query_quote", {"symbol": sym})
        tools.append(tr)
        lines.append(f"- {tr.summary}")
    body = "\n".join(lines)
    return await publish_proactive(
        job_id=job_id,
        title="开盘前简报",
        body=body,
        role_id="strategy_manager",
        tool_results=tools,
    )


async def job_close_review(job_id: str, **_kw: Any) -> dict[str, Any]:
    wl = await working.list_watchlist()
    symbols = [w["symbol"] for w in wl] or ["600519"]
    tools: list[ToolResult] = []
    parts = ["【收盘复盘】自选标的日终摘要："]
    for sym in symbols[:6]:
        tr = await asyncio.to_thread(run_tool, "query_quote", {"symbol": sym})
        tools.append(tr)
        parts.append(f"- {tr.summary}")
        await cards_mem.save_card(
            {
                "symbol": sym,
                "title": f"{sym} 收盘复盘卡片",
                "view": "关注",
                "evidence": [f"[{tr.source}, {tr.data_asof.isoformat()}] {tr.summary}"],
                "confidence": 0.55,
                "created_by": "strategy_manager",
            }
        )
    return await publish_proactive(
        job_id=job_id,
        title="收盘复盘",
        body="\n".join(parts),
        role_id="strategy_manager",
        tool_results=tools,
    )


async def job_intraday_alert(job_id: str, **_kw: Any) -> dict[str, Any]:
    wl = await working.list_watchlist()
    symbols = [w["symbol"] for w in wl] or ["600519"]
    tools: list[ToolResult] = []
    hits: list[str] = []
    for sym in symbols[:10]:
        tr = await asyncio.to_thread(run_tool, "query_quote", {"symbol": sym})
        tools.append(tr)
        chg = float((tr.data or {}).get("change_pct") or 0)
        if abs(chg) >= 0.5:  # demo threshold on pseudo quotes
            hits.append(f"{sym} 波动 {chg}% — {tr.summary}")
    if not hits:
        await append_run_log(job_id, status="skipped", message="无异动命中")
        return {"ok": True, "skipped": True}
    body = "【盯盘告警】舆情/波动命中：\n" + "\n".join(f"- {h}" for h in hits)
    return await publish_proactive(
        job_id=job_id,
        title="盯盘告警",
        body=body,
        role_id="sentiment_monitor",
        tool_results=tools,
    )


async def job_card_review(job_id: str, **_kw: Any) -> dict[str, Any]:
    from server.research.agent_predictions import settle_predictions

    settle = await settle_predictions()
    review_again = bool(_kw.get("review_again"))
    result = await cards_mem.review_due_cards(review_again=review_again, limit=500)
    body = (
        f"【卡片回检】处理 {result.get('reviewed', 0)} 张；"
        f"预测结算 {settle.get('settled', 0)} 条；"
        f"隔离演示卡 {result.get('skipped_demo', 0)}；"
        f"缺价跳过 {result.get('skipped_price', 0)}；"
        f"未到期 {result.get('skipped_not_due', 0)}。"
        f"命中率已按非污染卡片重算。"
    )
    pub = await publish_proactive(
        job_id=job_id,
        title="卡片回检完成",
        body=body,
        role_id="risk_officer",
    )
    return {**pub, **result}


async def job_settle_predictions(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Settle agent_predictions ret_t1 / ret_t5 from stock_daily."""
    from server.research.agent_predictions import settle_predictions

    result = await settle_predictions()
    return {"job_id": job_id, **result}


async def job_factor_reweight(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Recompute factor weights from eval history + prediction review outcomes."""
    from server.research.factor_weights import run_reweight

    result = await run_reweight(job_id=job_id)
    return {**result, "job_id": job_id}


def _rss_item_ok(row: Any) -> bool:
    return isinstance(row, dict) and row.get("ok") is not False and not row.get("error")


async def job_news_ingest(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Hourly news ingest: hot-read RSS feeds from app_settings + announcements."""
    from server.knowledge import rss_settings as rss_cfg

    cfg = await rss_cfg.get_rss_config()
    feeds = [f for f in (cfg.get("feeds") or []) if isinstance(f, dict) and f.get("enabled", True)]
    per_limit = int(cfg.get("per_feed_limit") or 10)
    feed_lines: list[str] = []

    if not feeds:
        anns = await ann_conn.ingest_announcements(days=1, auto_pdf=False)
        body = (
            "【新闻抓取入库】未配置订阅源，请到 设置 → 新闻订阅 添加。"
            f"公告 {len(anns)} 条已进入自动入库流水线。"
        )
        return await publish_proactive(
            job_id=job_id,
            title="新闻抓取：未配置订阅源",
            body=body,
            role_id="data_analyst",
        )

    for feed in feeds:
        name = str(feed.get("name") or "").strip() or "未命名"
        url = str(feed.get("url") or "").strip()
        if not url:
            feed_lines.append(f"- {name} 成功0/失败1（缺少 url）建议检查")
            await rss_cfg.record_feed_failure(name, url=url or "(empty)", error="缺少 url")
            continue
        try:
            results = await rss_conn.ingest_rss(url, limit=per_limit)
        except Exception as exc:  # noqa: BLE001
            streak = await rss_cfg.record_feed_failure(name, url=url, error=str(exc))
            hint = " 建议检查" if streak >= 3 else ""
            feed_lines.append(f"- {name} 成功0/失败1（{exc}）{hint}".rstrip())
            continue

        ok_n = sum(1 for r in results if _rss_item_ok(r))
        fail_n = sum(1 for r in results if isinstance(r, dict) and not _rss_item_ok(r))
        if ok_n == 0 and (fail_n > 0 or not results):
            err = ""
            for r in results:
                if isinstance(r, dict) and (r.get("error") or r.get("ok") is False):
                    err = str(r.get("error") or "抓取失败")
                    break
            if not err:
                err = "无条目或全部失败"
            streak = await rss_cfg.record_feed_failure(name, url=url, error=err)
            hint = " 建议检查" if streak >= 3 else ""
            feed_lines.append(f"- {name} 成功{ok_n}/失败{max(fail_n, 1)}{hint}".rstrip())
        else:
            await rss_cfg.record_feed_success(name, url=url, ok_count=ok_n)
            feed_lines.append(f"- {name} 成功{ok_n}/失败{fail_n}")

    anns = await ann_conn.ingest_announcements(days=1, auto_pdf=False)
    body = "【新闻抓取入库】\n" + "\n".join(feed_lines) + f"\n公告 {len(anns)} 条已进入自动入库流水线。"
    return await publish_proactive(
        job_id=job_id,
        title="新闻抓取入库",
        body=body,
        role_id="data_analyst",
    )


async def job_freshness_scan(job_id: str, **_kw: Any) -> dict[str, Any]:
    from server.plugins.registry import collect_freshness, get_plugins

    get_plugins()
    settings = get_settings()
    now = datetime.now(timezone.utc)
    reports = await asyncio.to_thread(collect_freshness)
    stale = 0
    down_alerts: list[str] = []
    factory = get_session_factory()
    async with factory() as db:
        for fr in reports:
            # Trading-day datasets (qlib / compute): trust plugin status — do NOT
            # apply minute-age thresholds (asof is a calendar date, age is days).
            trading_day_cat = fr.category in ("compute", "dataset")
            thr = (
                settings.freshness_news_min
                if fr.category in ("news", "announcement")
                else settings.freshness_quote_min
            )
            status = fr.status
            age = fr.age_minutes(now)
            if status == "n/a":
                status = "down"
            elif (
                not trading_day_cat
                and age is not None
                and age > thr
                and status == "fresh"
            ):
                status = "stale"
            if status in ("stale", "down"):
                stale += 1
            if status == "down" and fr.source == "plugin.qlib_bridge":
                down_alerts.append(fr.detail or "qlib_bridge down")
            row = await db.get(DataSourceStatus, fr.source)
            success_at = fr.last_success_at or (row.last_success_at if row else None) or now
            asof_at = fr.last_data_asof or fr.last_success_at or (row.last_data_asof if row else None) or now
            resolved = status if status != "n/a" else "down"
            if row is None:
                row = DataSourceStatus(
                    source=fr.source,
                    category=fr.category,
                    last_success_at=success_at,
                    last_data_asof=asof_at,
                    threshold_min=0 if trading_day_cat else thr,
                    status=resolved,
                    detail=append_status_history(
                        {"note": fr.detail},
                        now=now,
                        status=resolved,
                        last_success_at=success_at,
                        last_data_asof=asof_at,
                        note=fr.detail,
                    ),
                )
                db.add(row)
            else:
                row.category = fr.category
                row.last_success_at = fr.last_success_at or row.last_success_at or now
                row.last_data_asof = fr.last_data_asof or fr.last_success_at or now
                row.threshold_min = 0 if trading_day_cat else thr
                row.status = resolved
                row.detail = append_status_history(
                    row.detail,
                    now=now,
                    status=resolved,
                    last_success_at=row.last_success_at,
                    last_data_asof=row.last_data_asof,
                    note=fr.detail,
                )
                row.updated_at = now
        await db.commit()
    body = (
        f"【数据新鲜度巡检】已采集 {len(reports)} 个插件 freshness()；"
        f"过期/不可用 {stale} 个。"
    )
    pub = await publish_proactive(
        job_id=job_id,
        title="数据新鲜度巡检",
        body=body,
        role_id="data_analyst",
    )
    if down_alerts:
        await publish_proactive(
            job_id=job_id,
            title="告警：Qlib 数据严重滞后",
            body="【Dashboard】研究数据集（qlib）状态=down：\n" + "\n".join(down_alerts[:5]),
            role_id="quant_researcher",
        )
    return pub


async def job_factor_eval(job_id: str, **_kw: Any) -> dict[str, Any]:
    from server.research.factors import run_factor_eval_job
    from server.scheduler.run_context import report_progress

    await report_progress("加载因子", "加载待评估因子", force=True)
    result = await run_factor_eval_job()
    processed = int(result.get("processed") or 0)
    written = int(result.get("evaluations_written") or 0)
    await report_progress(
        "完成",
        f"完成 {written}/{processed} 通过",
        100.0 if processed else None,
        force=True,
    )
    n = int(result.get("evaluations_written") or 0)
    win = result.get("window") or {}
    promote = result.get("promote") or {}
    pending_lines = result.get("pending_data_summary") or []
    pending_txt = ("；".join(pending_lines[:6]) if pending_lines else "无")
    body = (
        f"【因子评估】本批处理 {result.get('processed')} 个因子"
        f"（其中从未评估 {result.get('never_evaluated_selected', 0)}），"
        f"写入 {n} 条 factor_evaluation（按 family 分批，batch={result.get('batch_size')}）。"
        f"待数据转正 {promote.get('promoted', 0)} 个。"
        f"仍待数据：{pending_txt}。"
        f"评估窗口 {result.get('start_date')}→{result.get('end_date')}"
        f"（来源={win.get('source', 'pg_settings')}）。"
        f"链路：qlib 表达式 → 三段 IC/ICIR/分层。"
    )
    pub = await publish_proactive(
        job_id=job_id,
        title="因子评估巡检",
        body=body,
        role_id="quant_researcher",
    )
    return {**pub, **result}


async def job_factor_mining(job_id: str, **_kw: Any) -> dict[str, Any]:
    """22:00 自主因子挖掘闭环：mine → evaluate → 去重入库。"""
    from server.research.factor_mining import run_mining_job
    from server.scheduler.run_context import report_progress

    await report_progress("LLM 生成候选", "LLM 生成候选", force=True)
    result = await run_mining_job(max_candidates=20, family="all")
    accepted = int(result.get("accepted") or 0)
    duplicates = int(result.get("duplicates") or 0)
    await report_progress(
        "入库",
        f"入库 {accepted} 新增/{duplicates} 重复",
        force=True,
    )
    health = result.get("health") or {}
    rejected = int(result.get("rejected") or 0) + int(result.get("invalid") or 0)
    timing = result.get("timing_ms") or {}
    funnel = result.get("funnel") or {}
    degraded = bool(result.get("degraded_data"))
    body = (
        f"【因子挖掘】本轮候选 {result.get('candidates')} 个（来源={result.get('mine_source')}）；"
        f"漏斗 {funnel.get('mined')}→预去重{funnel.get('after_pre_dedup')}→"
        f"达标{funnel.get('passed_gate')}→入库{funnel.get('ingested')}。\n"
        f"新增有效因子 {accepted} 个 / 淘汰（未达标）{rejected} 个 / 重复拒绝 {duplicates} 个。\n"
        f"耗时(ms)：挖掘 {timing.get('mine_ms')} · 评估 {timing.get('eval_ms')} · "
        f"去重 {timing.get('dedup_ms')} · 入库 {timing.get('ingest_ms')} · "
        f"合计 {timing.get('total_ms')}。\n"
        f"当前因子库健康度：有效 {health.get('valid')}/{health.get('total')} "
        f"（占比 {health.get('valid_ratio')}），衰减 {health.get('decayed')}，"
        f"未评估 {health.get('unevaluated')}，LLM挖掘 {health.get('llm_mined')}。\n"
    )
    if degraded:
        dh = result.get("data_health") or {}
        body += f"⚠ degraded_data=true：{dh.get('degraded_note') or dh.get('qlib_reason') or '数据可能不新鲜'}\n"
    body += f"job_run_id={result.get('job_run_id')}"
    pub = await publish_proactive(
        job_id=job_id,
        title="因子挖掘",
        body=body,
        role_id="quant_researcher",
    )
    return {**pub, **result}


_QLIB_UPDATE_FAIL_STREAK = 0
_QLIB_RETRY_SCHEDULED = False


async def _stock_daily_count_for(day: date) -> int:
    from sqlalchemy import func, select

    from server.storage.models import StockDaily

    factory = get_session_factory()
    async with factory() as db:
        n = (
            await db.execute(
                select(func.count()).select_from(StockDaily).where(StockDaily.trade_date == day)
            )
        ).scalar_one()
    return int(n or 0)


async def _schedule_qlib_retry(job_id: str) -> None:
    """One deferred retry 30 minutes after a failed update (in-process)."""
    global _QLIB_RETRY_SCHEDULED
    if _QLIB_RETRY_SCHEDULED:
        return
    _QLIB_RETRY_SCHEDULED = True

    async def _run() -> None:
        global _QLIB_RETRY_SCHEDULED
        try:
            await asyncio.sleep(30 * 60)
            await job_qlib_data_update(job_id, is_retry=True)
        finally:
            _QLIB_RETRY_SCHEDULED = False

    asyncio.create_task(_run())


async def job_qlib_data_update(
    job_id: str,
    *,
    is_retry: bool = False,
    **_kw: Any,
) -> dict[str, Any]:
    """Daily 18:35 research-dataset incremental update (akshare → qlib binary).

    Preflight: warn if stock_daily for the expected session is not archived yet.
    On failure: schedule one retry after 30 minutes; consecutive fail → alert.
    """
    global _QLIB_UPDATE_FAIL_STREAK

    from server.plugins.qlib_bridge import (
        expected_qlib_coverage_date,
        update_dataset_incremental,
    )
    from server.plugins.registry import get_plugins
    from server.scheduler.run_context import report_progress

    await report_progress("qlib_update", "Qlib 增量更新开始", force=True)
    get_plugins(force=False)
    expected = expected_qlib_coverage_date()
    # Prefer today's session after close for the update target
    try:
        from zoneinfo import ZoneInfo

        now_cn = datetime.now(ZoneInfo(get_settings().timezone or "Asia/Shanghai"))
    except Exception:  # noqa: BLE001
        now_cn = datetime.now(timezone(timedelta(hours=8)))
    session_day = now_cn.date() if now_cn.weekday() < 5 else expected

    archived_n = await _stock_daily_count_for(session_day)
    preflight_warn = ""
    if archived_n < 100:
        preflight_warn = (
            f"前置校验：stock_daily 交易日 {session_day.isoformat()} 仅 {archived_n} 行"
            "（15:35 收盘快照可能未归档）；仍继续尝试 qlib 增量，但结果可能不完整。"
            f" 期望覆盖日={expected.isoformat()}。"
        )
        await append_run_log(
            job_id,
            status="warn",
            message=preflight_warn,
            detail={"session_day": session_day.isoformat(), "stock_daily_rows": archived_n},
        )
        await publish_proactive(
            job_id=job_id,
            title="告警：收盘快照未归档（Qlib 更新前置）",
            body=preflight_warn,
            role_id="quant_researcher",
        )

    await report_progress("incremental", "增量写入 qlib", None)
    result = await asyncio.to_thread(update_dataset_incremental)
    msg = result.get("message") or ("ok" if result.get("ok") else "failed")
    if result.get("skipped"):
        await append_run_log(job_id, status="skipped", message=msg, detail=result)
        return {"ok": True, "skipped": True, **result}

    ok = bool(result.get("ok"))
    src = ""
    try:
        src = (
            (result.get("validation") or {}).get("source_label")
            or (result.get("stage") or {}).get("primary_source")
            or ""
        )
    except Exception:  # noqa: BLE001
        src = ""
    body = f"【Qlib 数据集增量更新】{'（重试）' if is_retry else ''}{msg}"
    if preflight_warn:
        body = preflight_warn + "\n" + body
    if src:
        body += f"\n来源：{src}"
    if not ok:
        _QLIB_UPDATE_FAIL_STREAK += 1
        errs = (result.get("validation") or {}).get("errors") or []
        if errs:
            body += "\n校验问题：" + "；".join(str(e) for e in errs[:5])
        await append_run_log(job_id, status="error", message=msg, detail=result)
        if not is_retry:
            await _schedule_qlib_retry(job_id)
            body += "\n已安排 30 分钟后自动重试一次。"
        title = (
            "告警：Qlib 数据更新连续失败"
            if is_retry or _QLIB_UPDATE_FAIL_STREAK >= 2
            else "告警：Qlib 数据更新失败"
        )
        if is_retry or _QLIB_UPDATE_FAIL_STREAK >= 2:
            body += f"\n连续失败 {_QLIB_UPDATE_FAIL_STREAK} 次；因子/回测/T+1 预测可能不可用。"
        pub = await publish_proactive(
            job_id=job_id,
            title=title,
            body=body,
            role_id="quant_researcher",
        )
        return {**pub, **result, "ok": False, "fail_streak": _QLIB_UPDATE_FAIL_STREAK}

    _QLIB_UPDATE_FAIL_STREAK = 0
    await append_run_log(job_id, status="ok", message=msg, detail=result)
    await report_progress("完成", str(msg)[:100], 100.0, force=True)
    pub = await publish_proactive(
        job_id=job_id,
        title="Qlib 数据增量更新",
        body=body,
        role_id="quant_researcher",
    )
    return {**pub, **result}


async def job_weekly_evolution(job_id: str, **_kw: Any) -> dict[str, Any]:
    growth = await cards_mem.list_growth()
    lines = ["【周度进化报告】角色命中率汇总："]
    if not growth:
        lines.append("- 暂无卡片回检数据。")
    for g in growth:
        lines.append(
            f"- {g['role_id']}: 卡片 {g['cards_total']}，命中率 {g['hit_rate']:.0%}"
        )
        report = (
            f"周报：{g['role_id']} 共产出 {g['cards_total']} 张卡片，"
            f"命中率 {g['hit_rate']:.0%}。"
        )
        factory = get_session_factory()
        async with factory() as db:
            row = await db.get(RoleGrowth, g["role_id"])
            if row is not None:
                row.report = report
                await db.commit()
    return await publish_proactive(
        job_id=job_id,
        title="周度进化报告",
        body="\n".join(lines),
        role_id="strategy_manager",
    )


async def job_custom(job_id: str, *, prompt: str = "", role_id: str = "strategy_manager", **_kw: Any) -> dict[str, Any]:
    text = (prompt or "定时任务心跳").strip()
    title = text.split("\n", 1)[0][:80] or "自定义任务"
    return await publish_proactive(
        job_id=job_id,
        title=title,
        body=text,
        role_id=role_id or "strategy_manager",
    )


async def job_macro_ingest(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Daily 17:30 — fetch macro via akshare and auto-ingest to knowledge."""
    from server.knowledge.ingest import ingest_document
    from server.memory.graph import merge_node
    from server.plugins.akshare_bridge import query_macro

    result = await asyncio.to_thread(query_macro, "all")
    body = (
        f"{result.summary}\n\n"
        f"来源：{result.source}；数据时点：{result.data_asof.isoformat()}。"
        "（完整 24 个月序列见工具 data，入库正文仅保留压缩摘要。）"
    )
    ingested = await ingest_document(
        title=f"中国宏观数据快照 {result.data_asof.date().isoformat()}",
        body=body,
        source=result.source or "akshare.macro",
        source_type="tool",
        data_asof=result.data_asof,
        symbols=["宏观"],
        meta={"tool": "query_macro", "plugin": "akshare_bridge"},
    )
    try:
        merge_node("Concept", "宏观", {"source": "akshare_bridge", "kind": "macro"})
        if ingested.get("id"):
            merge_node(
                "Event",
                f"宏观快照_{result.data_asof.date().isoformat()}",
                {"source": result.source, "knowledge_id": ingested.get("id")},
            )
    except Exception:  # noqa: BLE001
        logger.exception("macro concept graph merge failed")

    pub = await publish_proactive(
        job_id=job_id,
        title="宏观数据入库",
        body=f"【宏观抓取】已入库。{result.summary}",
        role_id="data_analyst",
        tool_results=[result],
    )
    return {**pub, "ingest": ingested, "summary": result.summary}


async def job_stock_snapshot_refresh(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Refresh full A-share board into stock_snapshots (trading session only)."""
    from server.market import snapshots as snap
    from server.plugins.akshare_bridge import is_cn_a_session

    if not is_cn_a_session():
        meta = await snap.get_snapshot_meta()
        return await publish_proactive(
            job_id=job_id,
            title="行情快照（跳过）",
            body=f"非交易时段，保留最近收盘快照（{meta.get('count') or 0} 只）。",
            role_id="data_analyst",
        )
    result = await snap.refresh_snapshots(force=True)
    try:
        from server.market import instrument_registry as ireg

        ireg.refresh_from_akshare(force=False)
    except Exception as reg_exc:  # noqa: BLE001
        logger.info("instrument registry refresh soft-fail: %s", reg_exc)
    asof_cn = format_cn_datetime(result.get("snapshot_time"))
    body = (
        f"【全市场快照】写入 {result.get('count') or 0} 只；"
        f"截至 {asof_cn}（北京时间）；"
        f"source={result.get('source')}"
    )
    if not result.get("ok"):
        err = str(result.get("error") or "refresh failed")
        body = f"【全市场快照失败】{err}"
        await append_run_log(
            job_id,
            status="error",
            message=err[:4000],
            detail={"error": err, "count": result.get("count") or 0},
        )
    return await publish_proactive(
        job_id=job_id,
        title="行情快照刷新",
        body=body,
        role_id="data_analyst",
    )


async def job_close_snapshot(job_id: str, **_kw: Any) -> dict[str, Any]:
    """15:35 close board: force refresh + archive stock_daily (bypass session check)."""
    from server.market import snapshots as snap

    result = await snap.refresh_snapshots(force=True, archive_daily=True)
    try:
        from server.market import instrument_registry as ireg

        ireg.refresh_from_akshare(force=True)
    except Exception as reg_exc:  # noqa: BLE001
        logger.info("instrument registry refresh soft-fail: %s", reg_exc)
    n = int(result.get("count") or 0)
    archived = int(result.get("archived") or 0)
    archived_idx = int(result.get("archived_indices") or 0)
    valuation_n = int(result.get("valuation_copied") or 0)
    td = result.get("trade_date") or "—"
    if not result.get("ok"):
        err = str(result.get("error") or "close snapshot failed")
        await append_run_log(
            job_id,
            status="error",
            message=err[:4000],
            detail=result,
        )
        return await publish_proactive(
            job_id=job_id,
            title="收盘快照失败",
            body=f"【收盘快照失败】{err}",
            role_id="data_analyst",
        )
    body = (
        f"今日收盘快照 {n} 只（归档 stock_daily 个股 {archived} 行"
        f" + 指数 {archived_idx} 行，估值转存 {valuation_n} 行，交易日 {td}）"
    )
    settle_note = ""
    try:
        from server.research.agent_predictions import settle_predictions

        settle = await settle_predictions()
        settle_note = (
            f"；预测结算 {int(settle.get('settled') or 0)} 条"
            f"（延期 {len(settle.get('deferred_archive_pending') or {})} 日）"
        )
    except Exception as settle_exc:  # noqa: BLE001
        logger.warning("post-archive settle_predictions failed: %s", settle_exc)
        settle_note = f"；预测结算跳过（{settle_exc}）"
    body += settle_note
    return await publish_proactive(
        job_id=job_id,
        title="收盘快照",
        body=body,
        role_id="data_analyst",
    )


async def job_valuation_backfill(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Weekly incremental: fill pe-null stock_daily rows in the last 30 days."""
    from server.market.valuation_backfill import run_valuation_backfill

    end = date.today()
    start = end - timedelta(days=30)
    try:
        result = await asyncio.to_thread(
            run_valuation_backfill,
            start=start.isoformat(),
            end=end.isoformat(),
            workers=2,
            symbols=None,
        )
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        await append_run_log(job_id, status="error", message=err[:4000], detail={"error": err})
        return await publish_proactive(
            job_id=job_id,
            title="估值回填失败",
            body=f"【估值回填失败】{err}",
            role_id="data_analyst",
            push_mode="timeline_only",
        )
    body = (
        f"【估值回填】{start.isoformat()}~{end.isoformat()}\n"
        f"目标 {result.get('target_rows') or 0} 行 · "
        f"乐咕/主源补齐 {result.get('filled_lg') or 0} · "
        f"百度补齐 {result.get('filled_baidu') or 0} · "
        f"仍缺 {result.get('still_missing') or 0} · "
        f"symbols={result.get('symbols_done') or 0}"
    )
    pub = await publish_proactive(
        job_id=job_id,
        title="估值回填",
        body=body,
        role_id="data_analyst",
        push_mode="timeline_only",
    )
    return {**pub, **result}


async def job_update_business_segments(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Incremental business segment refresh (earnings season weekly; else month-start week)."""
    from datetime import datetime

    from server.market.business_segments import run_incremental_update

    now = datetime.now()
    month = now.month
    earnings_season = month in (3, 4, 8, 10)
    if not earnings_season and now.day > 7:
        msg = "skipped: off-season monthly (runs in calendar week 1 only)"
        await append_run_log(job_id, status="skipped", message=msg)
        return {"ok": True, "skipped": True, "job_id": job_id, "reason": msg}

    try:
        result = await asyncio.to_thread(run_incremental_update, universe="all", periods=1)
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        await append_run_log(job_id, status="error", message=err[:4000], detail={"error": err})
        return await publish_proactive(
            job_id=job_id,
            title="主营构成更新失败",
            body=f"【主营构成更新失败】{err}",
            role_id="data_analyst",
            push_mode="timeline_only",
        )
    body = (
        f"【主营构成增量】覆盖率 {result.get('coverage_pct')}% "
        f"({result.get('success')}/{result.get('total')}) "
        f"来源分布 {result.get('source_counts')} "
        f"失败 {len(result.get('failed') or {})} 只"
    )
    if result.get("unexpected_source_warning"):
        body += f"\n⚠ 非预期来源占比: {result.get('unexpected_source_warning')}"
    pub = await publish_proactive(
        job_id=job_id,
        title="主营构成更新",
        body=body,
        role_id="data_analyst",
        push_mode="timeline_only",
    )
    await append_run_log(job_id, status="done", message=body[:4000], detail=result)
    return {**pub, **result}


async def job_trade_settle(job_id: str, **_kw: Any) -> dict[str, Any]:
    """15:45 paper account mark-to-market vs stock_daily + HS300 (Agent + 机械基准)."""
    from server.trading import engine as te

    try:
        result = await te.settle_all_paper()
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        await append_run_log(job_id, status="error", message=err[:4000], detail={"error": err})
        return await publish_proactive(
            job_id=job_id,
            title="模拟盘结算失败",
            body=f"【模拟盘结算失败】{err}",
            role_id="strategy_manager",
            push_mode="timeline_only",
        )
    agent = result.get("agent") or {}
    mech = result.get("mechanical") or {}
    body = (
        f"【模拟盘结算】{agent.get('trade_date')}\n"
        f"Agent 现金 {agent.get('cash')} · 市值 {agent.get('market_value')} · "
        f"总资产 {agent.get('total_assets')} · 累计 {float(agent.get('cumulative_return') or 0):.2%}\n"
        f"机械基准 总资产 {mech.get('total_assets')} · 累计 {float(mech.get('cumulative_return') or 0):.2%}"
    )
    a_ret = float(agent.get("cumulative_return") or 0)
    m_ret = float(mech.get("cumulative_return") or 0)
    body += f"\nAgent 增值（相对机械）{(a_ret - m_ret):.2%}"
    if agent.get("hs300_return") is not None:
        body += f" · 沪深300 {float(agent['hs300_return']):.2%}"
    pub = await publish_proactive(
        job_id=job_id,
        title="模拟盘日终结算",
        body=body,
        role_id="strategy_manager",
        push_mode="timeline_only",
    )
    return {**pub, **result}


async def job_auto_trade(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Intraday paper auto-trade (skip when trading.auto.enabled=false / off_hours / throttled)."""
    from server.trading import auto_trade as at

    try:
        result = await at.run_auto_trade()
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        await append_run_log(job_id, status="error", message=err[:4000], detail={"error": err})
        return await publish_proactive(
            job_id=job_id,
            title="自动交易失败",
            body=f"【自动交易失败】{err}",
            role_id="strategy_manager",
            push_mode="timeline_only",
        )
    if result.get("skipped"):
        skip = result.get("skipped")
        reason = result.get("reason") or skip
        await append_run_log(
            job_id,
            status="ok",
            message=f"auto_trade skipped — {reason}",
            detail=result,
        )
        return {**result, "skipped": True}
    body = str(result.get("push_body") or "自动交易完成")
    pub = await publish_proactive(
        job_id=job_id,
        title="模拟盘自动交易",
        body=body,
        role_id="strategy_manager",
        push_mode="timeline_only",
    )
    return {**pub, **result}


def _fmt_yi(v: float) -> str:
    return f"{v / 1e8:.2f}亿"


async def job_capital_flow(job_id: str, **_kw: Any) -> dict[str, Any]:
    """15:35 资金流向：真实源(THS→EM) + 量价估算 + 行业/板块/市场/场外聚合。"""
    from server.market import capital_flow as cf

    try:
        result = await cf.run_capital_flow_job()
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        await append_run_log(job_id, status="error", message=err[:4000], detail={"error": err})
        return await publish_proactive(
            job_id=job_id,
            title="资金流向采集失败",
            body=f"【资金流向失败】{err}",
            role_id="data_analyst",
            push_mode="job_session",
        )

    td = result.get("trade_date") or "—"
    net = float(result.get("market_net_inflow") or 0)
    label = result.get("external_label") or "观望"
    cov = float(result.get("real_coverage") or 0)
    top_in = result.get("top_inflow_industries") or []
    top_out = result.get("top_outflow_industries") or []
    in_line = "、".join(
        f"{x.get('key')}({_fmt_yi(float(x.get('net_inflow') or 0))})" for x in top_in
    ) or "—"
    out_line = "、".join(
        f"{x.get('key')}({_fmt_yi(float(x.get('net_inflow') or 0))})" for x in top_out
    ) or "—"
    est_note = ""
    if result.get("has_estimate") or cov < 0.999:
        est_note = f"\n※ 真实源覆盖率 {cov:.0%}；未覆盖部分为量价估算（非主力净流入）。"
    cons = result.get("conservation") or {}
    cons_note = ""
    if not cons.get("ok", True):
        cons_note = "\n⚠ 守恒校验未通过，已记 data_source_status warning。"

    # 量价/量能背离：扫描 + 写卡片 + 日报尾部（真实大单优先，估算降级）
    div_payload: dict[str, Any] = {}
    div_note = ""
    try:
        from datetime import date as date_cls

        from server.research import flow_divergence as fd

        td_d = None
        try:
            td_d = date_cls.fromisoformat(str(td)[:10])
        except ValueError:
            td_d = None
        div_payload = await fd.run_divergence_after_job(trade_date=td_d)
        div_note = fd.format_divergence_push_lines(list(div_payload.get("items") or []), limit=10)
        if div_note:
            div_note = "\n" + div_note
    except Exception as exc:  # noqa: BLE001
        div_payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        div_note = f"\n⚠ 量价/量能背离扫描失败：{type(exc).__name__}"

    body = (
        f"【资金日报】{td}\n"
        f"场内净流入 {_fmt_yi(net)}；场外推断={label}\n"
        f"行业流入前三：{in_line}\n"
        f"行业流出前三：{out_line}"
        f"{est_note}{cons_note}{div_note}"
    )
    pub = await publish_proactive(
        job_id=job_id,
        title="资金日报",
        body=body,
        role_id="data_analyst",
        push_mode="job_session",
    )
    return {**pub, **result, "divergence": div_payload}


async def job_minute_bars(job_id: str, **_kw: Any) -> dict[str, Any]:
    """15:40 全市场分钟线落库：当日 5m + 30m（腾讯主源，东财降级）。"""
    from server.market import minute_bars as mb

    try:
        result = await mb.run_minute_bars_job()
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        await append_run_log(job_id, status="error", message=err[:4000], detail={"error": err})
        return await publish_proactive(
            job_id=job_id,
            title="分钟线采集失败",
            body=f"【分钟线失败】{err}",
            role_id="data_analyst",
            push_mode="job_session",
        )

    td = result.get("trade_date") or "—"
    ok = int(result.get("ok") or 0)
    total = int(result.get("universe") or 0)
    fail = int(result.get("fail") or 0)
    cov = float(result.get("coverage") or 0)
    written = int(result.get("written") or 0)
    retained = int(result.get("retained_5m_deleted") or 0)
    body = (
        f"【分钟线落库】{td}\n"
        f"覆盖率 {ok}/{total}（{cov:.1%}），失败 {fail}，写入 {written} 根 K 线"
        f"（periods={','.join(result.get('periods') or [])}）。"
    )
    if retained:
        body += f"\n月初清理 5 分钟线历史 {retained} 行。"
    if cov < 0.95:
        body += "\n⚠ 覆盖率低于 95%，请检查 minute.tx / minute.em 源状态。"
    pub = await publish_proactive(
        job_id=job_id,
        title="分钟线落库",
        body=body,
        role_id="data_analyst",
        push_mode="job_session",
    )
    return {**pub, **result}


async def job_supply_chain_extract(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Daily supply-chain LLM extract for watchlist/positions/hot boards (cap 50)."""
    from server.knowledge import supply_chain_extract as sc

    try:
        result = await sc.run_supply_chain_job(limit=50)
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        await append_run_log(job_id, status="error", message=err[:4000], detail={"error": err})
        return await publish_proactive(
            job_id=job_id,
            title="供应链抽取失败",
            body=f"【供应链抽取失败】{err}",
            role_id="fundamental_researcher",
            push_mode="timeline_only",
        )

    body = (
        f"【供应链抽取】处理 {result.get('universe')} 家，"
        f"新写入 {result.get('written')} 条事实（official/互动易自动确认，研报估算进 pending）。"
        f"图谱已同步 confirmed 的 SUPPLIES_TO 边。"
    )
    pub = await publish_proactive(
        job_id=job_id,
        title="供应链抽取",
        body=body,
        role_id="fundamental_researcher",
        push_mode="timeline_only",
    )
    return {**pub, **result}


async def job_announcement_ingest(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Daily 17:30 — query announcements for watchlist+positions; ingest PDFs; push majors."""
    from server.knowledge.connectors import announcement as ann_conn
    from server.plugins.announcement_crawler import is_major_announcement

    symbols = await ann_conn.watchlist_and_position_symbols()
    results = await ann_conn.ingest_announcements(symbols, days=14, auto_pdf=True, max_pdf_per_symbol=2)
    total = sum(int(r.get("count") or 0) for r in results)
    ingested_n = sum(len(r.get("ingested") or []) for r in results)
    major_lines: list[str] = []
    for r in results:
        for it in r.get("major") or []:
            if not is_major_announcement(it):
                continue
            major_lines.append(
                f"- {r.get('symbol')} [{it.get('category')}] {it.get('title')} "
                f"（{it.get('published_at') or '—'}）"
            )
    body = (
        f"【公告抓取】自选/持仓 {len(symbols)} 只，近14日公告合计 {total} 条，"
        f"PDF 入库尝试 {ingested_n} 次。\n"
        + "\n".join(f"- {r.get('symbol')}: {r.get('summary')}" for r in results[:12])
    )
    pub = await publish_proactive(
        job_id=job_id,
        title="公告抓取入库",
        body=body,
        role_id="data_analyst",
    )
    # 重大公告即时推送舆情监控员
    if major_lines:
        await publish_proactive(
            job_id=job_id,
            title="重大公告摘要",
            body="【舆情监控】检测到重大/业绩类公告：\n" + "\n".join(major_lines[:20]),
            role_id="sentiment_monitor",
        )
    return {**pub, "symbols": symbols, "total": total, "ingested": ingested_n, "major": len(major_lines)}


async def job_board_sync(job_id: str, **_kw: Any) -> dict[str, Any]:
    """16:30 板块同步：同花顺概念(+东财并集) + 风格规则 → boards/board_members + Neo4j."""
    from server.market import boards as board_svc

    result = await board_svc.sync_boards_job()
    concept_n = int(result.get("concept_boards") or 0)
    member_n = int(result.get("memberships") or 0)
    src = result.get("source_label") or "未知"
    deg = "（降级）" if result.get("degraded") else ""
    diff = result.get("diff") or {}
    body = (
        f"【板块同步】{deg}来源={src}\n"
        f"板块库 {concept_n} 个概念板块 / {member_n} 条归属关系；"
        f"风格 {result.get('style_boards')} 个；"
        f"变更 +{diff.get('added', 0)}/-{diff.get('removed', 0)}。\n"
        f"{result.get('region_note') or ''}\n"
        f"状态：{result.get('source_status')}"
    )
    pub = await publish_proactive(
        job_id=job_id,
        title="板块同步",
        body=body,
        role_id="data_analyst",
    )
    return {**pub, **result}


async def job_data_reconcile(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Full-range stock_daily / qlib integrity audit + capped hole fill."""
    result = await run_startup_reconcile(fill=True, publish=True)
    return {"job_id": job_id, **result}


async def job_t1_prediction(job_id: str, **_kw: Any) -> dict[str, Any]:
    """Daily 19:00 T+1 composite prediction (after qlib 18:35).

    If qlib does not cover the expected session, trigger one incremental update.
    Still stale → skip with an explicit reason (never emit fake「明日预测」on T-2).
    """
    from server.plugins.qlib_bridge import update_dataset_incremental
    from server.plugins.registry import get_plugins
    from server.research.composite import (
        assert_qlib_fresh_for_prediction,
        format_prediction_table,
        persist_prediction_cards,
        rank_by_composite,
    )
    from server.research.prediction_run import (
        PredictionRunConflict,
        prediction_run_guard,
        prediction_run_note,
    )
    from server.scheduler.run_context import report_progress

    try:
        async with prediction_run_guard("scheduler"):
            get_plugins(force=False)
            await report_progress("加载权重快照", "加载权重快照", force=True)
            fresh, reason, cov = await asyncio.to_thread(assert_qlib_fresh_for_prediction)
            update_detail: dict[str, Any] | None = None
            if not fresh:
                await append_run_log(
                    job_id,
                    status="warn",
                    message=f"qlib 未覆盖期望交易日，先触发增量更新：{reason}",
                    detail={"coverage_last": cov.isoformat() if cov else None},
                )
                update_detail = await asyncio.to_thread(update_dataset_incremental)
                fresh, reason, cov = await asyncio.to_thread(assert_qlib_fresh_for_prediction)
                if not fresh:
                    skip_body = (
                        f"【明日预测清单】已跳过：{reason}\n"
                        "已尝试自动增量更新仍失败；禁止用旧数据假装新预测。"
                    )
                    if update_detail:
                        skip_body += (
                            f"\n增量结果：ok={update_detail.get('ok')} "
                            f"msg={update_detail.get('message') or ''}"
                        )
                    await append_run_log(
                        job_id,
                        status="skipped",
                        message=reason[:4000],
                        detail={"reason": reason, "update": update_detail},
                    )
                    prediction_run_note(ok=False, message=str(reason)[:500])
                    return await publish_proactive(
                        job_id=job_id,
                        title="明日预测清单（已跳过）",
                        body=skip_body,
                        role_id="quant_researcher",
                    )

            await report_progress("计算截面得分", "计算截面得分", None)
            result = await asyncio.to_thread(rank_by_composite)
            table = format_prediction_table(result)
            if result.get("skipped") or not result.get("ok"):
                reason2 = result.get("reason") or "未知原因"
                await append_run_log(
                    job_id,
                    status="skipped",
                    message=reason2[:4000],
                    detail=result,
                )
                prediction_run_note(ok=False, message=str(reason2)[:500])
                return await publish_proactive(
                    job_id=job_id,
                    title="明日预测清单（已跳过）",
                    body=f"【明日预测清单】已跳过：{reason2}\n禁止用旧数据假装新预测。",
                    role_id="quant_researcher",
                )

            n_pred = int(result.get("top_n") or len(result.get("rows") or []) or 0)
            await report_progress("生成预测", f"生成预测 {n_pred} 只", None)
            saved = await persist_prediction_cards(result)
            await report_progress("持久化完成", "持久化完成", force=True)
            body = (
                f"{table}\n\n"
                f"已写入预测卡片 {saved.get('saved') or 0} 张；"
                f"覆盖={result.get('coverage_last')}；"
                f"universe={result.get('universe_size')}。"
            )
            if update_detail and update_detail.get("ok"):
                body += "\n（预测前已自动补齐一次 qlib 增量）"
            pub = await publish_proactive(
                job_id=job_id,
                title="明日预测清单",
                body=body,
                role_id="quant_researcher",
            )
            prediction_run_note(ok=True, message="ok")
            return {**pub, **result, "cards": saved}
    except PredictionRunConflict as exc:
        msg = "手动生成进行中，调度跳过"
        await append_run_log(job_id, status="skipped", message=msg)
        return {"ok": True, "skipped": True, "reason": str(exc)}


async def job_log_archive(job_id: str, **_kw: Any) -> dict[str, Any]:
    """00:00 daily — zip yesterday's hourly logs into archive/archive-YYYY-MM-DD.zip."""
    from server.log_manage import archive_day

    path = archive_day()
    detail = {"archive": str(path) if path else None}
    if path:
        logger.info("log archive written → %s", path)
        msg = f"日志归档完成：{path.name}"
    else:
        msg = "日志归档：昨日无按小时切分的日志文件"
    await append_run_log(job_id=job_id, status="ok", detail=detail, message=msg)
    return {"ok": True, **detail}


async def job_daily_commentary(job_id: str, **_kw: Any) -> dict[str, Any]:
    """19:30 weekdays — AI stock commentary after T+1 predictions (19:00)."""
    from server.publish import commentary

    today = date.today()
    await append_run_log(job_id, status="running", message=f"开始生成 {today.isoformat()} 股评")
    result = await commentary.run_pipeline(today)
    if result.get("ok"):
        status = str(result.get("status") or "published")
        if status == "drafted":
            msg = "股评草稿已保存（自动发布关闭，待人工检查）"
        else:
            msg = f"股评发布成功（{result.get('publish_mode') or '—'}）"
        await append_run_log(job_id, status="ok", detail=result, message=msg)
    else:
        msg = str(result.get("error") or "股评流水线失败")
        await append_run_log(job_id, status="error", detail=result, message=msg)
    return result


HANDLERS: dict[str, Any] = {
    "premarket_brief": job_premarket_brief,
    "close_review": job_close_review,
    "intraday_alert": job_intraday_alert,
    "card_review": job_card_review,
    "settle_predictions": job_settle_predictions,
    "factor_reweight": job_factor_reweight,
    "news_ingest": job_news_ingest,
    "freshness_scan": job_freshness_scan,
    "factor_eval": job_factor_eval,
    "factor_mining": job_factor_mining,
    "qlib_data_update": job_qlib_data_update,
    "t1_prediction": job_t1_prediction,
    "weekly_evolution": job_weekly_evolution,
    "macro_ingest": job_macro_ingest,
    "announcement_ingest": job_announcement_ingest,
    "board_sync": job_board_sync,
    "stock_snapshot_refresh": job_stock_snapshot_refresh,
    "close_snapshot": job_close_snapshot,
    "capital_flow": job_capital_flow,
    "minute_bars": job_minute_bars,
    "supply_chain_extract": job_supply_chain_extract,
    "data_reconcile": job_data_reconcile,
    "valuation_backfill": job_valuation_backfill,
    "update_business_segments": job_update_business_segments,
    "trade_settle": job_trade_settle,
    "auto_trade": job_auto_trade,
    "log_archive": job_log_archive,
    "daily_commentary": job_daily_commentary,
    "custom": job_custom,
}

BUILTIN_SPECS: list[dict[str, Any]] = [
    {
        "id": "builtin_premarket_brief",
        "name": "开盘前简报",
        "cron": "30 8 * * mon-fri",
        "role_id": "strategy_manager",
        "handler": "premarket_brief",
        "prompt": "汇总隔夜要闻与自选股异动",
        "push_mode": "new_session",
    },
    {
        "id": "builtin_close_review",
        "name": "收盘复盘",
        "cron": "30 15 * * mon-fri",
        "role_id": "strategy_manager",
        "handler": "close_review",
        "prompt": "对自选股逐一复盘并生成卡片",
        "push_mode": "new_session",
    },
    {
        "id": "builtin_intraday_alert",
        "name": "盯盘告警",
        "cron": "*/15 9-14 * * mon-fri",
        "role_id": "sentiment_monitor",
        "handler": "intraday_alert",
        "prompt": "交易时段异动告警",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_settle_predictions",
        "name": "预测战绩结算",
        "cron": "10 16 * * mon-fri",
        "role_id": "risk_officer",
        "handler": "settle_predictions",
        "prompt": "agent_predictions T+1/T+5 回检（归档覆盖率≥80%后结算；不足则延期）",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_card_review",
        "name": "卡片回检",
        "cron": "0 18 * * *",
        "role_id": "risk_officer",
        "handler": "card_review",
        "prompt": "到期卡片回检更新命中率",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_factor_reweight",
        "name": "因子权重重估",
        "cron": "30 18 * * *",
        "role_id": "quant_researcher",
        "handler": "factor_reweight",
        "prompt": "用评估历史与预测回检动态更新因子权重",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_news_ingest",
        "name": "新闻抓取入库",
        "cron": "0 * * * *",
        "role_id": "data_analyst",
        "handler": "news_ingest",
        "prompt": "RSS/公告自动入库",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_freshness_scan",
        "name": "数据新鲜度巡检",
        "cron": "*/30 * * * *",
        "role_id": "data_analyst",
        "handler": "freshness_scan",
        "prompt": "更新各数据源新鲜度状态",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_factor_eval",
        "name": "因子评估",
        "cron": "0 17 * * mon-fri",
        "role_id": "quant_researcher",
        "handler": "factor_eval",
        "prompt": "重算 IC/ICIR/分层（经 qlib_bridge 数据集）",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_factor_mining",
        "name": "因子挖掘",
        "cron": "0 22 * * *",
        "role_id": "quant_researcher",
        "handler": "factor_mining",
        "prompt": "自主挖因子→三段评估→去重入库（每晚限20候选）",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_qlib_data_update",
        "name": "Qlib 数据增量更新",
        "cron": "35 18 * * mon-fri",
        "role_id": "quant_researcher",
        "handler": "qlib_data_update",
        "prompt": "研究数据集日终增量更新（akshare→qlib 二进制，非实时行情）",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_t1_prediction",
        "name": "T+1 预测",
        "cron": "0 19 * * mon-fri",
        "role_id": "quant_researcher",
        "handler": "t1_prediction",
        "prompt": "复合因子打分→看多Top20/看空Bottom10预测卡片与明日清单（qlib未更新则跳过）",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_macro_ingest",
        "name": "宏观数据抓取入库",
        "cron": "30 17 * * *",
        "role_id": "data_analyst",
        "handler": "macro_ingest",
        "prompt": "抓取中国宏观指标并自动入库",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_announcement_ingest",
        "name": "公告抓取",
        "cron": "30 17 * * *",
        "role_id": "sentiment_monitor",
        "handler": "announcement_ingest",
        "prompt": "自选股+持仓股公告抓取入库，重大公告推送舆情摘要",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_board_sync",
        "name": "板块同步",
        "cron": "30 16 * * *",
        "role_id": "data_analyst",
        "handler": "board_sync",
        "prompt": "同花顺/东财概念板块+风格规则全量刷新 boards/board_members",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_stock_snapshot_refresh",
        "name": "全市场行情快照",
        "cron": "* 9-11,13-14 * * mon-fri",
        "role_id": "data_analyst",
        "handler": "stock_snapshot_refresh",
        "prompt": "交易时段每分钟刷新 akshare 全 A 快照",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_close_snapshot",
        "name": "收盘快照",
        "cron": "35 15 * * mon-fri",
        "role_id": "data_analyst",
        "handler": "close_snapshot",
        "prompt": "15:35 强制拉取全市场收盘快照并归档 stock_daily",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_trade_settle",
        "name": "模拟盘结算",
        "cron": "45 15 * * mon-fri",
        "role_id": "strategy_manager",
        "handler": "trade_settle",
        "prompt": "15:45 按 stock_daily 收盘价重估模拟盘资产并写每日快照（含沪深300对比）",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_auto_trade",
        "name": "模拟盘自动交易",
        "cron": "*/15 9-14 * * mon-fri",
        "role_id": "strategy_manager",
        "handler": "auto_trade",
        "prompt": "交易时段内周期性目标驱动自动交易（间隔可调；代码风控硬闸门 + 决策卡片留痕）；enabled=false 跳过",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_capital_flow",
        "name": "资金流向采集",
        "cron": "35 15 * * mon-fri",
        "role_id": "data_analyst",
        "handler": "capital_flow",
        "prompt": "收盘后资金流向：THS/EM 真实源 + 量价估算 + 行业/板块/市场聚合",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_minute_bars",
        "name": "分钟线落库",
        "cron": "40 15 * * mon-fri",
        "role_id": "data_analyst",
        "handler": "minute_bars",
        "prompt": "全市场当日 5/30 分钟线 upsert（腾讯主源，东财降级）；月初清理 5m 超 6 个月",
        "push_mode": "job_session",
    },
    {
        "id": "builtin_supply_chain_extract",
        "name": "供应链抽取",
        "cron": "10 18 * * mon-fri",
        "role_id": "fundamental_researcher",
        "handler": "supply_chain_extract",
        "prompt": "自选+持仓+热门板块（≤50）LLM 抽取供应链事实；无证据丢弃；confirmed 写 Neo4j SUPPLIES_TO",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_data_reconcile",
        "name": "数据完整性对账",
        "cron": "50 16 * * mon-fri",
        "role_id": "data_analyst",
        "handler": "data_reconcile",
        "prompt": "全区间核对交易日历 vs stock_daily/qlib，按洞补拉（上限 RECONCILE_MAX_DAYS）",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_valuation_backfill",
        "name": "估值字段回填",
        "cron": "0 9 * * sat",
        "role_id": "data_analyst",
        "handler": "valuation_backfill",
        "prompt": "近30日 stock_daily pe 空缺增量回填（乐咕/东财→百度兜底）",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_update_business_segments",
        "name": "主营构成更新",
        "cron": "0 3 * * 1",
        "role_id": "data_analyst",
        "handler": "update_business_segments",
        "prompt": "财报季(3/4/8/10月)每周增量；其余月份仅月初周更新最近报告期主营构成",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_log_archive",
        "name": "日志日归档",
        "cron": "0 0 * * *",
        "role_id": "data_analyst",
        "handler": "log_archive",
        "prompt": "将前一日 agent/scheduler/api/web 按小时日志压缩为 archive-YYYY-MM-DD.zip",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_daily_commentary",
        "name": "每日股评发布",
        "cron": "30 19 * * mon-fri",
        "role_id": "stock_commentator",
        "handler": "daily_commentary",
        "prompt": "T+1 预测（19:00）+ qlib 更新（18:35）+ 战绩结算（16:10）之后：看多预测 → AI 客观记录 → 配图排版 → 公众号发布",
        "push_mode": "timeline_only",
    },
    {
        "id": "builtin_weekly_evolution",
        "name": "周度进化报告",
        "cron": "0 20 * * fri",
        "role_id": "strategy_manager",
        "handler": "weekly_evolution",
        "prompt": "汇总角色命中率生成进化报告",
        "push_mode": "new_session",
    },
]
