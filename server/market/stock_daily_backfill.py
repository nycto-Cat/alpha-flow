"""stock_daily historical backfill: multi-source hist → idempotent upsert."""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import sessionmaker

from server.market.qlib_pipeline import _with_backoff, resolve_universe, source_display
from server.market.errors import NoDataEverywhere
from server.market.fill_state import (
    DEFAULT_NO_DATA_REASON,
    make_window,
    preload_active_no_data_skips,
    record_no_data,
)
from server.market.symbol_sources import fetch_daily_hist_failover, normalize_symbol
from server.storage.models import StockDaily, StockSnapshot

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

ROOT = Path(__file__).resolve().parents[2]
CHECKPOINT_PATH = ROOT / "data" / "backfill_stock_daily.checkpoint.json"
META_NOTE = "backfilled: valuation fields unavailable"
VALUATION_NULL_FIELDS = (
    "volume_ratio",
    "pe",
    "pb",
    "total_market_cap",
    "circ_market_cap",
)
SOURCE_LABELS = {
    "akshare.kline.em": "东财",
    "akshare.kline.sina": "新浪",
    "akshare.kline.tx": "腾讯",
}

_write_lock = threading.Lock()
_sync_engine = None
_SyncSession = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sync_session_factory():
    """Shared sync engine for thread-pool writers (avoids asyncio.run loop clash)."""
    global _sync_engine, _SyncSession
    if _SyncSession is not None:
        return _SyncSession
    from server.config import get_settings

    settings = get_settings()
    raw = settings.database_url or ""
    if "+asyncpg" in raw:
        url = raw.replace("+asyncpg", "+psycopg")
    elif raw.startswith("postgresql://"):
        url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        url = raw
    if not url:
        raise RuntimeError("ALPHAFLOW_DATABASE_URL not configured")
    _sync_engine = create_engine(url, pool_pre_ping=True, pool_size=4, max_overflow=8)
    _SyncSession = sessionmaker(_sync_engine, expire_on_commit=False)
    return _SyncSession


def load_checkpoint(path: Path | None = None) -> dict[str, Any]:
    p = path or CHECKPOINT_PATH
    if not p.is_file():
        return {"done": [], "failed": {}, "source_counts": {}, "updated_at": None}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"done": [], "failed": {}, "source_counts": {}}
        data.setdefault("done", [])
        data.setdefault("failed", {})
        data.setdefault("source_counts", {})
        return data
    except Exception:  # noqa: BLE001
        return {"done": [], "failed": {}, "source_counts": {}}


def save_checkpoint(data: dict[str, Any], path: Path | None = None) -> None:
    p = path or CHECKPOINT_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {**data, "updated_at": _now_iso()}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def trade_dates_sina(start: date, end: date) -> list[date]:
    """Trading calendar via akshare ``tool_trade_date_hist_sina``."""
    import akshare as ak

    df = ak.tool_trade_date_hist_sina()
    if df is None or getattr(df, "empty", True):
        raise RuntimeError("empty trade calendar from tool_trade_date_hist_sina")
    col = "trade_date" if "trade_date" in df.columns else df.columns[0]
    out: list[date] = []
    for v in df[col].tolist():
        s = str(v)[:10].replace("/", "-")
        try:
            d = date.fromisoformat(s)
        except ValueError:
            continue
        if start <= d <= end:
            out.append(d)
    out = sorted(set(out))
    if not out:
        raise RuntimeError(f"no trade dates in [{start}, {end}]")
    return out


def resolve_date_range(
    *,
    months: int | None = 3,
    start: str | None = None,
    end: str | None = None,
) -> tuple[date, date]:
    today = date.today()
    if start and end:
        return date.fromisoformat(start[:10]), date.fromisoformat(end[:10])
    if start and not end:
        return date.fromisoformat(start[:10]), today
    if end and not start:
        end_d = date.fromisoformat(end[:10])
        m = max(1, int(months or 3))
        return end_d - timedelta(days=30 * m), end_d
    m = max(1, int(months or 3))
    return today - timedelta(days=30 * m), today


