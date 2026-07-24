"""Full A-share snapshot ingest + query (行情中心)."""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from server.storage.db import get_session_factory
from server.storage.models import StockDaily, StockSnapshot
from server.market.source_capabilities import (
    capabilities_for,
    strip_unsupported_filters,
)

logger = logging.getLogger("alphaflow.market.snapshots")
sched_log = logging.getLogger("alphaflow.scheduler")

SOURCE = "akshare.spot_em"
SOURCE_CLOSE = "akshare.spot_em.close"
SNAPSHOT_TTL_S = 60.0
CN_TZ = ZoneInfo("Asia/Shanghai")

# In-process guard to avoid stampedes (force skips TTL only — never skips in-flight)
_refresh_in_progress = False
_refresh_lock_until = 0.0
_last_refresh_mono = 0.0
_last_success_at: str | None = None
_last_success_source: str | None = None
# Last failed refresh (API / ensure_fresh / job) — surfaces when table is empty
_last_refresh_error: str | None = None
_last_refresh_error_at: str | None = None
_refresh_bg_task: Any = None
_SNAPSHOT_JOB_ID = "builtin_stock_snapshot_refresh"
_CLOSE_SNAPSHOT_JOB_ID = "builtin_close_snapshot"


def _remember_refresh_error(message: str) -> None:
    global _last_refresh_error, _last_refresh_error_at
    text = (message or "").strip() or "unknown refresh error"
    _last_refresh_error = text
    _last_refresh_error_at = datetime.now(timezone.utc).isoformat()


def _clear_refresh_error() -> None:
    global _last_refresh_error, _last_refresh_error_at
    _last_refresh_error = None
    _last_refresh_error_at = None


def is_refresh_in_progress() -> bool:
    task_running = _refresh_bg_task is not None and not getattr(_refresh_bg_task, "done", lambda: True)()
    return bool(_refresh_in_progress or task_running)


def get_refresh_status() -> dict[str, Any]:
    """Public status for GET /api/stocks/refresh-status."""
    from server.plugins.akshare_bridge import spot_board_source, spot_failover_status

    busy = is_refresh_in_progress()
    status = "refreshing" if busy else "idle"
    return {
        "status": status,
        "in_progress": busy,
        "last_error": _last_refresh_error,
        "last_error_at": _last_refresh_error_at,
        "last_success_at": _last_success_at,
        "source": _last_success_source or spot_board_source() or SOURCE,
        "failover": spot_failover_status(),
    }

SORTABLE = {
    "symbol",
    "name",
    "latest",
    "close",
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
    """Pull full A board via failover chain; return row dicts + snapshot_time."""
    from server.plugins.akshare_bridge import (
        _get_spot_board,
        clear_spot_board_cache,
        is_cn_a_session,
        last_session_close_asof,
        _now,
        spot_board_source,
    )
    from server.market.industry_map import remember_industries
    from server.market.source_capabilities import classify_source
    from server.market.snapshot_enrich import clear_computed_pb
    from server.market.spot_tencent import remember_universe_codes

    clear_spot_board_cache()
    df = _get_spot_board()
    asof = _now() if is_cn_a_session() else last_session_close_asof()
    if asof.tzinfo is None:
        asof = asof.replace(tzinfo=timezone.utc)

    code_col = "代码" if "代码" in df.columns else df.columns[0]
    board_source = spot_board_source() or SOURCE
    kind = classify_source(board_source)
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
                "source": board_source,
            }
        )

    remember_universe_codes([r["symbol"] for r in rows])
    if kind == "em":
        remember_industries(rows, persist=True)
        clear_computed_pb()
    # EM spot now includes 所属行业; TX/Sina (and any EM gaps) fill from cached map
    missing_ind = sum(1 for r in rows if not (r.get("industry") or "").strip())
    if missing_ind:
        from server.market.industry_map import ensure_industry_map, apply_industry_map

        ensure_industry_map()
        filled = apply_industry_map(rows)
        if filled:
            logger.info(
                "industry map filled %d/%d rows for source=%s",
                filled,
                missing_ind,
                board_source,
            )
            if kind == "em":
                remember_industries(rows, persist=True)

    return rows, asof


