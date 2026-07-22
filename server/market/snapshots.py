"""Full A-share snapshot ingest + query (行情中心)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, or_, select

from server.storage.db import get_session_factory
from server.storage.models import StockSnapshot

logger = logging.getLogger("alphaflow.market.snapshots")

SOURCE = "akshare.spot_em"
SNAPSHOT_TTL_S = 60.0

# In-process guard to avoid stampedes
_refresh_lock_until = 0.0
_last_refresh_mono = 0.0

SORTABLE = {
    "symbol",
    "name",
    "latest",
    "change_pct",
    "volume",
    "turnover",
    "turnover_rate",
    "volume_ratio",
    "pe",
    "pb",
    "total_market_cap",
    "circ_market_cap",
    "industry",
    "snapshot_time",
}


def _row_float(row: Any, *keys: str) -> float | None:
    import pandas as pd

    for k in keys:
        try:
            if hasattr(row, "index") and k not in row.index:
                continue
            v = row[k]
            if v is None or (isinstance(v, float) and pd.isna(v)):
                continue
            return float(v)
        except (TypeError, ValueError, KeyError):
            continue
    return None


def _fetch_board_rows() -> tuple[list[dict[str, Any]], datetime]:
    """Pull ak.stock_zh_a_spot_em once; return row dicts + snapshot_time."""
    from server.plugins.akshare_bridge import (
        _get_spot_board,
        is_cn_a_session,
        last_session_close_asof,
        _now,
    )

    df = _get_spot_board()
    asof = _now() if is_cn_a_session() else last_session_close_asof()
    if asof.tzinfo is None:
        asof = asof.replace(tzinfo=timezone.utc)

    code_col = "代码" if "代码" in df.columns else df.columns[0]
    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        try:
            code = str(row[code_col]).zfill(6)
        except Exception:  # noqa: BLE001
            continue
        if not code.isdigit() or len(code) != 6:
            continue
        name = str(row["名称"]) if "名称" in getattr(row, "index", []) else code
        industry = ""
        for ik in ("所属行业", "行业"):
            if hasattr(row, "index") and ik in row.index:
                val = row[ik]
                if val is not None and str(val) not in ("nan", "None"):
                    industry = str(val).strip()[:64]
                break
        rows.append(
            {
                "symbol": code,
                "name": name[:64],
                "latest": _row_float(row, "最新价", "现价"),
                "change_pct": _row_float(row, "涨跌幅"),
                "volume": _row_float(row, "成交量"),
                "turnover": _row_float(row, "成交额"),
                "turnover_rate": _row_float(row, "换手率"),
                "volume_ratio": _row_float(row, "量比"),
                "pe": _row_float(row, "市盈率-动态", "市盈率"),
                "pb": _row_float(row, "市净率"),
                "total_market_cap": _row_float(row, "总市值"),
                "circ_market_cap": _row_float(row, "流通市值"),
                "industry": industry,
                "snapshot_time": asof,
                "source": SOURCE,
            }
        )
    return rows, asof


async def refresh_snapshots(*, force: bool = False) -> dict[str, Any]:
    """Replace stock_snapshots with a fresh board. Safe to call frequently."""
    global _refresh_lock_until, _last_refresh_mono

    now_m = time.monotonic()
    if not force and now_m < _refresh_lock_until:
        meta = await get_snapshot_meta()
        return {"ok": True, "skipped": "in_flight", **meta}
    if not force and (_last_refresh_mono and now_m - _last_refresh_mono < SNAPSHOT_TTL_S):
        meta = await get_snapshot_meta()
        return {"ok": True, "skipped": "ttl", **meta}

    _refresh_lock_until = now_m + 90.0
    try:
        import asyncio

        rows, asof = await asyncio.to_thread(_fetch_board_rows)
        if not rows:
            return {"ok": False, "error": "empty board", "count": 0}

        factory = get_session_factory()
        async with factory() as db:
            await db.execute(delete(StockSnapshot))
            db.add_all([StockSnapshot(**r) for r in rows])
            await db.commit()

        _last_refresh_mono = time.monotonic()
        from server.plugins.akshare_bridge import is_cn_a_session

        return {
            "ok": True,
            "count": len(rows),
            "snapshot_time": asof.isoformat(),
            "source": SOURCE,
            "session_active": is_cn_a_session(),
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("snapshot refresh failed")
        return {"ok": False, "error": str(exc), "count": 0}
    finally:
        _refresh_lock_until = 0.0


async def get_snapshot_meta() -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        count = (
            await db.execute(select(func.count()).select_from(StockSnapshot))
        ).scalar_one()
        ts = (
            await db.execute(select(func.max(StockSnapshot.snapshot_time)))
        ).scalar_one_or_none()
        source = (
            await db.execute(select(StockSnapshot.source).limit(1))
        ).scalar_one_or_none()
    from server.plugins.akshare_bridge import is_cn_a_session

    session_active = is_cn_a_session()
    return {
        "count": int(count or 0),
        "snapshot_time": ts.isoformat() if ts else None,
        "source": source or SOURCE,
        "session_active": session_active,
        "data_label": "交易时段实时" if session_active else "最近收盘数据",
    }


async def ensure_fresh(*, max_age_s: float = SNAPSHOT_TTL_S) -> dict[str, Any]:
    """Lazy-load / TTL refresh: during session refresh if stale; off-hours keep last close."""
    from server.plugins.akshare_bridge import is_cn_a_session

    meta = await get_snapshot_meta()
    if meta["count"] == 0:
        return await refresh_snapshots(force=True)

    if not is_cn_a_session():
        # Non-trading: keep last close, do not hammer Eastmoney
        return {"ok": True, "skipped": "off_hours", **meta}

    age = None
    if meta.get("snapshot_time"):
        try:
            ts = datetime.fromisoformat(str(meta["snapshot_time"]).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - ts).total_seconds()
        except ValueError:
            age = None
    if age is None or age > max_age_s:
        return await refresh_snapshots(force=False)
    return {"ok": True, "skipped": "fresh", **meta}


def _cap_to_yuan(v: float | None) -> float | None:
    """Accept 亿元 (<1e6) or 元 (>=1e6) for market-cap filters."""
    if v is None:
        return None
    if abs(v) < 1e6:
        return v * 1e8
    return v


async def list_stocks(
    *,
    keyword: str | None = None,
    industry: str | None = None,
    change_pct_min: float | None = None,
    change_pct_max: float | None = None,
    turnover_rate_min: float | None = None,
    turnover_rate_max: float | None = None,
    market_cap_min: float | None = None,
    market_cap_max: float | None = None,
    pe_min: float | None = None,
    pe_max: float | None = None,
    pb_min: float | None = None,
    pb_max: float | None = None,
    volume_ratio_min: float | None = None,
    volume_ratio_max: float | None = None,
    sort: str = "change_pct",
    order: str = "desc",
    page: int = 1,
    size: int = 100,
) -> dict[str, Any]:
    await ensure_fresh()
    sort_col = sort if sort in SORTABLE else "change_pct"
    desc = (order or "desc").lower() != "asc"
    page = max(1, page)
    size = max(1, min(size, 500))

    col = getattr(StockSnapshot, sort_col)
    factory = get_session_factory()
    async with factory() as db:
        stmt = select(StockSnapshot)
        count_stmt = select(func.count()).select_from(StockSnapshot)

        def _apply(s):  # noqa: ANN001
            if keyword:
                kw = f"%{keyword.strip()}%"
                s = s.where(
                    or_(StockSnapshot.symbol.ilike(kw), StockSnapshot.name.ilike(kw))
                )
            if industry:
                s = s.where(StockSnapshot.industry == industry.strip())
            if change_pct_min is not None:
                s = s.where(StockSnapshot.change_pct >= change_pct_min)
            if change_pct_max is not None:
                s = s.where(StockSnapshot.change_pct <= change_pct_max)
            if turnover_rate_min is not None:
                s = s.where(StockSnapshot.turnover_rate >= turnover_rate_min)
            if turnover_rate_max is not None:
                s = s.where(StockSnapshot.turnover_rate <= turnover_rate_max)
            cap_min = _cap_to_yuan(market_cap_min)
            cap_max = _cap_to_yuan(market_cap_max)
            if cap_min is not None:
                s = s.where(StockSnapshot.total_market_cap >= cap_min)
            if cap_max is not None:
                s = s.where(StockSnapshot.total_market_cap <= cap_max)
            if pe_min is not None:
                s = s.where(StockSnapshot.pe >= pe_min)
            if pe_max is not None:
                s = s.where(StockSnapshot.pe <= pe_max)
            if pb_min is not None:
                s = s.where(StockSnapshot.pb >= pb_min)
            if pb_max is not None:
                s = s.where(StockSnapshot.pb <= pb_max)
            if volume_ratio_min is not None:
                s = s.where(StockSnapshot.volume_ratio >= volume_ratio_min)
            if volume_ratio_max is not None:
                s = s.where(StockSnapshot.volume_ratio <= volume_ratio_max)
            return s

        stmt = _apply(stmt)
        count_stmt = _apply(count_stmt)
        total = int((await db.execute(count_stmt)).scalar_one() or 0)
        stmt = stmt.order_by(col.desc().nullslast() if desc else col.asc().nullslast())
        stmt = stmt.offset((page - 1) * size).limit(size)
        rows = (await db.execute(stmt)).scalars().all()

    meta = await get_snapshot_meta()
    return {
        "items": [snapshot_to_dict(r) for r in rows],
        "total": total,
        "page": page,
        "size": size,
        "sort": sort_col,
        "order": "desc" if desc else "asc",
        "snapshot_time": meta.get("snapshot_time"),
        "source": meta.get("source"),
        "session_active": meta.get("session_active"),
        "data_label": meta.get("data_label"),
    }


def snapshot_to_dict(r: StockSnapshot) -> dict[str, Any]:
    return {
        "symbol": r.symbol,
        "name": r.name,
        "latest": r.latest,
        "change_pct": r.change_pct,
        "volume": r.volume,
        "turnover": r.turnover,
        "turnover_rate": r.turnover_rate,
        "volume_ratio": r.volume_ratio,
        "pe": r.pe,
        "pb": r.pb,
        "total_market_cap": r.total_market_cap,
        "circ_market_cap": r.circ_market_cap,
        "industry": r.industry,
        "snapshot_time": r.snapshot_time.isoformat() if r.snapshot_time else None,
        "source": r.source,
        # Convenience for UI chips (亿元)
        "total_market_cap_yi": round(r.total_market_cap / 1e8, 2)
        if r.total_market_cap is not None
        else None,
    }


async def get_snapshot(symbol: str) -> dict[str, Any] | None:
    """Single-symbol lookup from stock_snapshots (no refresh stampede)."""
    code = "".join(c for c in (symbol or "") if c.isdigit())
    if len(code) >= 6:
        code = code[-6:].zfill(6)
    else:
        code = (symbol or "").strip().upper()
    if not code:
        return None
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(select(StockSnapshot).where(StockSnapshot.symbol == code))
        ).scalar_one_or_none()
        return snapshot_to_dict(row) if row else None


async def list_industries() -> dict[str, Any]:
    await ensure_fresh()
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockSnapshot.industry, func.count())
                .where(StockSnapshot.industry != "")
                .group_by(StockSnapshot.industry)
                .order_by(func.count().desc())
            )
        ).all()
    meta = await get_snapshot_meta()
    return {
        "items": [{"industry": ind, "count": int(c)} for ind, c in rows if ind],
        "snapshot_time": meta.get("snapshot_time"),
        "source": meta.get("source"),
    }


async def screen_async(filters: dict[str, Any], *, top_n: int = 20) -> dict[str, Any]:
    """Filter latest snapshot; used by screen_stocks tool + API."""
    top_n = max(1, min(int(top_n or 20), 50))
    result = await list_stocks(
        keyword=filters.get("keyword"),
        industry=filters.get("industry"),
        change_pct_min=filters.get("change_pct_min"),
        change_pct_max=filters.get("change_pct_max"),
        turnover_rate_min=filters.get("turnover_rate_min"),
        turnover_rate_max=filters.get("turnover_rate_max"),
        market_cap_min=filters.get("market_cap_min"),
        market_cap_max=filters.get("market_cap_max"),
        pe_min=filters.get("pe_min"),
        pe_max=filters.get("pe_max"),
        pb_min=filters.get("pb_min"),
        pb_max=filters.get("pb_max"),
        volume_ratio_min=filters.get("volume_ratio_min"),
        volume_ratio_max=filters.get("volume_ratio_max"),
        sort=str(filters.get("sort") or "change_pct"),
        order=str(filters.get("order") or "desc"),
        page=1,
        size=top_n,
    )
    items = result["items"]
    rules = _describe_rules(filters)
    for it in items:
        it["matched_rules"] = rules
    return {
        "items": items,
        "hit_count": result["total"],
        "returned": len(items),
        "filters": filters,
        "matched_rules": rules,
        "snapshot_time": result.get("snapshot_time"),
        "source": result.get("source"),
        "session_active": result.get("session_active"),
        "data_label": result.get("data_label"),
    }


def _describe_rules(filters: dict[str, Any]) -> list[str]:
    rules: list[str] = []
    if filters.get("industry"):
        rules.append(f"行业={filters['industry']}")
    if filters.get("change_pct_min") is not None:
        rules.append(f"涨跌幅≥{filters['change_pct_min']}%")
    if filters.get("change_pct_max") is not None:
        rules.append(f"涨跌幅≤{filters['change_pct_max']}%")
    if filters.get("turnover_rate_min") is not None:
        rules.append(f"换手率≥{filters['turnover_rate_min']}%")
    if filters.get("turnover_rate_max") is not None:
        rules.append(f"换手率≤{filters['turnover_rate_max']}%")
    if filters.get("market_cap_max") is not None:
        v = float(filters["market_cap_max"])
        yi = v if abs(v) < 1e6 else v / 1e8
        rules.append(f"总市值≤{yi:g}亿")
    if filters.get("market_cap_min") is not None:
        v = float(filters["market_cap_min"])
        yi = v if abs(v) < 1e6 else v / 1e8
        rules.append(f"总市值≥{yi:g}亿")
    if filters.get("pe_max") is not None:
        rules.append(f"PE≤{filters['pe_max']}")
    if filters.get("pe_min") is not None:
        rules.append(f"PE≥{filters['pe_min']}")
    if filters.get("pb_max") is not None:
        rules.append(f"PB≤{filters['pb_max']}")
    if filters.get("pb_min") is not None:
        rules.append(f"PB≥{filters['pb_min']}")
    if filters.get("volume_ratio_min") is not None:
        rules.append(f"量比≥{filters['volume_ratio_min']}")
    if filters.get("keyword"):
        rules.append(f"关键词={filters['keyword']}")
    return rules or ["无附加过滤（全市场排序截取）"]