def load_snapshot_meta_map_sync() -> dict[str, dict[str, str]]:
    Session = _sync_session_factory()
    out: dict[str, dict[str, str]] = {}
    with Session() as db:
        rows = db.execute(
            select(StockSnapshot.symbol, StockSnapshot.name, StockSnapshot.industry)
        ).all()
    for sym, name, industry in rows:
        code = normalize_symbol(str(sym))
        out[code] = {"name": name or "", "industry": industry or ""}
    return out


def upsert_daily_rows_sync(rows: list[dict[str, Any]]) -> int:
    """Idempotent upsert on (symbol, trade_date) — sync, thread-safe."""
    if not rows:
        return 0
    values: list[dict[str, Any]] = []
    for r in rows:
        td = r.get("trade_date")
        if isinstance(td, str):
            td = date.fromisoformat(td[:10])
        meta = dict(r.get("meta") or {})
        meta.setdefault("note", META_NOTE)
        values.append(
            {
                "symbol": normalize_symbol(str(r["symbol"])),
                "trade_date": td,
                "name": r.get("name") or "",
                "close": r.get("close"),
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
                "source": r.get("source") or "akshare.kline.em.backfill",
                "meta": meta,
            }
        )
    Session = _sync_session_factory()
    written = 0
    chunk = 800
    with _write_lock:
        with Session() as db:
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
                db.execute(stmt)
                written += len(part)
            db.commit()
    return written


async def upsert_daily_rows(rows: list[dict[str, Any]]) -> int:
    """Async wrapper around sync upsert (safe for API callers)."""
    return upsert_daily_rows_sync(rows)


def bars_to_daily_rows(
    symbol: str,
    bars: list[dict[str, Any]],
    *,
    source_tag: str,
    name: str,
    industry: str,
    trade_date_set: set[date],
) -> list[dict[str, Any]]:
    src = f"{source_tag}.backfill"
    rows: list[dict[str, Any]] = []
    for b in bars:
        d_s = str(b.get("date") or "")[:10]
        if len(d_s) < 10:
            continue
        try:
            td = date.fromisoformat(d_s)
        except ValueError:
            continue
        if td not in trade_date_set:
            continue
        estimated = bool(b.get("amount_estimated"))
        meta: dict[str, Any] = {
            "note": META_NOTE,
            "backfill": True,
            "hist_source": source_tag,
            "hist_source_label": SOURCE_LABELS.get(source_tag) or source_display(source_tag),
            "unavailable_fields": list(VALUATION_NULL_FIELDS),
        }
        if estimated:
            meta["turnover_estimated"] = True
            meta["turnover_note"] = "成交额=volume×均价估算"
        rows.append(
            {
                "symbol": symbol,
                "trade_date": td,
                "name": name,
                "close": b.get("close"),
                "change_pct": b.get("change_pct"),
                "volume": b.get("volume"),
                "turnover": b.get("amount"),
                "turnover_rate": b.get("turnover_rate"),
                "volume_ratio": None,
                "pe": None,
                "pb": None,
                "total_market_cap": None,
                "circ_market_cap": None,
                "industry": industry,
                "source": src,
                "meta": meta,
            }
        )
    return rows