async def backfill_snapshot_industries(*, force_map: bool = False) -> dict[str, Any]:
    """Fill empty industry on existing stock_snapshots from EM f100 map (no full refresh)."""
    import asyncio

    from sqlalchemy import update

    from server.market.industry_map import ensure_industry_map
    from server.storage.models import StockSnapshot

    m = await asyncio.to_thread(ensure_industry_map, force=force_map)
    if not m:
        return {"ok": False, "updated": 0, "error": "industry map empty"}

    factory = get_session_factory()
    updated = 0
    async with factory() as db:
        for code, ind in m.items():
            if not code or not ind:
                continue
            res = await db.execute(
                update(StockSnapshot)
                .where(
                    StockSnapshot.symbol == code,
                    (StockSnapshot.industry == "") | (StockSnapshot.industry.is_(None)),
                )
                .values(industry=ind)
            )
            updated += int(res.rowcount or 0)
        await db.commit()
    logger.info("backfill snapshot industries updated=%d map_size=%d", updated, len(m))

    graph_stat: dict[str, Any] = {}
    try:
        from server.memory import graph as kg

        # Sync ALL non-empty industries in DB (not only newly filled)
        graph_stat = await kg.sync_stock_industries_from_db()
        logger.info(
            "graph industry sync after backfill companies=%s industries=%s",
            graph_stat.get("companies"),
            graph_stat.get("industries"),
        )
    except Exception as gexc:  # noqa: BLE001
        logger.warning("graph industry sync after backfill soft-fail: %s", gexc)
        graph_stat = {"ok": False, "error": str(gexc)}

    return {"ok": True, "updated": updated, "map_size": len(m), "graph": graph_stat}


_industry_backfill_task: Any = None


def kick_industry_backfill(*, force_map: bool = False) -> dict[str, Any]:
    """Background fill of empty industry fields (deduped)."""
    import asyncio

    global _industry_backfill_task
    task_running = _industry_backfill_task is not None and not _industry_backfill_task.done()
    if task_running:
        return {"ok": True, "started": False, "in_progress": True}
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return {"ok": False, "started": False, "error": "no running event loop"}

    _industry_backfill_task = loop.create_task(backfill_snapshot_industries(force_map=force_map))
    return {"ok": True, "started": True, "in_progress": True}


def _sched_event(level: str, msg: str, *args: Any) -> None:
    """Log to alphaflow.scheduler and flush; also append-line for Windows multi-process safety."""
    from server.logging_setup import LOG_DIR, setup_logging

    setup_logging()
    text = msg % args if args else msg
    log_fn = getattr(sched_log, level.lower(), sched_log.info)
    log_fn("%s", text)
    for h in list(sched_log.handlers):
        try:
            h.flush()
        except Exception:  # noqa: BLE001
            pass
    try:
        path = LOG_DIR / "scheduler.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} [{level.upper()}] alphaflow.scheduler: {text}\n")
            fh.flush()
    except Exception:  # noqa: BLE001
        pass


