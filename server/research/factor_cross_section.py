"""Factor cross-section storage + batch compute (shared by composite, replay, backfill)."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import sessionmaker

from server.research.prediction_replay import preload_factor_panels, trading_days_between
from server.storage.models import Factor, FactorCrossSectionValue

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

ROOT = Path(__file__).resolve().parents[2]
CHECKPOINT_PATH = ROOT / "data" / "backfill_factor_cross_section.checkpoint.json"

# Composite scoring drops factors with fewer symbols after winsorize-zscore.
MIN_CROSS_SECTION_SYMBOLS = 10

_sync_engine = None
_SyncSession = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_universe(universe: str | None) -> str:
    u = (universe or "CSI300").strip().lower()
    return u or "csi300"


def _sync_session_factory():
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
        return {"done_dates": [], "failed": {}, "updated_at": None}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"done_dates": [], "failed": {}}
        data.setdefault("done_dates", [])
        data.setdefault("failed", {})
        return data
    except Exception:  # noqa: BLE001
        return {"done_dates": [], "failed": {}}


def save_checkpoint(data: dict[str, Any], path: Path | None = None) -> None:
    p = path or CHECKPOINT_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {**data, "updated_at": _now_iso()}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def load_valid_factors_sync(
    *,
    factor_ids: list[str] | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Minimal factor dicts for panel preload (id, name, formula, universe)."""
    Session = _sync_session_factory()
    out: list[dict[str, Any]] = []
    with Session() as db:
        q = select(Factor).where(Factor.status == "valid")
        if factor_ids:
            q = q.where(Factor.id.in_(factor_ids))
        else:
            q = q.order_by(Factor.updated_at.desc()).limit(max(1, min(limit, 100)))
        rows = db.execute(q).scalars().all()
        for f in rows:
            if not f.formula:
                continue
            out.append(
                {
                    "id": f.id,
                    "name": f.name,
                    "formula": f.formula,
                    "universe": f.universe or "CSI300",
                }
            )
    return out


def load_cross_sections_from_db_sync(
    *,
    factor_ids: list[str],
    trade_date: date,
    universe: str,
) -> dict[str, dict[str, float]]:
    if not factor_ids:
        return {}
    uni = normalize_universe(universe)
    Session = _sync_session_factory()
    out: dict[str, dict[str, float]] = {fid: {} for fid in factor_ids}
    with Session() as db:
        rows = db.execute(
            select(
                FactorCrossSectionValue.factor_id,
                FactorCrossSectionValue.symbol,
                FactorCrossSectionValue.value,
            ).where(
                FactorCrossSectionValue.trade_date == trade_date,
                FactorCrossSectionValue.universe == uni,
                FactorCrossSectionValue.factor_id.in_(factor_ids),
            )
        ).all()
        for fid, sym, val in rows:
            try:
                out[str(fid)][str(sym)] = float(val)
            except (TypeError, ValueError):
                continue
    return out


def compute_cross_sections_via_preload(
    factors: list[dict[str, Any]],
    *,
    start: date,
    end: date,
    universe: str,
) -> dict[str, dict[str, dict[str, float]]]:
    """fid → {date_iso → {symbol → value}} using the same path as prediction replay."""
    if not factors:
        return {}
    uni = universe or "CSI300"
    panels, _meta = preload_factor_panels(factors, start=start, end=end, universe=uni)
    out: dict[str, dict[str, dict[str, float]]] = {}
    for f in factors:
        fid = str(f["id"])
        by_date = panels.get(fid) or {}
        filtered: dict[str, dict[str, float]] = {}
        d = start
        while d <= end:
            key = d.isoformat()
            day_cs = by_date.get(key) or {}
            if day_cs:
                filtered[key] = day_cs
            d += timedelta(days=1)
        out[fid] = filtered
    return out


def extract_day_cross_section(
    panels_by_factor: dict[str, dict[str, dict[str, float]]],
    *,
    trade_date: date,
) -> dict[str, dict[str, float]]:
    key = trade_date.isoformat()
    return {fid: (by_date.get(key) or {}) for fid, by_date in panels_by_factor.items()}


