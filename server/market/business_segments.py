"""Business segment fetch, normalize, backfill (EM primary + failover)."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd
import requests
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from server.market.failover import SourceSpec, run_chain
from server.market.qlib_pipeline import resolve_universe
from server.market.stock_daily_backfill import (
    _sync_session_factory,
    load_checkpoint,
    save_checkpoint,
)
from server.market.symbol_sources import normalize_symbol
from server.storage.models import BusinessSegment

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

ROOT = Path(__file__).resolve().parents[2]
CHECKPOINT_PATH = ROOT / "data" / "backfill_business_segments.checkpoint.json"
MIN_SYMBOL_INTERVAL_S = 0.35

_rate_lock = threading.Lock()
_last_fetch_mono = 0.0

SEGMENT_TYPE_MAP = {
    "按产品分类": "product",
    "按行业分类": "industry",
    "按地区分类": "region",
    "1": "industry",
    "2": "product",
    "3": "region",
}

EM_COLUMNS = {
    "报告日期": "report_date",
    "分类类型": "segment_type_raw",
    "主营构成": "segment_name",
    "主营收入": "revenue",
    "收入比例": "revenue_pct",
    "毛利率": "gross_margin",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def to_em_market_code(symbol: str) -> str:
    s = normalize_symbol(symbol)
    if s.startswith("6"):
        return f"SH{s}"
    if s.startswith(("4", "8")):
        return f"BJ{s}"
    return f"SZ{s}"


def _throttle() -> None:
    global _last_fetch_mono
    with _rate_lock:
        now = time.monotonic()
        wait = MIN_SYMBOL_INTERVAL_S - (now - _last_fetch_mono)
        if wait > 0:
            time.sleep(wait)
        _last_fetch_mono = time.monotonic()


def _parse_em_dataframe(df: pd.DataFrame, *, source: str) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    rows: list[dict[str, Any]] = []
    for _, r in df.iterrows():
        try:
            rd = r.get("报告日期")
            if rd is None or (isinstance(rd, float) and pd.isna(rd)):
                continue
            if isinstance(rd, date):
                report_period = rd
            else:
                report_period = pd.to_datetime(str(rd)[:10]).date()
            raw_type = str(r.get("分类类型") or "").strip()
            seg_type = SEGMENT_TYPE_MAP.get(raw_type, "product")
            name = str(r.get("主营构成") or "").strip()
            if not name:
                continue
            rev = r.get("主营收入")
            rev_f = float(rev) if rev is not None and rev == rev else None
            pct = r.get("收入比例")
            pct_f = float(pct) * 100.0 if pct is not None and pct == pct else None
            gm = r.get("毛利率")
            gm_f = float(gm) if gm is not None and gm == gm else None
            if rev_f is None and pct_f is None:
                continue
            rows.append(
                {
                    "report_period": report_period,
                    "segment_type": seg_type,
                    "segment_name": name[:256],
                    "revenue": rev_f,
                    "revenue_pct": pct_f,
                    "gross_margin": gm_f,
                    "source": source,
                }
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("business_segments parse row skip: %s", exc)
            continue
    return rows


def _fetch_em_akshare(symbol: str) -> list[dict[str, Any]]:
    import akshare as ak

    code = to_em_market_code(symbol)
    df = ak.stock_zygc_em(symbol=code)
    return _parse_em_dataframe(df, source="em.akshare")


def _fetch_em_direct(symbol: str) -> list[dict[str, Any]]:
    code = to_em_market_code(symbol)
    _throttle()
    url = "https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax"
    r = requests.get(url, params={"code": code}, timeout=20)
    r.raise_for_status()
    data = r.json()
    if "zygcfx" not in data:
        raise KeyError(data.get("message") or "zygcfx missing")
    df = pd.DataFrame(data["zygcfx"])
    df.rename(
        columns={
            "REPORT_DATE": "报告日期",
            "MAINOP_TYPE": "分类类型",
            "ITEM_NAME": "主营构成",
            "MAIN_BUSINESS_INCOME": "主营收入",
            "MBI_RATIO": "收入比例",
            "GROSS_RPOFIT_RATIO": "毛利率",
        },
        inplace=True,
    )
    df["分类类型"] = df["分类类型"].map(
        {"1": "按行业分类", "2": "按产品分类", "3": "按地区分类"}
    )
    df["报告日期"] = pd.to_datetime(df["报告日期"], errors="coerce").dt.date
    return _parse_em_dataframe(df, source="em.direct")


def _fetch_ths_intro(symbol: str) -> dict[str, Any] | None:
    import akshare as ak

    sym = normalize_symbol(symbol)
    df = ak.stock_zyjs_ths(symbol=sym)
    if df is None or df.empty:
        return None
    row = df.iloc[0].to_dict()
    return {
        "source": "ths.intro",
        "business_text": str(row.get("主营业务") or row.get("经营范围") or "")[:2000],
        "raw": {str(k): str(v)[:500] for k, v in row.items()},
    }


def fetch_business_segments(symbol: str) -> tuple[list[dict[str, Any]], str, dict[str, Any]]:
    """Return (segment_rows, winning_source, meta)."""
    sym = normalize_symbol(symbol)
    meta: dict[str, Any] = {"symbol": sym}
    segments: list[dict[str, Any]] = []
    source = ""

    specs = [
        SourceSpec(id="em.akshare", source_tag="em.akshare", timeout_s=25.0, run=lambda: _fetch_em_akshare(sym)),
        SourceSpec(id="em.direct", source_tag="em.direct", timeout_s=25.0, run=lambda: _fetch_em_direct(sym)),
    ]
    try:
        segments, source = run_chain(f"business_segments:{sym}", specs)
    except Exception as exc:  # noqa: BLE001
        meta["fetch_error"] = str(exc)[:240]

    if not segments:
        intro = None
        try:
            intro = _fetch_ths_intro(sym)
        except Exception as exc:  # noqa: BLE001
            meta["ths_error"] = str(exc)[:200]
        if intro:
            meta["business_intro"] = intro
            source = intro["source"]
        return [], source, meta

    return segments, source, meta


def _filter_periods(rows: list[dict[str, Any]], *, periods: int) -> list[dict[str, Any]]:
    if not rows or periods <= 0:
        return rows
    dates = sorted({r["report_period"] for r in rows}, reverse=True)
    keep = set(dates[: max(1, periods)])
    return [r for r in rows if r["report_period"] in keep]


def _upsert_segments_sync(symbol: str, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    sym = normalize_symbol(symbol)
    Session = _sync_session_factory()
    payload: list[dict[str, Any]] = []
    for r in rows:
        payload.append(
            {
                "id": uuid4().hex,
                "symbol": sym,
                "report_period": r["report_period"],
                "segment_type": r["segment_type"],
                "segment_name": r["segment_name"],
                "revenue": r.get("revenue"),
                "revenue_pct": r.get("revenue_pct"),
                "gross_margin": r.get("gross_margin"),
                "source": r["source"],
                "meta": {},
            }
        )
    with Session() as db:
        for i in range(0, len(payload), 200):
            part = payload[i : i + 200]
            stmt = pg_insert(BusinessSegment).values(part)
            stmt = stmt.on_conflict_do_update(
                constraint="uq_business_segments_key",
                set_={
                    "revenue": stmt.excluded.revenue,
                    "revenue_pct": stmt.excluded.revenue_pct,
                    "gross_margin": stmt.excluded.gross_margin,
                    "updated_at": func.now(),
                },
            )
            db.execute(stmt)
        db.commit()
    return len(payload)


def _fetch_one(symbol: str, *, periods: int) -> dict[str, Any]:
    _throttle()
    rows, source, meta = fetch_business_segments(symbol)
    rows = _filter_periods(rows, periods=periods)
    if rows:
        n = _upsert_segments_sync(symbol, rows)
        return {"ok": True, "source": source, "rows": n, "meta": meta}
    if meta.get("business_intro"):
        return {"ok": True, "source": source, "rows": 0, "partial": True, "meta": meta}
    return {"ok": False, "source": source or "none", "error": meta.get("fetch_error") or "no data", "meta": meta}


def run_backfill(
    *,
    universe: str = "all",
    periods: int = 4,
    reset_checkpoint: bool = False,
    checkpoint_path: Path | None = None,
    symbols: list[str] | None = None,
) -> dict[str, Any]:
    cp_path = checkpoint_path or CHECKPOINT_PATH
    if reset_checkpoint and cp_path.is_file():
        cp_path.unlink(missing_ok=True)
    ckpt = load_checkpoint(cp_path)
    done_set = set(ckpt.get("done") or [])
    failed: dict[str, str] = dict(ckpt.get("failed") or {})
    source_counts: dict[str, int] = dict(ckpt.get("source_counts") or {})

    codes = [normalize_symbol(c) for c in (symbols or resolve_universe(universe))]
    pending = [c for c in codes if c not in done_set]
    ok_n = 0
    partial_n = 0
    fail_n = 0

    sched_log.info(
        "business_segments backfill universe=%s total=%d pending=%d periods=%d",
        universe,
        len(codes),
        len(pending),
        periods,
    )

    for sym in pending:
        try:
            res = _fetch_one(sym, periods=periods)
            if res.get("ok"):
                ok_n += 1
                done_set.add(sym)
                failed.pop(sym, None)
                src = str(res.get("source") or "unknown")
                source_counts[src] = int(source_counts.get(src) or 0) + 1
                if res.get("partial"):
                    partial_n += 1
            else:
                fail_n += 1
                failed[sym] = str(res.get("error") or "fail")[:240]
                sched_log.warning("business_segments skip %s: %s", sym, failed[sym])
        except Exception as exc:  # noqa: BLE001
            fail_n += 1
            failed[sym] = str(exc)[:240]
            sched_log.warning("business_segments skip %s: %s", sym, exc)
        save_checkpoint(
            {
                "done": sorted(done_set),
                "failed": failed,
                "source_counts": source_counts,
                "universe": universe,
                "periods": periods,
            },
            cp_path,
        )

    coverage = len(done_set) / max(1, len(codes))
    unexpected = [s for s, n in source_counts.items() if s.startswith("ths") and n > len(codes) * 0.5]
    result = {
        "ok": True,
        "universe": universe,
        "periods": periods,
        "total": len(codes),
        "success": len(done_set),
        "new_ok": ok_n,
        "partial_text_only": partial_n,
        "new_fail": fail_n,
        "coverage_pct": round(coverage * 100, 2),
        "source_counts": source_counts,
        "failed": dict(failed),
        "checkpoint": str(cp_path),
        "unexpected_source_warning": unexpected or None,
    }
    if coverage < 0.95 and universe == "csi300":
        sched_log.warning("business_segments coverage below 95%%: %.1f%%", coverage * 100)
    if unexpected:
        sched_log.warning("business_segments unexpected source dominance: %s", unexpected)
    sched_log.info("business_segments backfill done %s", json.dumps(result, ensure_ascii=False))
    return result


def run_incremental_update(*, universe: str = "all", periods: int = 1) -> dict[str, Any]:
    """Scheduler: latest report period only, all symbols."""
    return run_backfill(universe=universe, periods=periods, reset_checkpoint=False)


async def load_latest_segments(symbol: str) -> dict[str, Any]:
    """Latest report period segments for overview / consult."""
    from server.storage.db import get_session_factory

    sym = normalize_symbol(symbol)
    gf = get_session_factory()
    async with gf() as db:
        latest = (
            await db.execute(
                select(func.max(BusinessSegment.report_period)).where(BusinessSegment.symbol == sym)
            )
        ).scalar()
        if latest is None:
            return {"ok": False, "symbol": sym, "items": [], "source": None}
        rows = (
            await db.execute(
                select(BusinessSegment)
                .where(
                    BusinessSegment.symbol == sym,
                    BusinessSegment.report_period == latest,
                )
                .order_by(BusinessSegment.revenue_pct.desc().nullslast())
            )
        ).scalars().all()
    items = [
        {
            "segment_type": r.segment_type,
            "segment_name": r.segment_name,
            "revenue": r.revenue,
            "revenue_pct": r.revenue_pct,
            "gross_margin": r.gross_margin,
            "source": r.source,
        }
        for r in rows
    ]
    src = rows[0].source if rows else None
    return {
        "ok": bool(items),
        "symbol": sym,
        "report_period": latest.isoformat() if latest else None,
        "items": items,
        "source": src,
        "updated_at": rows[0].updated_at.isoformat() if rows and rows[0].updated_at else None,
        "production_note": "免费源无结构化产销量；本区块仅含主营构成",
    }


def summarize_for_consult(symbol: str, payload: dict[str, Any]) -> str:
    if not payload.get("ok") or not payload.get("items"):
        return f"{symbol} 主营构成：库内暂无"
    period = payload.get("report_period") or "?"
    src = payload.get("source") or "?"
    parts: list[str] = []
    for it in (payload.get("items") or [])[:5]:
        if it.get("segment_type") != "product":
            continue
        name = it.get("segment_name") or "?"
        pct = it.get("revenue_pct")
        pct_s = f"{pct:.1f}%" if pct is not None else "?"
        parts.append(f"{name}({pct_s})")
    if not parts:
        for it in (payload.get("items") or [])[:3]:
            name = it.get("segment_name") or "?"
            pct = it.get("revenue_pct")
            pct_s = f"{pct:.1f}%" if pct is not None else "?"
            parts.append(f"{name}({pct_s})")
    return f"{symbol} 主营({period}, {src}): " + "、".join(parts)