async def refresh_snapshots(
    *,
    force: bool = False,
    archive_daily: bool = False,
    trade_date: date | None = None,
) -> dict[str, Any]:
    """Replace stock_snapshots with a fresh board. Optionally archive to stock_daily.

    ``force`` only bypasses TTL — in-flight lock always applies. Concurrent callers
    receive ``{"ok": true, "in_progress": true}`` and never start a second refresh.
    """
    global _refresh_in_progress, _refresh_lock_until, _last_refresh_mono
    global _last_success_at, _last_success_source

    now_m = time.monotonic()
    # In-flight lock applies even when force=True
    if _refresh_in_progress:
        meta = await get_snapshot_meta()
        return {"ok": True, "in_progress": True, "skipped": "in_flight", **meta}
    if not force and (_last_refresh_mono and now_m - _last_refresh_mono < SNAPSHOT_TTL_S):
        meta = await get_snapshot_meta()
        return {"ok": True, "skipped": "ttl", "in_progress": False, **meta}

    # Claim before any await so concurrent coroutines cannot start a second refresh
    _refresh_in_progress = True
    _refresh_lock_until = now_m + 300.0
    t0 = time.monotonic()
    _sched_event(
        "INFO",
        "snapshot refresh start force=%s archive_daily=%s",
        force,
        archive_daily,
    )
    try:
        import asyncio

        rows, asof = await asyncio.to_thread(_fetch_board_rows)
        if not rows:
            msg = "empty board（东方财富全市场行情返回 0 行）"
            _remember_refresh_error(msg)
            _sched_event("ERROR", "snapshot refresh failed: %s (%.1fs)", msg, time.monotonic() - t0)
            return {"ok": False, "error": msg, "count": 0, "in_progress": False}

        factory = get_session_factory()
        async with factory() as db:
            await db.execute(delete(StockSnapshot))
            db.add_all([StockSnapshot(**r) for r in rows])
            await db.commit()

        # Full-board industry → Neo4j (structural BELONGS_TO); soft-fail
        try:
            from server.memory import graph as kg

            gstat = await asyncio.to_thread(kg.sync_stock_industries, rows)
            logger.info(
                "graph industry sync companies=%s industries=%s",
                gstat.get("companies"),
                gstat.get("industries"),
            )
        except Exception as gexc:  # noqa: BLE001
            logger.warning("graph industry sync soft-fail: %s", gexc)

        archived = 0
        td = trade_date
        if archive_daily:
            if td is None:
                if asof.tzinfo is None:
                    asof_cn = asof.replace(tzinfo=timezone.utc).astimezone(CN_TZ)
                else:
                    asof_cn = asof.astimezone(CN_TZ)
                td = asof_cn.date()
            archived = await archive_rows_to_daily(rows, trade_date=td)

        _last_refresh_mono = time.monotonic()
        _clear_refresh_error()
        from server.plugins.akshare_bridge import is_cn_a_session, spot_board_source

        board_source = spot_board_source() or (SOURCE_CLOSE if archive_daily else SOURCE)
        _last_success_at = datetime.now(timezone.utc).isoformat()
        _last_success_source = board_source
        elapsed = time.monotonic() - t0
        _sched_event(
            "INFO",
            "snapshot refresh success count=%d archive=%d trade_date=%s source=%s elapsed=%.1fs",
            len(rows),
            archived,
            td.isoformat() if td else None,
            board_source,
            elapsed,
        )
        return {
            "ok": True,
            "count": len(rows),
            "archived": archived,
            "trade_date": td.isoformat() if td else None,
            "snapshot_time": asof.isoformat(),
            "source": SOURCE_CLOSE if archive_daily else board_source,
            "session_active": is_cn_a_session(),
            "elapsed_s": round(elapsed, 2),
            "in_progress": False,
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("snapshot refresh failed")
        _remember_refresh_error(str(exc))
        _sched_event(
            "ERROR",
            "snapshot refresh failed: %s (%.1fs)",
            exc,
            time.monotonic() - t0,
        )
        return {"ok": False, "error": str(exc), "count": 0, "in_progress": False}
    finally:
        _refresh_in_progress = False
        _refresh_lock_until = 0.0


def kick_refresh_background(
    *,
    force: bool = False,
    archive_daily: bool = False,
    trade_date: date | None = None,
) -> dict[str, Any]:
    """Schedule refresh via asyncio.create_task; never blocks the caller on I/O.

    If a refresh is already running (or a task is already scheduled), returns
    in_progress without starting another.
    """
    import asyncio

    global _refresh_bg_task

    task_running = _refresh_bg_task is not None and not _refresh_bg_task.done()
    if _refresh_in_progress or task_running:
        return {
            "ok": True,
            "in_progress": True,
            "started": False,
            "refresh_status": "refreshing",
        }
    if not force and (_last_refresh_mono and time.monotonic() - _last_refresh_mono < SNAPSHOT_TTL_S):
        return {
            "ok": True,
            "skipped": "ttl",
            "in_progress": False,
            "started": False,
            "refresh_status": "idle",
        }

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return {"ok": False, "error": "no running event loop", "started": False}

    async def _runner() -> None:
        await refresh_snapshots(
            force=force,
            archive_daily=archive_daily,
            trade_date=trade_date,
        )

    _refresh_bg_task = loop.create_task(_runner())
    return {
        "ok": True,
        "in_progress": True,
        "started": True,
        "refresh_status": "refreshing",
    }


async def archive_rows_to_daily(rows: list[dict[str, Any]], *, trade_date: date) -> int:
    """Upsert board rows into stock_daily for trade_date (idempotent)."""
    if not rows:
        return 0
    values: list[dict[str, Any]] = []
    for r in rows:
        values.append(
            {
                "symbol": r["symbol"],
                "trade_date": trade_date,
                "name": r.get("name") or "",
                "close": r.get("latest"),
                "change_pct": r.get("change_pct"),
                "volume": r.get("volume"),
                "turnover": r.get("turnover"),
                "turnover_rate": r.get("turnover_rate"),
                "volume_ratio": r.get("volume_ratio"),
                "pe": r.get("pe"),
                "pb": r.get("pb"),
                "total_market_cap": r.get("total_market_cap"),
                "circ_market_cap": r.get("circ_market_cap"),
                "industry": r.get("industry") or "",
                "source": r.get("source") or SOURCE_CLOSE,
                "meta": dict(r.get("meta") or {}),
            }
        )
    # Chunk to avoid oversized statements
    factory = get_session_factory()
    written = 0
    chunk = 800
    async with factory() as db:
        for i in range(0, len(values), chunk):
            part = values[i : i + chunk]
            stmt = pg_insert(StockDaily).values(part)
            stmt = stmt.on_conflict_do_update(
                index_elements=["symbol", "trade_date"],
                set_={
                    "name": stmt.excluded.name,
                    "close": stmt.excluded.close,
                    "change_pct": stmt.excluded.change_pct,
                    "volume": stmt.excluded.volume,
                    "turnover": stmt.excluded.turnover,
                    "turnover_rate": stmt.excluded.turnover_rate,
                    "volume_ratio": stmt.excluded.volume_ratio,
                    "pe": stmt.excluded.pe,
                    "pb": stmt.excluded.pb,
                    "total_market_cap": stmt.excluded.total_market_cap,
                    "circ_market_cap": stmt.excluded.circ_market_cap,
                    "industry": stmt.excluded.industry,
                    "source": stmt.excluded.source,
                    "meta": stmt.excluded.meta,
                },
            )
            await db.execute(stmt)
            written += len(part)
        await db.commit()
    return written


def _parse_as_of(as_of: str | date | None) -> date | None:
    if as_of is None or as_of == "" or as_of == "latest":
        return None
    if isinstance(as_of, date) and not isinstance(as_of, datetime):
        return as_of
    s = str(as_of).strip()[:10]
    return date.fromisoformat(s)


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
    from server.plugins.akshare_bridge import is_cn_a_session, spot_failover_status
    from server.market.source_capabilities import classify_source
    from server.market.snapshot_enrich import coverage_stats

    session_active = is_cn_a_session()
    fo = spot_failover_status()
    src = source or SOURCE
    pb_cov = ind_cov = pe_cov = turn_cov = mcap_cov = None
    if classify_source(src) in {"tx", "sina"}:
        cov = await coverage_stats()
        pb_cov = cov.get("pb")
        ind_cov = cov.get("industry")
        pe_cov = cov.get("pe")
        turn_cov = cov.get("turnover_rate")
        mcap_cov = cov.get("total_market_cap")
    return {
        "count": int(count or 0),
        "snapshot_time": ts.isoformat() if ts else None,
        "source": src,
        "session_active": session_active,
        "data_label": "交易时段实时" if session_active else "最近收盘数据",
        "failover": fo,
        "capabilities": capabilities_for(
            src,
            pb_coverage=pb_cov,
            industry_coverage=ind_cov,
            pe_coverage=pe_cov,
            turnover_coverage=turn_cov,
            mcap_coverage=mcap_cov,
        ),
    }


async def resolve_last_refresh_error() -> dict[str, Any] | None:
    """Prefer in-memory refresh failure; fall back to JobRunLog for snapshot job."""
    if _last_refresh_error:
        return {
            "message": _last_refresh_error,
            "at": _last_refresh_error_at,
            "source": "snapshot.refresh",
        }

    from server.storage.models import JobRunLog

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(JobRunLog)
                .where(JobRunLog.job_id.in_([_SNAPSHOT_JOB_ID, _CLOSE_SNAPSHOT_JOB_ID]))
                .order_by(JobRunLog.created_at.desc())
                .limit(40)
            )
        ).scalars().all()
        for r in rows:
            msg = (r.message or "").strip()
            detail_err = ""
            if isinstance(r.detail, dict):
                detail_err = str(r.detail.get("error") or r.detail.get("message") or "").strip()
            candidate = detail_err or msg
            if r.status == "error" or "失败" in msg or "error" in msg.lower():
                if not candidate:
                    continue
                return {
                    "message": candidate,
                    "at": r.created_at.isoformat() if r.created_at else None,
                    "source": f"job_run_logs.{r.job_id}",
                }
    return None