def load_factor_cross_sections_for_day(
    factors: list[dict[str, Any]],
    *,
    trade_date: date,
    universe: str,
    prefer_db: bool = True,
    write_through: bool = False,
) -> dict[str, dict[str, float]]:
    """Batch load cross-sections for one score day (DB first, then preload compute)."""
    if not factors:
        return {}
    uni = normalize_universe(universe)
    fids = [str(f["id"]) for f in factors]
    result: dict[str, dict[str, float]] = {fid: {} for fid in fids}

    if prefer_db:
        db_cs = load_cross_sections_from_db_sync(
            factor_ids=fids, trade_date=trade_date, universe=uni
        )
        for fid, cs in db_cs.items():
            if cs:
                result[fid] = cs

    missing = [
        f for f in factors if len(result.get(str(f["id"]), {})) < MIN_CROSS_SECTION_SYMBOLS
    ]
    if missing:
        computed = compute_cross_sections_via_preload(
            missing, start=trade_date, end=trade_date, universe=uni
        )
        day_cs = extract_day_cross_section(computed, trade_date=trade_date)
        for fid, cs in day_cs.items():
            if cs:
                result[fid] = cs
        if write_through and day_cs:
            _upsert_cross_sections_sync(day_cs, trade_date=trade_date, universe=uni)

    return result


def _upsert_cross_sections_sync(
    cross_sections: dict[str, dict[str, float]],
    *,
    trade_date: date,
    universe: str,
) -> int:
    uni = normalize_universe(universe)
    rows: list[dict[str, Any]] = []
    for fid, sym_map in cross_sections.items():
        for sym, val in sym_map.items():
            try:
                fv = float(val)
                if fv != fv:
                    continue
            except (TypeError, ValueError):
                continue
            rows.append(
                {
                    "factor_id": fid,
                    "trade_date": trade_date,
                    "universe": uni,
                    "symbol": sym,
                    "value": fv,
                }
            )
    if not rows:
        return 0
    Session = _sync_session_factory()
    written = 0
    chunk = 2000
    with Session() as db:
        for i in range(0, len(rows), chunk):
            part = rows[i : i + chunk]
            stmt = pg_insert(FactorCrossSectionValue).values(part)
            stmt = stmt.on_conflict_do_update(
                index_elements=["factor_id", "trade_date", "universe", "symbol"],
                set_={"value": stmt.excluded.value},
            )
            db.execute(stmt)
            written += len(part)
        db.commit()
    return written


def persist_panels_for_range(
    panels_by_factor: dict[str, dict[str, dict[str, float]]],
    *,
    start: date,
    end: date,
    universe: str,
) -> int:
    """Write preloaded panels to DB for each trade day in [start, end] (PIT output only)."""
    uni = normalize_universe(universe)
    total = 0
    for d in trading_days_between(start, end):
        day_cs = extract_day_cross_section(panels_by_factor, trade_date=d)
        non_empty = {fid: cs for fid, cs in day_cs.items() if cs}
        if non_empty:
            total += _upsert_cross_sections_sync(non_empty, trade_date=d, universe=uni)
    return total


def coverage_stats_sync(
    *,
    start: date,
    end: date,
    universe: str,
) -> dict[str, Any]:
    uni = normalize_universe(universe)
    Session = _sync_session_factory()
    with Session() as db:
        rows = db.execute(
            select(
                FactorCrossSectionValue.trade_date,
                func.count().label("n_rows"),
                func.count(func.distinct(FactorCrossSectionValue.factor_id)).label("n_factors"),
                func.count(func.distinct(FactorCrossSectionValue.symbol)).label("n_symbols"),
            )
            .where(
                FactorCrossSectionValue.trade_date >= start,
                FactorCrossSectionValue.trade_date <= end,
                FactorCrossSectionValue.universe == uni,
            )
            .group_by(FactorCrossSectionValue.trade_date)
            .order_by(FactorCrossSectionValue.trade_date)
        ).all()
    by_date = {
        r[0].isoformat(): {"rows": int(r[1]), "factors": int(r[2]), "symbols": int(r[3])}
        for r in rows
    }
    expected_days = [d.isoformat() for d in trading_days_between(start, end)]
    missing = [d for d in expected_days if d not in by_date]
    return {
        "universe": uni,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days_with_data": len(by_date),
        "expected_trading_days": len(expected_days),
        "missing_dates": missing,
        "by_date": by_date,
    }


