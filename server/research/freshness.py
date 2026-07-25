"""Data freshness helpers for research + chat warnings (plan §7.4)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select

from server.config import get_settings
from server.storage.db import get_session_factory
from server.storage.models import DataSourceStatus, KnowledgeItem

CATEGORY_LABELS = {
    "quote": "行情",
    "news": "资讯",
    "announcement": "公告",
    "fundamental": "基本面",
    "dataset": "数据集",
    "compute": "研究数据",
}

# Knowledge source_type aliases per freshness category
_KNOWLEDGE_TYPES: dict[str, list[str]] = {
    "quote": ["quote", "market", "kline", "price"],
    "news": ["news", "资讯"],
    "announcement": ["announcement", "公告", "notice"],
    "fundamental": ["fundamental", "financial", "finance", "基本面"],
}


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_iso(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return _aware(dt)
    except ValueError:
        return None


async def list_source_status() -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(DataSourceStatus))).scalars().all()
    now = datetime.now(timezone.utc)
    settings = get_settings()
    items: list[dict[str, Any]] = []
    any_stale = False
    for r in rows:
        asof = _aware(r.last_data_asof)
        age = (now - asof).total_seconds() / 60.0 if asof else None
        trading_day = r.category in ("dataset", "compute")
        thr = r.threshold_min or (
            0
            if trading_day
            else (
                settings.freshness_quote_min
                if r.category in ("quote", "fundamental")
                else settings.freshness_news_min
            )
        )
        status = r.status
        # Dataset / qlib integrity is gap-based, not wall-clock age
        if not trading_day and age is not None and age > thr:
            status = "stale" if status != "down" else status
        if status in ("stale", "down"):
            any_stale = True
        remaining = round(thr - age, 1) if age is not None else None
        detail = dict(r.detail or {})
        items.append(
            {
                "source": r.source,
                "category": r.category,
                "last_success_at": r.last_success_at.isoformat() if r.last_success_at else None,
                "last_data_asof": asof.isoformat() if asof else None,
                "threshold_min": thr,
                "status": status,
                "age_minutes": round(age, 1) if age is not None else None,
                "minutes_to_threshold": remaining,
                "detail": detail,
                "history": _history_window(detail, now),
                "gap_history": list(detail.get("gap_history") or [])[-20:]
                if r.category == "dataset"
                else [],
                "last_reconcile": detail.get("last_reconcile") if r.category == "dataset" else None,
            }
        )
    return {
        "items": items,
        "any_stale": any_stale,
        "updated_at": now.isoformat(),
        "warning": "数据可能过期" if any_stale else None,
    }


def _history_window(detail: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    raw = detail.get("history") or []
    if not isinstance(raw, list):
        return []
    cutoff = now - timedelta(hours=24)
    out: list[dict[str, Any]] = []
    for h in raw:
        if not isinstance(h, dict):
            continue
        at = _parse_iso(h.get("at"))
        if at is None or at < cutoff:
            continue
        out.append(h)
    return out[-48:]


async def category_detail(category: str) -> dict[str, Any] | None:
    cat = (category or "").strip().lower()
    if cat not in CATEGORY_LABELS:
        return None
    data = await list_source_status()
    sources = [it for it in data["items"] if it.get("category") == cat]
    any_stale = any(s.get("status") in ("stale", "down") for s in sources)
    knowledge = await _recent_knowledge(cat, limit=12) if cat not in ("dataset", "compute") else []
    tips: list[str] = []
    if cat in ("dataset", "compute"):
        if any_stale or not sources:
            tips = [
                "启动时会自动全区间核对交易日历 vs stock_daily / qlib calendars。",
                "qlib 落后 ≥1 个交易日为 stale；落后 >3 个交易日为 down（Dashboard 告警）。",
                "缺口超过 ALPHAFLOW_RECONCILE_MAX_DAYS 时只补最近 N 天；其余请手动回填。",
                "stock_daily：uv run --no-sync python scripts/backfill_stock_daily.py --start YYYY-MM-DD --end YYYY-MM-DD",
                "qlib：uv run --no-sync python scripts/qlib_data_build.py --full",
                "也可在「任务」页手动执行「数据完整性对账」或等待 18:35 增量 job。",
            ]
    elif any_stale or not sources:
        tips = [
            "检查对应插件配置与依赖（插件页 → 健康检查 / 缺失环境变量）。",
            "在「任务」页手动执行「数据新鲜度巡检」job，刷新 data_source_status。",
            "确认上游数据源网络可达；行情类源在非交易时段可能显示滞后。",
        ]
    return {
        "category": cat,
        "label": CATEGORY_LABELS[cat],
        "any_stale": any_stale,
        "sources": sources,
        "knowledge": knowledge,
        "tips": tips,
        "updated_at": data["updated_at"],
    }


async def _recent_knowledge(category: str, *, limit: int = 12) -> list[dict[str, Any]]:
    types = _KNOWLEDGE_TYPES.get(category) or [category]
    factory = get_session_factory()
    async with factory() as db:
        conds = [KnowledgeItem.source_type == t for t in types]
        stmt = (
            select(KnowledgeItem)
            .where(
                KnowledgeItem.status == "active",
                or_(*conds, KnowledgeItem.source_type == category),
            )
            .order_by(KnowledgeItem.ingested_at.desc())
            .limit(limit)
        )
        rows = (await db.execute(stmt)).scalars().all()
    return [
        {
            "id": r.id,
            "title": r.title or r.source,
            "source": r.source,
            "source_type": r.source_type,
            "data_asof": r.data_asof.isoformat() if r.data_asof else None,
            "ingested_at": r.ingested_at.isoformat() if r.ingested_at else None,
            "symbols": list(r.symbols or []),
        }
        for r in rows
    ]


async def is_data_stale() -> bool:
    data = await list_source_status()
    return bool(data.get("any_stale"))


def append_status_history(
    detail: dict[str, Any] | None,
    *,
    now: datetime,
    status: str,
    last_success_at: datetime | None,
    last_data_asof: datetime | None,
    note: str | None = None,
) -> dict[str, Any]:
    """Append a 24h rolling status snapshot into detail.history."""
    base = dict(detail or {})
    if note is not None:
        base["note"] = note
    hist = list(base.get("history") or [])
    hist.append(
        {
            "at": now.isoformat(),
            "status": status,
            "last_success_at": last_success_at.isoformat() if last_success_at else None,
            "last_data_asof": last_data_asof.isoformat() if last_data_asof else None,
        }
    )
    cutoff = now - timedelta(hours=24)
    kept: list[dict[str, Any]] = []
    for h in hist:
        if not isinstance(h, dict):
            continue
        at = _parse_iso(h.get("at"))
        if at is None or at < cutoff:
            continue
        kept.append(h)
    base["history"] = kept[-48:]
    return base