async def ensure_fresh(*, max_age_s: float = SNAPSHOT_TTL_S) -> dict[str, Any]:
    """Non-blocking freshness: kick background refresh when empty/stale; never await it."""
    from server.plugins.akshare_bridge import is_cn_a_session

    meta = await get_snapshot_meta()
    count = int(meta.get("count") or 0)

    if is_refresh_in_progress():
        status = "refreshing" if count == 0 else "stale_refreshing"
        return {
            "ok": True,
            "in_progress": True,
            "refresh_status": status,
            **meta,
        }

    if count == 0:
        kicked = kick_refresh_background(force=True)
        busy = bool(kicked.get("in_progress") or kicked.get("started"))
        return {
            "ok": True,
            "in_progress": busy,
            "refresh_status": "refreshing" if busy else "idle",
            "started": kicked.get("started"),
            **meta,
        }

    if not is_cn_a_session():
        # Non-trading: keep last close, do not hammer Eastmoney
        return {"ok": True, "skipped": "off_hours", "refresh_status": "idle", **meta}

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
        kicked = kick_refresh_background(force=False)
        # Critical: TTL skip / no loop must report idle — otherwise UI flips forever
        if kicked.get("skipped") == "ttl" or (
            not kicked.get("started") and not kicked.get("in_progress")
        ):
            return {
                "ok": True,
                "skipped": kicked.get("skipped") or "not_started",
                "in_progress": False,
                "refresh_status": "idle",
                **meta,
            }
        return {
            "ok": True,
            "in_progress": True,
            "refresh_status": "stale_refreshing",
            "started": kicked.get("started"),
            **meta,
        }
    return {"ok": True, "skipped": "fresh", "refresh_status": "idle", **meta}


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
    boards: list[str] | None = None,
    tags: list[str] | None = None,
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
    as_of: str | date | None = None,
    skip_refresh: bool = False,
) -> dict[str, Any]:
    td = _parse_as_of(as_of)
    symbol_filter: set[str] | None = None
    if boards:
        from server.market import boards as board_svc

        symbol_filter = await board_svc.symbols_for_boards(boards)
    if tags:
        from server.market import tags as tag_svc

        tag_syms = await tag_svc.symbols_for_tags(tags)
        symbol_filter = tag_syms if symbol_filter is None else (symbol_filter & tag_syms)

    if td is not None:
        return await _list_daily(
            trade_date=td,
            keyword=keyword,
            industry=industry,
            symbol_filter=symbol_filter,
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
            sort=sort,
            order=order,
            page=page,
            size=size,
        )

    refresh_info = (
        {"refresh_status": "idle", "in_progress": False}
        if skip_refresh
        else await ensure_fresh()
    )
    meta_early = await get_snapshot_meta()
    refresh_status = str(
        (refresh_info or {}).get("refresh_status")
        or ("refreshing" if _refresh_in_progress else "idle")
    )

    requested = {
        "industry": industry,
        "turnover_rate_min": turnover_rate_min,
        "turnover_rate_max": turnover_rate_max,
        "market_cap_min": market_cap_min,
        "market_cap_max": market_cap_max,
        "pe_min": pe_min,
        "pe_max": pe_max,
        "pb_min": pb_min,
        "pb_max": pb_max,
    }
    effective_req, ignored_filters = strip_unsupported_filters(
        {k: v for k, v in requested.items() if v is not None and v != ""},
        source=str(meta_early.get("source") or ""),
        capabilities=meta_early.get("capabilities")
        if isinstance(meta_early.get("capabilities"), dict)
        else None,
    )
    industry = effective_req.get("industry")
    turnover_rate_min = effective_req.get("turnover_rate_min")
    turnover_rate_max = effective_req.get("turnover_rate_max")
    market_cap_min = effective_req.get("market_cap_min")
    market_cap_max = effective_req.get("market_cap_max")
    pe_min = effective_req.get("pe_min")
    pe_max = effective_req.get("pe_max")
    pb_min = effective_req.get("pb_min")
    pb_max = effective_req.get("pb_max")

    sort_col = sort if sort in SORTABLE and sort != "close" else "change_pct"
    if sort_col == "close":
        sort_col = "latest"
    desc = (order or "desc").lower() != "asc"
    page = max(1, page)
    size = max(1, min(size, 500))

    col = getattr(StockSnapshot, sort_col)
    factory = get_session_factory()
    async with factory() as db:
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
                symbol_filter=symbol_filter,
            )

        stmt = _apply(stmt)
        count_stmt = _apply(count_stmt)
        total = int((await db.execute(count_stmt)).scalar_one() or 0)
        stmt = stmt.order_by(col.desc().nullslast() if desc else col.asc().nullslast())
        stmt = stmt.offset((page - 1) * size).limit(size)
        rows = (await db.execute(stmt)).scalars().all()

    meta = meta_early
    items = [snapshot_to_dict(r) for r in rows]
    # Attach boards / tags for page (batched — avoid N+1)
    try:
        from server.market import boards as board_svc
        from server.market import tags as tag_svc

        page_syms = [str(it.get("symbol") or "") for it in items if it.get("symbol")]
        boards_map = await board_svc.boards_for_symbols(page_syms)
        tags_map = await tag_svc.tags_for_symbols(page_syms)
        for it in items:
            sym = str(it.get("symbol") or "")
            it["boards"] = boards_map.get(sym) or []
            it["tags"] = tags_map.get(sym) or []
    except Exception:  # noqa: BLE001
        for it in items:
            it.setdefault("boards", [])
            it.setdefault("tags", [])
    from server.market.source_capabilities import classify_source, is_limited_source
    from server.market.snapshot_enrich import (
        annotate_items,
        kick_limited_source_enrich,
        watchlist_symbols,
    )

    src = str(meta.get("source") or "")
    # EM spot historically lacked 所属行业 — backfill empty cells without full refresh
    empty_ind = sum(1 for it in items if not (it.get("industry") or "").strip())
    if empty_ind >= max(3, len(items) // 2):
        kick_industry_backfill()

    if is_limited_source(src):
        page_syms = [str(it.get("symbol") or "") for it in items]
        # Kick async enrich: TX fields (Sina) + PB/PE from financials
        async def _kick() -> None:
            wl = await watchlist_symbols()
            kick_limited_source_enrich(page_syms + wl, source=src)

        try:
            import asyncio

            asyncio.get_running_loop().create_task(_kick())
        except RuntimeError:
            kick_limited_source_enrich(page_syms, source=src)
        items = annotate_items(items)
        if classify_source(src) in {"tx", "sina"}:
            for it in items:
                if it.get("industry"):
                    it.setdefault("industry_note", "mapped")

    payload: dict[str, Any] = {
        "items": items,
        "total": total,
        "page": page,
        "size": size,
        "sort": sort_col,
        "order": "desc" if desc else "asc",
        "snapshot_time": meta.get("snapshot_time"),
        "source": meta.get("source"),
        "session_active": meta.get("session_active"),
        "data_label": "实时快照" if meta.get("session_active") else "实时快照（最近收盘）",
        "view_mode": "live",
        "as_of": None,
        "snapshot_count": meta.get("count"),
        "failover": meta.get("failover"),
        "capabilities": meta.get("capabilities"),
        "filters_ignored": ignored_filters,
        "refresh_status": refresh_status,
        "refresh_in_progress": bool(
            is_refresh_in_progress() or refresh_status in ("refreshing", "stale_refreshing")
        ),
    }

    if int(meta.get("count") or 0) == 0 and refresh_status not in ("refreshing", "stale_refreshing"):
        err_msg: str | None = None
        err_at: str | None = None
        err_src: str | None = None
        if isinstance(refresh_info, dict) and refresh_info.get("ok") is False:
            err_msg = str(refresh_info.get("error") or "").strip() or None
            err_src = "snapshot.refresh"
            err_at = _last_refresh_error_at
        if not err_msg:
            resolved = await resolve_last_refresh_error()
            if resolved:
                err_msg = resolved.get("message")
                err_at = resolved.get("at")
                err_src = resolved.get("source")
        payload["last_refresh_error"] = (
            err_msg
            or "stock_snapshots 为空，且未找到最近一次刷新失败记录（可点「手动刷新」重试）"
        )
        if err_at:
            payload["last_refresh_error_at"] = err_at
        if err_src:
            payload["last_refresh_error_source"] = err_src
    elif int(meta.get("count") or 0) == 0 and _last_refresh_error and not _refresh_in_progress:
        payload["last_refresh_error"] = _last_refresh_error
        payload["last_refresh_error_at"] = _last_refresh_error_at
        payload["last_refresh_error_source"] = "snapshot.refresh"
    else:
        payload["last_refresh_error"] = None

    return payload


def _apply_board_filters(  # noqa: ANN001, N803
    s,
    *,
    Model,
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
    symbol_filter: set[str] | None = None,
):
    if symbol_filter is not None:
        if not symbol_filter:
            s = s.where(Model.symbol == "__none__")
        else:
            s = s.where(Model.symbol.in_(list(symbol_filter)))
    if keyword:
        kw = f"%{keyword.strip()}%"
        s = s.where(or_(Model.symbol.ilike(kw), Model.name.ilike(kw)))
    if industry:
        s = s.where(Model.industry == industry.strip())
    if change_pct_min is not None:
        s = s.where(Model.change_pct >= change_pct_min)
    if change_pct_max is not None:
        s = s.where(Model.change_pct <= change_pct_max)
    if turnover_rate_min is not None:
        s = s.where(Model.turnover_rate >= turnover_rate_min)
    if turnover_rate_max is not None:
        s = s.where(Model.turnover_rate <= turnover_rate_max)
    cap_min = _cap_to_yuan(market_cap_min)
    cap_max = _cap_to_yuan(market_cap_max)
    if cap_min is not None:
        s = s.where(Model.total_market_cap >= cap_min)
    if cap_max is not None:
        s = s.where(Model.total_market_cap <= cap_max)
    if pe_min is not None:
        s = s.where(Model.pe >= pe_min)
    if pe_max is not None:
        s = s.where(Model.pe <= pe_max)
    if pb_min is not None:
        s = s.where(Model.pb >= pb_min)
    if pb_max is not None:
        s = s.where(Model.pb <= pb_max)
    if volume_ratio_min is not None:
        s = s.where(Model.volume_ratio >= volume_ratio_min)
    if volume_ratio_max is not None:
        s = s.where(Model.volume_ratio <= volume_ratio_max)
    return s


async def _list_daily(
    *,
    trade_date: date,
    keyword: str | None = None,
    industry: str | None = None,
    symbol_filter: set[str] | None = None,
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
    sort_col = sort if sort in SORTABLE else "change_pct"
    if sort_col == "latest":
        sort_col = "close"
    if sort_col == "snapshot_time":
        sort_col = "trade_date"
    if not hasattr(StockDaily, sort_col):
        sort_col = "change_pct"
    desc = (order or "desc").lower() != "asc"
    page = max(1, page)
    size = max(1, min(size, 500))
    col = getattr(StockDaily, sort_col)

    factory = get_session_factory()
    async with factory() as db:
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
                symbol_filter=symbol_filter,
            )

        stmt = _apply(stmt)
        count_stmt = _apply(count_stmt)
        total = int((await db.execute(count_stmt)).scalar_one() or 0)
        stmt = stmt.order_by(col.desc().nullslast() if desc else col.asc().nullslast())
        stmt = stmt.offset((page - 1) * size).limit(size)
        rows = (await db.execute(stmt)).scalars().all()

    label = f"{trade_date.isoformat()} 收盘"
    items = [daily_to_dict(r) for r in rows]
    # Aggregate source / missing-field notes for UI banner
    sources = {str(it.get("source") or "") for it in items if it.get("source")}
    primary_source = next(iter(sources), SOURCE_CLOSE)
    pe_cov = (
        sum(1 for it in items if it.get("pe") is not None) / len(items) if items else 0.0
    )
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
        "page": page,
        "size": size,
        "sort": sort_col,
        "order": "desc" if desc else "asc",
        "snapshot_time": f"{trade_date.isoformat()}T15:00:00+08:00",
        "source": primary_source,
        "session_active": False,
        "data_label": label,
        "view_mode": "eod",
        "as_of": trade_date.isoformat(),
        "snapshot_count": total,
        "capabilities": caps,
        "field_notes": [val_note] if val_note else [],
        "last_refresh_error": None
        if total > 0
        else f"stock_daily 无 {trade_date.isoformat()} 收盘数据（需收盘快照任务或历史回填写入）",
    }


