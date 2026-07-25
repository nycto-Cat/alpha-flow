"""Sync stock screen — uses psycopg engine (never asyncio.run + shared asyncpg)."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import func, select

from server.market.source_capabilities import capabilities_for, strip_unsupported_filters
from server.market.snapshots import (
    SORTABLE,
    SOURCE,
    SOURCE_CLOSE,
    _apply_board_filters,
    _describe_rules,
    _parse_as_of,
    daily_to_dict,
    snapshot_to_dict,
)
from server.storage.db_sync import sync_session
from server.storage.models import StockDaily, StockSnapshot

_VAL_KEYS = (
    "pe_min",
    "pe_max",
    "pb_min",
    "pb_max",
    "market_cap_min",
    "market_cap_max",
    "volume_ratio_min",
    "volume_ratio_max",
)

_VAL_FIELD = {
    "pe_min": "pe",
    "pe_max": "pe",
    "pb_min": "pb",
    "pb_max": "pb",
    "market_cap_min": "total_market_cap",
    "market_cap_max": "total_market_cap",
    "volume_ratio_min": "volume_ratio",
    "volume_ratio_max": "volume_ratio",
}

_VAL_LABEL = {
    "pe": "市盈率(PE)",
    "pb": "市净率(PB)",
    "total_market_cap": "总市值",
    "volume_ratio": "量比",
}


def _snapshot_meta_sync() -> dict[str, Any]:
    with sync_session() as db:
        count = db.execute(select(func.count()).select_from(StockSnapshot)).scalar_one()
        ts = db.execute(select(func.max(StockSnapshot.snapshot_time))).scalar_one_or_none()
        source = db.execute(select(StockSnapshot.source).limit(1)).scalar_one_or_none()
    from server.plugins.akshare_bridge import is_cn_a_session

    src = source or SOURCE
    session_active = is_cn_a_session()
    return {
        "count": int(count or 0),
        "snapshot_time": ts.isoformat() if ts else None,
        "source": src,
        "session_active": session_active,
        "data_label": "交易时段实时" if session_active else "最近收盘数据",
        "capabilities": capabilities_for(src),
    }


def _pe_coverage_sync(trade_date: date) -> float:
    with sync_session() as db:
        total_n = int(
            db.execute(
                select(func.count()).select_from(StockDaily).where(StockDaily.trade_date == trade_date)
            ).scalar_one()
            or 0
        )
        pe_n = int(
            db.execute(
                select(func.count())
                .select_from(StockDaily)
                .where(StockDaily.trade_date == trade_date, StockDaily.pe.is_not(None))
            ).scalar_one()
            or 0
        )
    return (pe_n / total_n) if total_n else 0.0


def _list_snapshot_sync(
    *,
    keyword: str | None,
    industry: str | None,
    change_pct_min: float | None,
    change_pct_max: float | None,
    turnover_rate_min: float | None,
    turnover_rate_max: float | None,
    market_cap_min: float | None,
    market_cap_max: float | None,
    pe_min: float | None,
    pe_max: float | None,
    pb_min: float | None,
    pb_max: float | None,
    volume_ratio_min: float | None,
    volume_ratio_max: float | None,
    sort: str,
    order: str,
    size: int,
    meta: dict[str, Any],
) -> dict[str, Any]:
    sort_col = sort if sort in SORTABLE and sort != "close" else "change_pct"
    if sort_col == "close":
        sort_col = "latest"
    desc = (order or "desc").lower() != "asc"
    size = max(1, min(size, 500))
    col = getattr(StockSnapshot, sort_col)

    with sync_session() as db:
        stmt = select(StockSnapshot)
        count_stmt = select(func.count()).select_from(StockSnapshot)

        def _apply(s):  # noqa: ANN001
            return _apply_board_filters(
                s,
                Model=StockSnapshot,
                keyword=keyword,
                industry=industry,
                change_pct_min=change_pct_min,
                change_pct_max=change_pct_max,
                turnover_rate_min=turnover_rate_min,
                turnover_rate_max=turnover_rate_max,
                market_cap_min=market_cap_min,
                market_cap_max=market_cap_max,
                pe_min=pe_min,
                pe_max=pe_max,
                pb_min=pb_min,
                pb_max=pb_max,
                volume_ratio_min=volume_ratio_min,
                volume_ratio_max=volume_ratio_max,
                symbol_filter=None,
            )

        stmt = _apply(stmt)
        count_stmt = _apply(count_stmt)
        total = int(db.execute(count_stmt).scalar_one() or 0)
        stmt = stmt.order_by(col.desc().nullslast() if desc else col.asc().nullslast())
        stmt = stmt.limit(size)
        rows = db.execute(stmt).scalars().all()

    return {
        "items": [snapshot_to_dict(r) for r in rows],
        "total": total,
        "snapshot_time": meta.get("snapshot_time"),
        "source": meta.get("source"),
        "session_active": meta.get("session_active"),
        "data_label": meta.get("data_label"),
        "view_mode": "live",
        "as_of": None,
        "capabilities": meta.get("capabilities"),
        "field_notes": [],
        "filters_ignored": [],
    }


def _list_daily_sync(
    *,
    trade_date: date,
    keyword: str | None,
    industry: str | None,
    change_pct_min: float | None,
    change_pct_max: float | None,
    turnover_rate_min: float | None,
    turnover_rate_max: float | None,
    market_cap_min: float | None,
    market_cap_max: float | None,
    pe_min: float | None,
    pe_max: float | None,
    pb_min: float | None,
    pb_max: float | None,
    volume_ratio_min: float | None,
    volume_ratio_max: float | None,
    sort: str,
    order: str,
    size: int,
) -> dict[str, Any]:
    sort_col = sort if sort in SORTABLE else "change_pct"
    if sort_col == "latest":
        sort_col = "close"
    if sort_col == "snapshot_time":
        sort_col = "trade_date"
    if not hasattr(StockDaily, sort_col):
        sort_col = "change_pct"
    desc = (order or "desc").lower() != "asc"
    size = max(1, min(size, 500))
    col = getattr(StockDaily, sort_col)

    with sync_session() as db:
        base = StockDaily.trade_date == trade_date
        stmt = select(StockDaily).where(base)
        count_stmt = select(func.count()).select_from(StockDaily).where(base)

        def _apply(s):  # noqa: ANN001
            return _apply_board_filters(
                s,
                Model=StockDaily,
                keyword=keyword,
                industry=industry,
                change_pct_min=change_pct_min,
                change_pct_max=change_pct_max,
                turnover_rate_min=turnover_rate_min,
                turnover_rate_max=turnover_rate_max,
                market_cap_min=market_cap_min,
                market_cap_max=market_cap_max,
                pe_min=pe_min,
                pe_max=pe_max,
                pb_min=pb_min,
                pb_max=pb_max,
                volume_ratio_min=volume_ratio_min,
                volume_ratio_max=volume_ratio_max,
                symbol_filter=None,
            )

        stmt = _apply(stmt)
        count_stmt = _apply(count_stmt)
        total = int(db.execute(count_stmt).scalar_one() or 0)
        stmt = stmt.order_by(col.desc().nullslast() if desc else col.asc().nullslast())
        stmt = stmt.limit(size)
        rows = db.execute(stmt).scalars().all()

    items = [daily_to_dict(r) for r in rows]
    sources = {str(it.get("source") or "") for it in items if it.get("source")}
    primary_source = next(iter(sources), SOURCE_CLOSE)
    pe_cov = sum(1 for it in items if it.get("pe") is not None) / len(items) if items else 0.0
    val_note = None
    if items and pe_cov < 0.05:
        val_note = "该日无估值数据（PE/PB/市值为历史回填空缺；价格类字段可用）"
    caps = capabilities_for(
        primary_source,
        pe_coverage=pe_cov,
        mcap_coverage=pe_cov,
        pb_coverage=pe_cov,
        turnover_coverage=(
            sum(1 for it in items if it.get("turnover_rate") is not None) / len(items)
            if items
            else 0.0
        ),
        industry_coverage=(
            sum(1 for it in items if it.get("industry")) / len(items) if items else 0.0
        ),
    )
    if val_note:
        caps = {
            **caps,
            "banner": val_note,
            "unsupported_fields": list(
                dict.fromkeys(
                    list(caps.get("unsupported_fields") or [])
                    + ["pe", "pb", "total_market_cap", "circ_market_cap", "volume_ratio"]
                )
            ),
            "unsupported_labels": list(
                dict.fromkeys(
                    list(caps.get("unsupported_labels") or [])
                    + ["市盈率(PE)", "市净率(PB)", "总市值", "流通市值", "量比"]
                )
            ),
            "valuation_unavailable": True,
        }
    return {
        "items": items,
        "total": total,
        "snapshot_time": f"{trade_date.isoformat()}T15:00:00+08:00",
        "source": primary_source,
        "session_active": False,
        "data_label": f"{trade_date.isoformat()} 收盘",
        "view_mode": "eod",
        "as_of": trade_date.isoformat(),
        "capabilities": caps,
        "field_notes": [val_note] if val_note else [],
        "filters_ignored": [],
    }


def screen_sync(filters: dict[str, Any], *, top_n: int = 20) -> dict[str, Any]:
    """Filter latest snapshot or stock_daily (as_of) via sync SQLAlchemy/psycopg.

    Safe to call from tool handlers on the uvicorn loop thread — does not touch
    the process-global asyncpg engine.
    """
    top_n = max(1, min(int(top_n or 20), 50))
    meta_peek = _snapshot_meta_sync() if not filters.get("as_of") else None
    source_hint = str((meta_peek or {}).get("source") or "")
    valuation_note: str | None = None

    if filters.get("as_of"):
        effective = dict(filters)
        ignored: list[dict[str, str]] = []
        td = _parse_as_of(filters.get("as_of"))
        pe_cov = _pe_coverage_sync(td) if td is not None else 1.0
        if pe_cov < 0.05:
            valuation_note = "该日无估值数据"
            for key in _VAL_KEYS:
                if effective.get(key) is None or effective.get(key) == "":
                    continue
                field = _VAL_FIELD.get(key, key)
                ignored.append(
                    {
                        "key": key,
                        "field": field,
                        "label": _VAL_LABEL.get(field, key),
                        "reason": "该日无估值数据",
                    }
                )
                effective.pop(key, None)
    else:
        effective, ignored = strip_unsupported_filters(
            dict(filters),
            source=source_hint,
            capabilities=meta_peek.get("capabilities")
            if isinstance((meta_peek or {}).get("capabilities"), dict)
            else None,
        )

    td = _parse_as_of(filters.get("as_of"))
    list_kwargs = dict(
        keyword=effective.get("keyword"),
        industry=effective.get("industry"),
        change_pct_min=effective.get("change_pct_min"),
        change_pct_max=effective.get("change_pct_max"),
        turnover_rate_min=effective.get("turnover_rate_min"),
        turnover_rate_max=effective.get("turnover_rate_max"),
        market_cap_min=effective.get("market_cap_min"),
        market_cap_max=effective.get("market_cap_max"),
        pe_min=effective.get("pe_min"),
        pe_max=effective.get("pe_max"),
        pb_min=effective.get("pb_min"),
        pb_max=effective.get("pb_max"),
        volume_ratio_min=effective.get("volume_ratio_min"),
        volume_ratio_max=effective.get("volume_ratio_max"),
        sort=str(effective.get("sort") or "change_pct"),
        order=str(effective.get("order") or "desc"),
        size=top_n,
    )
    if td is not None:
        result = _list_daily_sync(trade_date=td, **list_kwargs)
    else:
        result = _list_snapshot_sync(meta=meta_peek or _snapshot_meta_sync(), **list_kwargs)

    ignored = result.get("filters_ignored") or ignored
    source = str(result.get("source") or source_hint)
    items = result["items"]
    rules = _describe_rules(effective)
    ignored_labels = [i.get("label") or i.get("key") for i in ignored]
    for it in items:
        it["matched_rules"] = rules
        if ignored_labels:
            it["filters_ignored"] = ignored
    degraded = None
    if ignored_labels:
        if valuation_note:
            degraded = f"{valuation_note}：{('、'.join(str(x) for x in ignored_labels))} 条件已忽略"
        else:
            degraded = f"因数据源降级未生效：{('、'.join(str(x) for x in ignored_labels))}"
    return {
        "items": items,
        "hit_count": result["total"],
        "returned": len(items),
        "filters": effective,
        "filters_requested": dict(filters),
        "filters_ignored": ignored,
        "matched_rules": rules,
        "snapshot_time": result.get("snapshot_time"),
        "source": source,
        "session_active": result.get("session_active"),
        "data_label": result.get("data_label"),
        "view_mode": result.get("view_mode"),
        "as_of": result.get("as_of"),
        "capabilities": result.get("capabilities")
        or (meta_peek or {}).get("capabilities"),
        "field_notes": result.get("field_notes") or ([valuation_note] if valuation_note else []),
        "degraded_note": degraded,
    }