def _fetch_one(
    code: str,
    *,
    start: str,
    end: str,
    trade_date_set: set[date],
    snap_meta: dict[str, dict[str, str]],
    skip_no_data: set[str] | None = None,
) -> dict[str, Any]:
    window = make_window(start, end)
    if skip_no_data and code in skip_no_data:
        return {
            "symbol": code,
            "ok": True,
            "skipped_no_data": True,
            "rows": 0,
            "bars": 0,
            "source": "",
            "source_label": "—",
            "reason": "skip_active_no_data",
        }

    # list_date：窗口结束日 < 上市日 → 未上市，不调 API
    try:
        from server.market.instrument_registry import stock_list_date

        list_d = stock_list_date(code)
        end_d = date.fromisoformat(end[:10])
        if list_d is not None and end_d < list_d:
            record_no_data(code, window, reason="未上市")
            return {
                "symbol": code,
                "ok": True,
                "skipped_no_data": True,
                "rows": 0,
                "bars": 0,
                "source": "",
                "source_label": "—",
                "reason": "未上市",
            }
    except Exception:  # noqa: BLE001
        logger.debug("list_date check soft-fail %s", code, exc_info=True)

    info = snap_meta.get(code) or {}
    try:
        bars, tag = _with_backoff(
            lambda: fetch_daily_hist_failover(code, start, end, adjust="qfq"),
            label=f"backfill:{code}",
        )
    except NoDataEverywhere:
        record_no_data(code, window, reason=DEFAULT_NO_DATA_REASON)
        return {
            "symbol": code,
            "ok": True,
            "skipped_no_data": True,
            "rows": 0,
            "bars": 0,
            "source": "",
            "source_label": "—",
            "reason": DEFAULT_NO_DATA_REASON,
        }

    rows = bars_to_daily_rows(
        code,
        bars,
        source_tag=tag,
        name=info.get("name") or "",
        industry=info.get("industry") or "",
        trade_date_set=trade_date_set,
    )
    written = upsert_daily_rows_sync(rows) if rows else 0
    # Fetched OK but no bars in trading calendar window → treat as no_data
    if not rows:
        record_no_data(code, window, reason=DEFAULT_NO_DATA_REASON)
        return {
            "symbol": code,
            "ok": True,
            "skipped_no_data": True,
            "rows": 0,
            "bars": len(bars),
            "source": tag,
            "source_label": SOURCE_LABELS.get(tag) or source_display(tag),
            "reason": DEFAULT_NO_DATA_REASON,
        }
    return {
        "symbol": code,
        "ok": True,
        "rows": written,
        "bars": len(bars),
        "source": tag,
        "source_label": SOURCE_LABELS.get(tag) or source_display(tag),
    }