async def list_trade_dates(*, limit: int = 60) -> dict[str, Any]:
    limit = max(1, min(limit, 365))
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockDaily.trade_date, func.count())
                .group_by(StockDaily.trade_date)
                .order_by(StockDaily.trade_date.desc())
                .limit(limit)
            )
        ).all()
    return {
        "items": [
            {"trade_date": d.isoformat(), "count": int(c)} for d, c in rows if d is not None
        ]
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


def daily_to_dict(r: StockDaily) -> dict[str, Any]:
    meta = dict(getattr(r, "meta", None) or {})
    missing: list[str] = []
    for field, label in (
        ("volume_ratio", "量比"),
        ("pe", "市盈率(PE)"),
        ("pb", "市净率(PB)"),
        ("total_market_cap", "总市值"),
        ("circ_market_cap", "流通市值"),
        ("turnover_rate", "换手率"),
    ):
        if getattr(r, field, None) is None:
            missing.append(label)
    notes = []
    if meta.get("note"):
        notes.append(str(meta["note"]))
    if meta.get("turnover_estimated"):
        notes.append(str(meta.get("turnover_note") or "成交额为估算"))
    if missing:
        notes.append(f"缺失字段：{'/'.join(missing)}")
    return {
        "symbol": r.symbol,
        "name": r.name,
        "latest": r.close,
        "close": r.close,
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
        "trade_date": r.trade_date.isoformat() if r.trade_date else None,
        "snapshot_time": f"{r.trade_date.isoformat()}T15:00:00+08:00" if r.trade_date else None,
        "source": r.source,
        "meta": meta,
        "missing_fields": missing,
        "field_notes": notes,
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


def _norm_snap_code(symbol: str) -> str:
    code = "".join(c for c in (symbol or "") if c.isdigit())
    if len(code) >= 6:
        return code[-6:].zfill(6)
    return (symbol or "").strip().upper()


async def get_snapshots(symbols: list[str]) -> dict[str, Any]:
    """Batch snapshot lookup for watchlist / dashboard quotes (DB, not live HTTP)."""
    requested = [s.strip() for s in symbols if s and str(s).strip()][:80]
    codes: list[str] = []
    req_to_code: dict[str, str] = {}
    for raw in requested:
        code = _norm_snap_code(raw)
        if not code:
            continue
        req_to_code[raw] = code
        if code not in codes:
            codes.append(code)
    if not codes:
        return {"items": [], "count": 0, "source": "stock_snapshots", "missing": []}

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(StockSnapshot).where(StockSnapshot.symbol.in_(codes)))
        ).scalars().all()
    by_code = {r.symbol: r for r in rows}
    items: list[dict[str, Any]] = []
    missing: list[str] = []
    for raw in requested:
        code = req_to_code.get(raw) or _norm_snap_code(raw)
        row = by_code.get(code)
        if row is None:
            missing.append(raw)
            continue
        d = snapshot_to_dict(row)
        items.append(
            {
                "symbol": d["symbol"],
                "name": d.get("name"),
                "last": d.get("latest"),
                "latest": d.get("latest"),
                "change_pct": d.get("change_pct"),
                "volume": d.get("volume"),
                "pe": d.get("pe"),
                "pb": d.get("pb"),
                "industry": d.get("industry"),
                "source": d.get("source") or "stock_snapshots",
                "data_asof": d.get("snapshot_time"),
                "demo": False,
                "ok": d.get("latest") is not None,
                "from_snapshot": True,
            }
        )
    return {
        "items": items,
        "count": len(items),
        "missing": missing,
        "source": "stock_snapshots",
        "any_demo": False,
    }


