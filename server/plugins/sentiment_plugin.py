"""Market sentiment plugin — 本地舆情统计（knowledge_items）+ 新浪龙虎榜。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from server.core.tools import ToolResult, require_symbol
from server.market.symbol_sources import normalize_symbol
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

logger = logging.getLogger(__name__)

POS_WORDS = (
    "预增",
    "中标",
    "回购",
    "增持",
    "涨停",
    "创新高",
    "获批",
    "签约",
    "分红",
    "超预期",
    "扭亏",
    "并购",
    "扩产",
    "满产",
    "涨价",
)

NEG_WORDS = (
    "预亏",
    "减持",
    "违规",
    "立案",
    "处罚",
    "跌停",
    "退市",
    "质押",
    "诉讼",
    "下调",
    "亏损",
    "商誉",
    "解禁",
    "下滑",
    "被查",
)

NEWS_SOURCE_TYPES = ("news", "rss", "announcement", "bulletin")

_LHB_CACHE: dict[str, Any] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _run_async(async_fn, *args: Any, **kwargs: Any) -> Any:
    from server.core.loopref import run_coro_on_main

    return run_coro_on_main(
        lambda: async_fn(*args, **kwargs),
        timeout=120,
        label="market_sentiment",
    )


def _today_yyyymmdd() -> str:
    from zoneinfo import ZoneInfo

    from server.config import get_settings

    tz = ZoneInfo(get_settings().timezone or "Asia/Shanghai")
    return datetime.now(tz).strftime("%Y%m%d")


def _format_trade_date(date_str: str) -> str:
    s = str(date_str or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _find_column(columns: list[Any], *needles: str) -> str | None:
    for col in columns:
        name = str(col)
        if any(n in name for n in needles):
            return name
    return None


def _fetch_lhb_daily(trade_date: str) -> Any:
    import akshare as ak

    key = str(trade_date).strip()
    cached = _LHB_CACHE.get(key)
    if cached is not None:
        return cached
    df = ak.stock_lhb_detail_daily_sina(date=key)
    _LHB_CACHE[key] = df
    return df


def _score_sentiment(rows: list[Any]) -> tuple[int, int, float | None]:
    pos_hits = 0
    neg_hits = 0
    for row in rows:
        text = f"{row.title or ''} {(row.body or '')[:200]}"
        has_pos = any(w in text for w in POS_WORDS)
        has_neg = any(w in text for w in NEG_WORDS)
        if has_pos:
            pos_hits += 1
        if has_neg:
            neg_hits += 1
    denom = pos_hits + neg_hits
    if denom == 0:
        return pos_hits, neg_hits, None
    return pos_hits, neg_hits, round((pos_hits - neg_hits) / denom, 2)


async def _load_sentiment_rows(code: str, *, days: int) -> list[Any]:
    from sqlalchemy import select

    from server.storage.db import get_session_factory
    from server.storage.models import KnowledgeItem

    cutoff = _now() - timedelta(days=max(1, int(days)))
    factory = get_session_factory()
    async with factory() as db:
        return list(
            (
                await db.execute(
                    select(KnowledgeItem)
                    .where(
                        KnowledgeItem.status == "active",
                        KnowledgeItem.symbols.contains([code]),
                        KnowledgeItem.data_asof >= cutoff,
                    )
                    .order_by(KnowledgeItem.data_asof.desc())
                    .limit(50)
                )
            )
            .scalars()
            .all()
        )


async def _knowledge_count() -> int:
    from sqlalchemy import func, select

    from server.storage.db import get_session_factory
    from server.storage.models import KnowledgeItem

    factory = get_session_factory()
    async with factory() as db:
        return int(
            (
                await db.execute(select(func.count()).select_from(KnowledgeItem))
            ).scalar_one()
            or 0
        )


async def _max_news_ingested_at() -> datetime | None:
    from sqlalchemy import func, select

    from server.storage.db import get_session_factory
    from server.storage.models import KnowledgeItem

    factory = get_session_factory()
    async with factory() as db:
        return (
            await db.execute(
                select(func.max(KnowledgeItem.ingested_at)).where(
                    KnowledgeItem.status == "active",
                    KnowledgeItem.source_type.in_(NEWS_SOURCE_TYPES),
                )
            )
        ).scalar_one_or_none()


def query_sentiment(symbol: str | None = None, days: int = 7, **_kw: Any) -> ToolResult:
    raw, err = require_symbol(symbol, source="plugin.market_sentiment.query_sentiment")
    if err is not None:
        return err
    code = normalize_symbol(raw or "")
    window_days = max(1, int(days or 7))

    try:
        rows = _run_async(_load_sentiment_rows, code, days=window_days)
    except Exception as exc:  # noqa: BLE001
        logger.exception("query_sentiment db failed")
        return ToolResult(
            data={"ok": False, "error": str(exc), "symbol": code},
            summary=f"本地舆情查询失败：{exc}",
            source="plugin.market_sentiment",
            data_asof=_now(),
        )

    news_count = len(rows)
    by_source_type: dict[str, int] = {}
    for row in rows:
        st = str(row.source_type or "unknown")
        by_source_type[st] = int(by_source_type.get(st) or 0) + 1

    pos_hits, neg_hits, sentiment_score = _score_sentiment(rows)
    headlines = [
        {
            "title": (r.title or "")[:200],
            "source": (r.source or "")[:120],
            "source_type": r.source_type,
            "data_asof": r.data_asof.isoformat() if r.data_asof else None,
        }
        for r in rows[:5]
    ]
    latest_asof = rows[0].data_asof if rows else _now()

    data: dict[str, Any] = {
        "symbol": code,
        "days": window_days,
        "news_count": news_count,
        "by_source_type": by_source_type,
        "pos_hits": pos_hits,
        "neg_hits": neg_hits,
        "sentiment_score": sentiment_score,
        "headlines": headlines,
    }

    if news_count == 0:
        summary = f"近 {window_days} 天无本地舆情（knowledge_items 未收录该股）"
    elif sentiment_score is None:
        summary = f"{code} 近 {window_days} 天本地舆情 {news_count} 条；舆情中性/无明确极性词"
    else:
        summary = (
            f"{code} 近 {window_days} 天本地舆情 {news_count} 条；"
            f"极性得分 {sentiment_score}（利好 {pos_hits} / 利空 {neg_hits}）"
        )

    return ToolResult(
        data=data,
        summary=summary,
        source="plugin.market_sentiment",
        data_asof=latest_asof,
        granularity="daily",
    )


def query_lhb(symbol: str | None = None, date: str | None = None, **_kw: Any) -> ToolResult:
    trade_date = str(date or _kw.get("trade_date") or _today_yyyymmdd()).strip()
    trade_date = trade_date.replace("-", "")
    if len(trade_date) != 8 or not trade_date.isdigit():
        return ToolResult(
            data={"ok": False, "error": "invalid date", "date": trade_date},
            summary="龙虎榜 date 须为 YYYYMMDD",
            source="akshare.lhb.sina",
            data_asof=_now(),
            granularity="daily",
        )

    code_filter: str | None = None
    if symbol:
        code_filter = normalize_symbol(symbol)

    try:
        df = _fetch_lhb_daily(trade_date)
    except Exception as exc:  # noqa: BLE001
        logger.warning("query_lhb fetch failed: %s", exc)
        return ToolResult(
            data={"ok": False, "error": str(exc), "date": trade_date},
            summary=f"龙虎榜数据源不可用（新浪）：{exc}",
            source="akshare.lhb.sina",
            data_asof=_now(),
            granularity="daily",
        )

    if df is None or len(df) == 0:
        display = _format_trade_date(trade_date)
        return ToolResult(
            data={
                "ok": True,
                "date": trade_date,
                "symbol": code_filter,
                "rows": [],
                "total": 0,
            },
            summary=f"{display} 该日无龙虎榜数据（非交易日或无人上榜）",
            source="akshare.lhb.sina",
            data_asof=_now(),
            granularity="daily",
        )

    symbol_col = _find_column(list(df.columns), "代码")
    reason_col = _find_column(list(df.columns), "指标", "原因")

    records = df.to_dict("records")
    total = len(records)
    if code_filter and symbol_col:
        records = [
            r
            for r in records
            if normalize_symbol(str(r.get(symbol_col) or "")) == code_filter
        ]

    truncated = False
    if not code_filter and len(records) > 100:
        records = records[:100]
        truncated = True

    display = _format_trade_date(trade_date)
    if code_filter:
        n = len(records)
        reason = ""
        if n > 0 and reason_col:
            reason = str(records[0].get(reason_col) or "").strip()
        reason_part = f"（原因：{reason}）" if reason else ""
        summary = f"{display} 龙虎榜：{code_filter} 上榜 {n} 次{reason_part}"
    else:
        summary = f"{display} 龙虎榜共 {total} 条"
        if truncated:
            summary += "（展示前 100 条）"

    return ToolResult(
        data={
            "ok": True,
            "date": trade_date,
            "symbol": code_filter,
            "rows": records,
            "total": total if not code_filter else len(records),
            "truncated": truncated,
        },
        summary=summary,
        source="akshare.lhb.sina",
        data_asof=_now(),
        granularity="daily",
    )


class MarketSentimentPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="market_sentiment",
        version="1.0.0",
        category="news",
        description="舆情热度（本地知识库统计）/ 龙虎榜（新浪）",
        env_keys=[],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_sentiment",
                description="查询个股本地舆情统计（knowledge_items，确定性词表极性，不调 LLM）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string", "description": "股票代码"},
                        "days": {"type": "integer", "default": 7, "description": "回溯天数"},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="query_lhb",
                description="查询新浪龙虎榜（stock_lhb_detail_daily_sina）；symbol 可选。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string", "description": "可选，过滤单票"},
                        "date": {
                            "type": "string",
                            "description": "交易日 YYYYMMDD，默认今天",
                        },
                    },
                    "required": [],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "query_sentiment": query_sentiment,
            "query_lhb": query_lhb,
        }

    def healthcheck(self) -> bool:
        from server.config import get_settings

        if not (get_settings().database_url or "").strip():
            return False
        try:
            from server.storage.models import KnowledgeItem  # noqa: F401

            return _run_async(_knowledge_count) > 0
        except Exception:  # noqa: BLE001
            return False

    def freshness(self) -> FreshnessReport:
        try:
            latest = _run_async(_max_news_ingested_at)
        except Exception as exc:  # noqa: BLE001
            return FreshnessReport(
                source="plugin.market_sentiment",
                category="news",
                status="down",
                detail=f"knowledge_items 探测失败：{exc}",
            )

        if latest is None:
            return FreshnessReport(
                source="plugin.market_sentiment",
                category="news",
                status="down",
                detail="knowledge_items 无数据",
            )

        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=timezone.utc)
        age_h = (_now() - latest).total_seconds() / 3600.0
        status = "fresh" if age_h < 24 else "stale"
        return FreshnessReport(
            source="plugin.market_sentiment",
            category="news",
            last_success_at=latest,
            last_data_asof=latest,
            status=status,
            detail=f"最新新闻/公告入库 {latest.isoformat()}",
        )