def purge_thin_cross_sections_sync(
    *,
    start: date,
    end: date,
    universe: str,
    max_symbols: int = MIN_CROSS_SECTION_SYMBOLS - 1,
) -> dict[str, Any]:
    """Delete cached cross-sections where distinct symbols per day <= max_symbols (stub poison)."""
    from sqlalchemy import delete

    uni = normalize_universe(universe)
    Session = _sync_session_factory()
    purged_dates: list[str] = []
    with Session() as db:
        rows = db.execute(
            select(
                FactorCrossSectionValue.trade_date,
                func.count(func.distinct(FactorCrossSectionValue.symbol)).label("n_symbols"),
            )
            .where(
                FactorCrossSectionValue.trade_date >= start,
                FactorCrossSectionValue.trade_date <= end,
                FactorCrossSectionValue.universe == uni,
            )
            .group_by(FactorCrossSectionValue.trade_date)
        ).all()
        for trade_date, n_symbols in rows:
            if int(n_symbols) <= max_symbols:
                db.execute(
                    delete(FactorCrossSectionValue).where(
                        FactorCrossSectionValue.trade_date == trade_date,
                        FactorCrossSectionValue.universe == uni,
                    )
                )
                purged_dates.append(trade_date.isoformat())
        db.commit()
    return {
        "universe": uni,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "max_symbols": max_symbols,
        "purged_dates": purged_dates,
        "purged_days": len(purged_dates),
    }


def run_backfill(
    *,
    start: date,
    end: date,
    universe: str = "csi300",
    factor_ids: list[str] | None = None,
    reset_checkpoint: bool = False,
    checkpoint_path: Path | None = None,
) -> dict[str, Any]:
    """Backfill factor cross-sections for [start, end] using preload_factor_panels."""
    cp_path = checkpoint_path or CHECKPOINT_PATH
    if reset_checkpoint and cp_path.is_file():
        cp_path.unlink(missing_ok=True)
    ckpt = load_checkpoint(cp_path)
    done_set = set(ckpt.get("done_dates") or [])
    failed: dict[str, str] = dict(ckpt.get("failed") or {})

    uni = normalize_universe(universe)
    factors = load_valid_factors_sync(factor_ids=factor_ids, limit=100 if not factor_ids else 500)
    if not factors:
        return {"ok": False, "error": "no valid factors", "universe": uni}

    all_days = trading_days_between(start, end)
    pending = [d for d in all_days if d.isoformat() not in done_set]
    sched_log.info(
        "factor_cs backfill: %s→%s universe=%s factors=%s pending_days=%s",
        start,
        end,
        uni,
        len(factors),
        len(pending),
    )

    skipped: list[dict[str, str]] = []
    if not pending:
        stats = coverage_stats_sync(start=start, end=end, universe=uni)
        return {
            "ok": True,
            "skipped_all": True,
            "factors": len(factors),
            "coverage": stats,
            "checkpoint": str(cp_path),
        }

    # Batch preload entire remaining window (reuse single OHLCV pull + batched expressions).
    win_start = min(pending)
    win_end = max(pending)
    try:
        panels = compute_cross_sections_via_preload(
            factors, start=win_start, end=win_end, universe=uni
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("factor_cs backfill preload failed")
        return {"ok": False, "error": str(exc), "universe": uni}

    written_total = 0
    for d in pending:
        day_key = d.isoformat()
        try:
            day_cs = extract_day_cross_section(panels, trade_date=d)
            non_empty = {fid: cs for fid, cs in day_cs.items() if cs}
            max_syms = max((len(cs) for cs in non_empty.values()), default=0)
            if not non_empty:
                msg = "all factors empty for day"
                failed[day_key] = msg
                skipped.append({"date": day_key, "reason": msg})
                sched_log.warning("factor_cs backfill skip %s: %s", day_key, msg)
            elif max_syms < MIN_CROSS_SECTION_SYMBOLS:
                msg = (
                    f"insufficient symbols (max={max_syms}, need>={MIN_CROSS_SECTION_SYMBOLS}); "
                    "check QLIB_DATA_DIR and scripts/qlib_data_build.py"
                )
                failed[day_key] = msg
                skipped.append({"date": day_key, "reason": msg})
                sched_log.warning("factor_cs backfill skip %s: %s", day_key, msg)
            else:
                n = _upsert_cross_sections_sync(non_empty, trade_date=d, universe=uni)
                written_total += n
                done_set.add(day_key)
                failed.pop(day_key, None)
            save_checkpoint({"done_dates": sorted(done_set), "failed": failed}, cp_path)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            failed[day_key] = msg
            skipped.append({"date": day_key, "reason": msg})
            sched_log.warning("factor_cs backfill skip %s: %s", day_key, msg)
            save_checkpoint({"done_dates": sorted(done_set), "failed": failed}, cp_path)

    stats = coverage_stats_sync(start=start, end=end, universe=uni)
    return {
        "ok": True,
        "factors": len(factors),
        "days_processed": len(pending),
        "rows_written": written_total,
        "skipped": skipped,
        "failed_dates": dict(failed),
        "coverage": stats,
        "checkpoint": str(cp_path),
    }