async def list_industries(*, as_of: str | date | None = None) -> dict[str, Any]:
    td = _parse_as_of(as_of)
    factory = get_session_factory()
    if td is None:
        # Do not kick full-board refresh here — list_stocks already owns freshness.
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
            "as_of": None,
            "view_mode": "live",
        }

    async with factory() as db:
        rows = (
            await db.execute(
                select(StockDaily.industry, func.count())
                .where(StockDaily.trade_date == td, StockDaily.industry != "")
                .group_by(StockDaily.industry)
                .order_by(func.count().desc())
            )
        ).all()
    return {
        "items": [{"industry": ind, "count": int(c)} for ind, c in rows if ind],
        "snapshot_time": f"{td.isoformat()}T15:00:00+08:00",
        "source": SOURCE_CLOSE,
        "as_of": td.isoformat(),
        "view_mode": "eod",
    }


async def screen_async(filters: dict[str, Any], *, top_n: int = 20) -> dict[str, Any]:
    """Filter latest snapshot or stock_daily (as_of); used by screen_stocks tool + API."""
    top_n = max(1, min(int(top_n or 20), 50))
    # Peek source so we can strip unsupported filters before querying
    meta_peek = await get_snapshot_meta() if not filters.get("as_of") else None
    source_hint = str((meta_peek or {}).get("source") or "")
    valuation_note: str | None = None
    if filters.get("as_of"):
        # Historical board: valuation fields are typically NULL after hist backfill
        effective = dict(filters)
        ignored: list[dict[str, str]] = []
        val_keys = (
            "pe_min",
            "pe_max",
            "pb_min",
            "pb_max",
            "market_cap_min",
            "market_cap_max",
            "volume_ratio_min",
            "volume_ratio_max",
        )
        td = _parse_as_of(filters.get("as_of"))
        pe_cov = 1.0
        if td is not None:
            factory = get_session_factory()
            async with factory() as db:
                total_n = int(
                    (
                        await db.execute(
                            select(func.count()).select_from(StockDaily).where(StockDaily.trade_date == td)
                        )
                    ).scalar_one()
                    or 0
                )
                pe_n = int(
                    (
                        await db.execute(
                            select(func.count())
                            .select_from(StockDaily)
                            .where(StockDaily.trade_date == td, StockDaily.pe.is_not(None))
                        )
                    ).scalar_one()
                    or 0
                )
            pe_cov = (pe_n / total_n) if total_n else 0.0
        if pe_cov < 0.05:
            valuation_note = "该日无估值数据"
            for key in val_keys:
                if effective.get(key) is None or effective.get(key) == "":
                    continue
                field = {
                    "pe_min": "pe",
                    "pe_max": "pe",
                    "pb_min": "pb",
                    "pb_max": "pb",
                    "market_cap_min": "total_market_cap",
                    "market_cap_max": "total_market_cap",
                    "volume_ratio_min": "volume_ratio",
                    "volume_ratio_max": "volume_ratio",
                }.get(key, key)
                ignored.append(
                    {
                        "key": key,
                        "field": field,
                        "label": {
                            "pe": "市盈率(PE)",
                            "pb": "市净率(PB)",
                            "total_market_cap": "总市值",
                            "volume_ratio": "量比",
                        }.get(field, key),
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

    result = await list_stocks(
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
        page=1,
        size=top_n,
        as_of=filters.get("as_of"),
    )
    # Prefer ignored from list_stocks (authoritative after ensure_fresh)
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