def run_backfill(
    *,
    months: int = 3,
    start: str | None = None,
    end: str | None = None,
    universe: str = "all",
    workers: int = 8,
    checkpoint_path: Path | None = None,
    reset_checkpoint: bool = False,
    progress_every: int = 500,
    only_dates: list[date] | None = None,
) -> dict[str, Any]:
    """Backfill stock_daily for [start,end] trading days across universe.

    If ``only_dates`` is set, only those trading days are written (still fetches
    hist over the min→max span for efficiency).
    """
    cp_path = checkpoint_path or CHECKPOINT_PATH
    if only_dates:
        sorted_only = sorted({d if isinstance(d, date) else date.fromisoformat(str(d)[:10]) for d in only_dates})
        if not sorted_only:
            return {
                "ok": True,
                "start": None,
                "end": None,
                "trade_days": 0,
                "universe": universe,
                "success": 0,
                "failed": 0,
                "skipped": True,
                "message": "only_dates empty",
            }
        start_d, end_d = sorted_only[0], sorted_only[-1]
        trade_days = sorted_only
    else:
        start_d, end_d = resolve_date_range(months=months, start=start, end=end)
        trade_days = trade_dates_sina(start_d, end_d)
    trade_date_set = set(trade_days)
    sched_log.info(
        "stock_daily backfill start range=%s..%s universe=%s workers=%d days=%d",
        start_d,
        end_d,
        universe,
        workers,
        len(trade_days),
    )
    codes = resolve_universe(universe)
    sched_log.info("stock_daily backfill universe_size=%d", len(codes))

    try:
        snap_meta = load_snapshot_meta_map_sync()
    except Exception as exc:  # noqa: BLE001
        sched_log.warning("snapshot meta soft-fail: %s", exc)
        snap_meta = {}

    if reset_checkpoint and cp_path.is_file():
        cp_path.unlink(missing_ok=True)
    ckpt = load_checkpoint(cp_path)
    done_set = {normalize_symbol(x) for x in (ckpt.get("done") or [])}
    pending = [c for c in codes if c not in done_set]
    source_counts: dict[str, int] = dict(ckpt.get("source_counts") or {})
    failed: dict[str, str] = dict(ckpt.get("failed") or {})
    # Drop prior fail entries for symbols we will retry
    for c in pending:
        failed.pop(c, None)
    already_done = len(done_set)
    new_ok = 0
    new_fail = 0
    new_no_data = 0
    lock = threading.Lock()
    processed = 0
    total = len(codes)
    start_s = start_d.isoformat()
    end_s = end_d.isoformat()
    window = make_window(start_s, end_s)
    current_source = "—"

    try:
        skip_no_data = preload_active_no_data_skips(window)
    except Exception as exc:  # noqa: BLE001
        sched_log.warning("fill_state preload soft-fail: %s", exc)
        skip_no_data = set()
    if skip_no_data:
        sched_log.info(
            "stock_daily backfill skip active no_data=%d window=%s",
            len(skip_no_data),
            window,
        )

    def _on_done(res: dict[str, Any] | None, code: str, err: str | None) -> None:
        nonlocal new_ok, new_fail, new_no_data, processed, current_source
        with lock:
            processed += 1
            if err:
                new_fail += 1
                failed[code] = err[:240]
                done_set.discard(code)
            elif res and res.get("skipped_no_data"):
                new_no_data += 1
                done_set.add(code)
                failed.pop(code, None)
            elif res:
                new_ok += 1
                done_set.add(code)
                failed.pop(code, None)
                tag = str(res.get("source") or "")
                if tag:
                    source_counts[tag] = int(source_counts.get(tag) or 0) + 1
                    current_source = str(res.get("source_label") or tag)
            finished = already_done + processed
            if processed % max(1, progress_every) == 0 or processed == len(pending):
                run_attempted = max(1, new_ok + new_fail + new_no_data)
                rate = (new_ok / run_attempted) * 100.0 if pending else 100.0
                msg = (
                    f"stock_daily backfill progress {finished}/{total} "
                    f"ok={already_done + new_ok} no_data={new_no_data} fail={new_fail} "
                    f"success_rate={rate:.1f}% current_source={current_source}"
                )
                sched_log.info(msg)
                logger.info(msg)
                save_checkpoint(
                    {
                        "done": sorted(done_set),
                        "failed": failed,
                        "source_counts": source_counts,
                        "no_data": new_no_data,
                        "range": [start_s, end_s],
                        "universe": universe,
                    },
                    cp_path,
                )

    if not pending:
        sched_log.info("stock_daily backfill: all %d symbols already in checkpoint", total)
    else:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, 16))) as pool:
            futs = {
                pool.submit(
                    _fetch_one,
                    code,
                    start=start_s,
                    end=end_s,
                    trade_date_set=trade_date_set,
                    snap_meta=snap_meta,
                    skip_no_data=skip_no_data,
                ): code
                for code in pending
            }
            for fut in as_completed(futs):
                code = futs[fut]
                try:
                    res = fut.result(timeout=120)
                    _on_done(res, code, None)
                except TimeoutError:
                    sched_log.warning("stock_daily backfill timeout %s (>120s)", code)
                    _on_done(None, code, "timeout after 120s")
                except NoDataEverywhere:
                    # defensive — _fetch_one should already catch
                    try:
                        record_no_data(code, window, reason=DEFAULT_NO_DATA_REASON)
                    except Exception:  # noqa: BLE001
                        pass
                    _on_done(
                        {
                            "symbol": code,
                            "ok": True,
                            "skipped_no_data": True,
                            "reason": DEFAULT_NO_DATA_REASON,
                        },
                        code,
                        None,
                    )
                except Exception as exc:  # noqa: BLE001
                    sched_log.warning("stock_daily backfill fail %s: %s", code, exc)
                    _on_done(None, code, str(exc))
                time.sleep(0.02)

    save_checkpoint(
        {
            "done": sorted(done_set),
            "failed": failed,
            "source_counts": source_counts,
            "no_data": new_no_data,
            "range": [start_s, end_s],
            "universe": universe,
        },
        cp_path,
    )

    summary = {
        "ok": new_fail == 0 and len(failed) == 0,
        "start": start_s,
        "end": end_s,
        "window": window,
        "trade_days": len(trade_days),
        "universe": universe,
        "universe_size": total,
        "success": already_done + new_ok,
        "no_data": new_no_data,
        "failed": len(failed),
        "failed_symbols": sorted(failed.keys())[:200],
        "failed_detail": {k: failed[k] for k in sorted(failed.keys())[:50]},
        "source_counts": source_counts,
        "source_labels": {
            k: SOURCE_LABELS.get(k) or source_display(k) for k in source_counts
        },
        "checkpoint": str(cp_path),
        "expected_rows_approx": len(trade_days) * (already_done + new_ok),
    }
    sched_log.info(
        "stock_daily backfill done success=%d no_data=%d fail=%d sources=%s failed_sample=%s",
        already_done + new_ok,
        new_no_data,
        len(failed),
        source_counts,
        summary["failed_symbols"][:20],
    )
    return summary
