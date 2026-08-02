"""Minute-bar fetchers (THS / Tencent / EM) + upsert + daily job helpers.

Periods stored as '5' | '30' | '60'. Volume unit: 手. Amount unit: 元.

Sources:
  - minute.ths  — d.10jqka.com.cn/v6/line (30/60 historical, year-segmented)
  - minute.tx   — ifzq.gtimg.cn mkline (m5/m30 daily, ≤320 bars)
  - minute.em   — akshare stock_zh_a_hist_min_em (fallback)
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from server.market.symbol_sources import normalize_symbol, to_em_symbol_dot, to_prefixed
from server.research.freshness import append_status_history
from server.storage.db import get_session_factory
from server.storage.models import (
    DataSourceStatus,
    MinuteBarsBackfillProgress,
    StockDaily,
    StockMinuteBar,
    StockSnapshot,
)

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

CN_TZ = ZoneInfo("Asia/Shanghai")

SOURCE_THS = "minute.ths"
SOURCE_TX = "minute.tx"
SOURCE_EM = "minute.em"

PERIODS = frozenset({"5", "30", "60"})

# THS v6 line period codes (unadjusted)
_THS_PERIOD_CODE = {"30": "40", "60": "50"}

_THS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://stockpage.10jqka.com.cn/",
}
_TX_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AlphaFlow/1.0)",
    "Referer": "https://gu.qq.com/",
}

_THS_RATE_S = 0.3
_JSONP_RE = re.compile(r"\((\{.*\})\)\s*$", re.S)

EXPECTED_BARS_30M = 8
EXPECTED_BARS_5M = 48
RETENTION_5M_MONTHS = 6

BarTuple = tuple[datetime, float, float, float, float, float, float | None]


def _now_utc() -> datetime:
    from datetime import timezone

    return datetime.now(timezone.utc)


def _f(v: Any) -> float | None:
    try:
        if v is None or v == "" or str(v) in ("-", "--", "None", "nan", "NaN"):
            return None
        x = float(v)
        if x != x:
            return None
        return x
    except (TypeError, ValueError):
        return None


def to_ths_line_code(symbol: str) -> str:
    """THS hs_/sz_/bj_ prefix used by d.10jqka.com.cn/v6/line."""
    code = normalize_symbol(symbol)
    pref = to_prefixed(code)
    if pref.startswith("sh"):
        return f"hs_{code}"
    if pref.startswith("bj"):
        return f"bj_{code}"
    return f"sz_{code}"


def _parse_ts_compact(raw: str) -> datetime | None:
    """Parse YYYYMMDDHHMM or YYYY-MM-DD HH:MM[:SS]."""
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if re.fullmatch(r"\d{12}", s):
            return datetime.strptime(s, "%Y%m%d%H%M")
        if re.fullmatch(r"\d{14}", s):
            return datetime.strptime(s[:12], "%Y%m%d%H%M")
        if " " in s:
            return datetime.strptime(s[:16], "%Y-%m-%d %H:%M")
        if "-" in s and len(s) >= 10:
            return datetime.strptime(s[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return None


def _strip_jsonp(text: str) -> dict[str, Any]:
    m = _JSONP_RE.search(text or "")
    if not m:
        raise RuntimeError("ths response not JSONP")
    import json

    obj = json.loads(m.group(1))
    if not isinstance(obj, dict):
        raise RuntimeError("ths JSONP payload not object")
    return obj


def _parse_ths_data_blob(data: str) -> list[BarTuple]:
    """THS row: date,open,high,low,close,volume(股),amount(元),..."""
    out: list[BarTuple] = []
    if not data:
        return out
    for part in str(data).split(";"):
        part = part.strip()
        if not part:
            continue
        cols = part.split(",")
        if len(cols) < 6:
            continue
        ts = _parse_ts_compact(cols[0])
        if ts is None:
            continue
        o, h, l, c = _f(cols[1]), _f(cols[2]), _f(cols[3]), _f(cols[4])
        vol_shares = _f(cols[5])
        amt = _f(cols[6]) if len(cols) > 6 else None
        if None in (o, h, l, c) or vol_shares is None:
            continue
        vol_hands = float(vol_shares) / 100.0
        out.append((ts, float(o), float(h), float(l), float(c), vol_hands, amt))
    return out


def fetch_minute_bars_ths(
    symbol: str,
    period: str,
    start: date | None = None,
    end: date | None = None,
    *,
    rate_s: float = _THS_RATE_S,
) -> list[BarTuple]:
    """Fetch 30/60m history from THS v6 line (year-segmented + 0.3s rate limit)."""
    period = str(period)
    if period not in ("30", "60"):
        raise ValueError(f"THS only supports period 30/60, got {period}")
    ths_p = _THS_PERIOD_CODE[period]
    code = to_ths_line_code(symbol)
    start = start or (date.today() - timedelta(days=100))
    end = end or date.today()
    if end < start:
        start, end = end, start

    years = list(range(start.year, end.year + 1))
    bars: list[BarTuple] = []
    with httpx.Client(timeout=25.0, headers=_THS_HEADERS, follow_redirects=True) as client:
        # Probe all.js for sortYear (optional); always pull year files
        meta_url = f"https://d.10jqka.com.cn/v6/line/{code}/{ths_p}/all.js"
        try:
            mr = client.get(meta_url)
            time.sleep(rate_s)
            if mr.status_code == 200 and mr.text:
                meta = _strip_jsonp(mr.text)
                sort_year = meta.get("sortYear") or []
                if isinstance(sort_year, list) and sort_year:
                    years = sorted(
                        {
                            int(y[0]) if isinstance(y, (list, tuple)) else int(y)
                            for y in sort_year
                            if y is not None
                        }
                    )
                    years = [y for y in years if start.year <= y <= end.year] or years
        except Exception as exc:  # noqa: BLE001
            logger.debug("ths all.js meta skip %s: %s", code, exc)

        for y in years:
            url = f"https://d.10jqka.com.cn/v6/line/{code}/{ths_p}/{y}.js"
            try:
                r = client.get(url)
                time.sleep(rate_s)
                if r.status_code != 200 or not r.text:
                    continue
                obj = _strip_jsonp(r.text)
                chunk = _parse_ths_data_blob(str(obj.get("data") or ""))
                bars.extend(chunk)
            except Exception as exc:  # noqa: BLE001
                logger.warning("ths year fetch fail %s %s: %s", code, y, exc)
                continue

    # Filter window (inclusive by calendar date)
    filtered = [b for b in bars if start <= b[0].date() <= end]
    # Dedup by ts
    by_ts: dict[datetime, BarTuple] = {b[0]: b for b in filtered}
    return [by_ts[k] for k in sorted(by_ts)]


def _tx_amount(o: float, h: float, l: float, c: float, vol_hands: float) -> float:
    """TX field[7] is turnover bp, not amount — estimate 成交额=量(手)×100×均价."""
    avg = (o + h + l + c) / 4.0
    return float(vol_hands) * 100.0 * avg


def fetch_minute_bars_tx(symbol: str, period: str) -> list[BarTuple]:
    """Fetch recent m5/m30 from Tencent mkline (≤320 bars)."""
    period = str(period)
    if period not in ("5", "30"):
        raise ValueError(f"TX mkline supports period 5/30, got {period}")
    pref = to_prefixed(symbol)
    mk = "m5" if period == "5" else "m30"
    url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={pref},{mk},,320"
    with httpx.Client(timeout=15.0, headers=_TX_HEADERS, follow_redirects=True) as client:
        r = client.get(url)
        r.raise_for_status()
        payload = r.json()
    node = ((payload or {}).get("data") or {}).get(pref) or {}
    rows = node.get(mk) or []
    out: list[BarTuple] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        ts = _parse_ts_compact(str(row[0]))
        if ts is None:
            continue
        o, c, h, l = _f(row[1]), _f(row[2]), _f(row[3]), _f(row[4])
        vol = _f(row[5])
        if None in (o, c, h, l) or vol is None:
            continue
        amt = _tx_amount(float(o), float(h), float(l), float(c), float(vol))
        out.append((ts, float(o), float(h), float(l), float(c), float(vol), amt))
    if not out:
        raise RuntimeError(f"empty TX mkline {pref} {mk}")
    return out


def fetch_minute_bars_em(
    symbol: str,
    period: str,
    start: date | None = None,
    end: date | None = None,
) -> list[BarTuple]:
    """Eastmoney minute hist via akshare (fallback)."""
    import akshare as ak

    period = str(period)
    period_map = {"5": "5", "30": "30", "60": "60"}
    if period not in period_map:
        raise ValueError(f"EM supports 5/30/60, got {period}")
    end = end or date.today()
    start = start or (end - timedelta(days=5))
    sym = to_em_symbol_dot(symbol)
    df = ak.stock_zh_a_hist_min_em(
        symbol=normalize_symbol(symbol),
        start_date=f"{start.isoformat()} 09:30:00",
        end_date=f"{end.isoformat()} 15:00:00",
        period=period_map[period],
        adjust="",
    )
    if df is None or getattr(df, "empty", True):
        raise RuntimeError(f"empty EM min hist {sym}")
    out: list[BarTuple] = []
    # columns vary: 时间/开盘/收盘/最高/最低/成交量/成交额
    cols = {str(c): c for c in df.columns}
    tcol = cols.get("时间") or list(df.columns)[0]
    for _, row in df.iterrows():
        ts = _parse_ts_compact(str(row[tcol]))
        if ts is None:
            try:
                ts = datetime.fromisoformat(str(row[tcol])[:19])
            except ValueError:
                continue
        o = _f(row.get("开盘") if "开盘" in df.columns else row.iloc[1])
        c = _f(row.get("收盘") if "收盘" in df.columns else row.iloc[2])
        h = _f(row.get("最高") if "最高" in df.columns else row.iloc[3])
        l = _f(row.get("最低") if "最低" in df.columns else row.iloc[4])
        vol = _f(row.get("成交量") if "成交量" in df.columns else row.iloc[5])
        amt = _f(row.get("成交额") if "成交额" in df.columns else None)
        if None in (o, h, l, c) or vol is None:
            continue
        # EM 成交量 often 手 already for min_em
        out.append((ts, float(o), float(h), float(l), float(c), float(vol), amt))
    if not out:
        raise RuntimeError(f"parsed 0 EM bars {sym}")
    return out


async def _upsert_source_status(
    source: str,
    *,
    status: str,
    note: str,
    success: bool = False,
    fail_delta: int = 0,
) -> None:
    now = _now_utc()
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(DataSourceStatus, source)
        if row is None:
            detail: dict[str, Any] = {"consecutive_failures": 0 if success else max(1, fail_delta)}
            if not success:
                detail["last_error"] = note[:500]
            row = DataSourceStatus(
                source=source,
                category="quote",
                last_success_at=now if success else None,
                last_data_asof=now if success else None,
                threshold_min=24 * 60,
                status=status,
                detail=append_status_history(
                    detail,
                    now=now,
                    status=status,
                    last_success_at=now if success else None,
                    last_data_asof=now if success else None,
                    note=note,
                ),
            )
            db.add(row)
        else:
            detail = dict(row.detail or {})
            streak = int(detail.get("consecutive_failures") or 0)
            if success:
                streak = 0
            else:
                streak = streak + max(1, fail_delta)
            detail["consecutive_failures"] = streak
            if not success:
                detail["last_error"] = note[:500]
            row.category = "quote"
            row.status = "down" if streak >= 3 and not success else status
            if success:
                row.last_success_at = now
                row.last_data_asof = now
            row.detail = append_status_history(
                detail,
                now=now,
                status=row.status,
                last_success_at=row.last_success_at,
                last_data_asof=row.last_data_asof,
                note=note,
            )
            row.updated_at = now
        await db.commit()


async def record_source_ok(source: str, note: str = "ok") -> None:
    await _upsert_source_status(source, status="fresh", note=note, success=True)


async def record_source_fail(source: str, error: str) -> None:
    await _upsert_source_status(source, status="stale", note=error, success=False, fail_delta=1)


def bars_to_rows(
    symbol: str,
    period: str,
    bars: list[BarTuple],
    *,
    source: str,
) -> list[dict[str, Any]]:
    sym = normalize_symbol(symbol)
    out: list[dict[str, Any]] = []
    for ts, o, h, l, c, vol, amt in bars:
        out.append(
            {
                "symbol": sym,
                "period": str(period),
                "ts": ts,
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": float(vol),
                "amount": float(amt) if amt is not None else None,
                "source": source[:32],
            }
        )
    return out


async def upsert_minute_bars(rows: list[dict[str, Any]], *, chunk: int = 800) -> int:
    if not rows:
        return 0
    factory = get_session_factory()
    written = 0
    async with factory() as db:
        for i in range(0, len(rows), chunk):
            part = rows[i : i + chunk]
            stmt = pg_insert(StockMinuteBar).values(part)
            stmt = stmt.on_conflict_do_update(
                constraint="uq_stock_minute_bars_sym_period_ts",
                set_={
                    "open": stmt.excluded.open,
                    "high": stmt.excluded.high,
                    "low": stmt.excluded.low,
                    "close": stmt.excluded.close,
                    "volume": stmt.excluded.volume,
                    "amount": stmt.excluded.amount,
                    "source": stmt.excluded.source,
                },
            )
            await db.execute(stmt)
            written += len(part)
        await db.commit()
    return written


async def list_universe_symbols() -> list[str]:
    """Prefer stock_daily latest day, else snapshots."""
    factory = get_session_factory()
    async with factory() as db:
        max_d = (await db.execute(select(func.max(StockDaily.trade_date)))).scalar_one_or_none()
        if max_d is not None:
            rows = (
                await db.execute(
                    select(StockDaily.symbol).where(StockDaily.trade_date == max_d).distinct()
                )
            ).scalars().all()
            codes = sorted({normalize_symbol(s) for s in rows if s})
            if len(codes) >= 100:
                return codes
        rows = (await db.execute(select(StockSnapshot.symbol))).scalars().all()
        codes = sorted({normalize_symbol(s) for s in rows if s})
        if codes:
            return codes
    # Last resort
    from server.market.qlib_pipeline import resolve_universe

    return [normalize_symbol(s) for s in resolve_universe("all")]


def _filter_bars_on_date(bars: list[BarTuple], day: date) -> list[BarTuple]:
    return [b for b in bars if b[0].date() == day]


def fetch_minute_bars_daily(
    symbol: str,
    period: str,
) -> tuple[list[BarTuple], str]:
    """Daily path: TX first, EM fallback. Returns (bars, source_tag)."""
    errors: list[str] = []
    try:
        return fetch_minute_bars_tx(symbol, period), SOURCE_TX
    except Exception as exc:  # noqa: BLE001
        errors.append(f"tx:{exc}")
    try:
        bars = fetch_minute_bars_em(symbol, period)
        return bars, SOURCE_EM
    except Exception as exc:  # noqa: BLE001
        errors.append(f"em:{exc}")
    raise RuntimeError("; ".join(errors) or "all minute sources failed")


async def ingest_symbol_day_tx(
    symbol: str,
    *,
    trade_date: date | None = None,
    periods: tuple[str, ...] = ("5", "30"),
) -> dict[str, Any]:
    """Pull TX (EM fallback) m5/m30 and upsert bars for one symbol."""
    td = trade_date
    written = 0
    errors: list[str] = []
    sources: list[str] = []
    for period in periods:
        try:
            bars, src = await asyncio.to_thread(fetch_minute_bars_daily, symbol, period)
            if td is not None:
                bars = _filter_bars_on_date(bars, td)
            rows = bars_to_rows(symbol, period, bars, source=src)
            written += await upsert_minute_bars(rows)
            sources.append(src)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{period}:{exc}")
    if errors and written == 0:
        raise RuntimeError("; ".join(errors))
    return {
        "symbol": normalize_symbol(symbol),
        "written": written,
        "errors": errors,
        "sources": sources,
    }


async def probe_minute_bars_ready(
    *,
    trade_date: date,
    universe: str = "all",
    sample_size: int = 5,
    min_bars: int = 40,
) -> dict[str, Any]:
    """Probe whether intraday minute bars are available for trade_date (monitor check)."""
    import random

    symbols = await list_universe_symbols()
    if not symbols:
        return {
            "ready": False,
            "trade_date": trade_date.isoformat(),
            "message": "empty universe",
            "sample_size": 0,
        }
    n = min(max(1, sample_size), len(symbols))
    sample = symbols if len(symbols) <= n else random.sample(symbols, n)
    hits: list[dict[str, Any]] = []
    for sym in sample:
        try:
            bars, src = await asyncio.to_thread(fetch_minute_bars_daily, sym, "5")
            day_bars = _filter_bars_on_date(bars, trade_date)
            hits.append(
                {
                    "symbol": sym,
                    "bars": len(day_bars),
                    "source": src,
                    "ok": len(day_bars) >= min_bars,
                }
            )
        except Exception as exc:  # noqa: BLE001
            hits.append({"symbol": sym, "bars": 0, "error": str(exc), "ok": False})
    ok_n = sum(1 for h in hits if h.get("ok"))
    ready = ok_n >= max(1, (n + 1) // 2)
    first_ready_at = datetime.now(CN_TZ).isoformat() if ready else None
    return {
        "ready": ready,
        "trade_date": trade_date.isoformat(),
        "universe": universe,
        "sample_size": n,
        "min_bars": min_bars,
        "hits": hits,
        "ok_samples": ok_n,
        "first_ready_at": first_ready_at,
        "message": "minute bars ready" if ready else f"only {ok_n}/{n} samples ready",
    }


async def run_minute_bars_job(
    *,
    trade_date: date | None = None,
    periods: tuple[str, ...] = ("5", "30"),
    limit: int | None = None,
    monitor_id: str | None = None,
    resume_from: int = 0,
    commit_every: int | None = None,
) -> dict[str, Any]:
    """Full-market daily ingest from Tencent (5m + 30m) with segmented commit + resume."""
    from server.config import get_settings
    from server.market.capital_flow import resolve_trade_date

    settings = get_settings()
    ce = max(1, int(commit_every or settings.replay_commit_every))
    td = await resolve_trade_date(trade_date)
    t0 = time.perf_counter()
    ready_at: str | None = None

    retained = 0
    if datetime.now(CN_TZ).day == 1:
        retained = await cleanup_old_5m_bars()

    symbols = await list_universe_symbols()
    if limit is not None:
        symbols = symbols[: max(0, int(limit))]
    total = len(symbols)
    start_idx = max(0, int(resume_from))
    ok = 0
    fail = 0
    written = 0
    tx_fail = 0
    for i, sym in enumerate(symbols[start_idx:], start_idx + 1):
        try:
            res = await ingest_symbol_day_tx(sym, trade_date=td, periods=periods)
            written += int(res.get("written") or 0)
            ok += 1
            if ready_at is None and int(res.get("written") or 0) > 0:
                ready_at = datetime.now(CN_TZ).isoformat()
        except Exception as exc:  # noqa: BLE001
            fail += 1
            tx_fail += 1
            if fail <= 8:
                logger.warning("minute_bars fail %s: %s", sym, exc)
        if i % 200 == 0 or i % ce == 0:
            sched_log.info("minute_bars progress %d/%d ok=%d fail=%d", i, total, ok, fail)
        if monitor_id and (i % ce == 0 or i == total):
            from server.scheduler.monitors import update_monitor_progress

            await update_monitor_progress(
                monitor_id,
                {
                    "resume_from": i,
                    "ingest_ok": ok,
                    "ingest_fail": fail,
                    "written": written,
                    "trade_date": td.isoformat(),
                },
            )

    if tx_fail == 0:
        await record_source_ok(SOURCE_TX, note=f"day={td} ok={ok}/{total}")
    else:
        await record_source_fail(SOURCE_TX, error=f"day={td} fail={fail}/{total}")

    coverage = (ok / total) if total else 0.0
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    sched_log.info(
        "minute_bars complete td=%s ready_at=%s done_at=%s elapsed_ms=%s ok=%d/%d",
        td.isoformat(),
        ready_at,
        datetime.now(CN_TZ).isoformat(),
        elapsed_ms,
        ok,
        total,
    )
    return {
        "trade_date": td.isoformat(),
        "universe": total,
        "ok": ok,
        "fail": fail,
        "written": written,
        "coverage": round(coverage, 4),
        "periods": list(periods),
        "retained_5m_deleted": retained,
        "resume_from": start_idx,
        "data_ready_at": ready_at,
        "ingest_completed_at": datetime.now(CN_TZ).isoformat(),
        "elapsed_ms": elapsed_ms,
    }


async def cleanup_old_5m_bars(*, months: int = RETENTION_5M_MONTHS) -> int:
    """Delete period='5' bars older than ``months`` (default 6)."""
    cutoff = datetime.now(CN_TZ).replace(tzinfo=None) - timedelta(days=int(months) * 31)
    factory = get_session_factory()
    async with factory() as db:
        res = await db.execute(
            delete(StockMinuteBar).where(
                StockMinuteBar.period == "5",
                StockMinuteBar.ts < cutoff,
            )
        )
        await db.commit()
        n = int(res.rowcount or 0)
    if n:
        logger.info("cleaned %d old 5m bars before %s", n, cutoff.isoformat())
    return n


async def existing_symbol_dates(period: str, start: date, end: date) -> set[tuple[str, date]]:
    """Return {(symbol, trade_date)} that already have ≥1 bar in window."""
    from sqlalchemy import Date, cast

    factory = get_session_factory()
    day_col = cast(StockMinuteBar.ts, Date).label("d")
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockMinuteBar.symbol, day_col)
                .where(
                    StockMinuteBar.period == period,
                    StockMinuteBar.ts >= datetime.combine(start, datetime.min.time()),
                    StockMinuteBar.ts
                    < datetime.combine(end + timedelta(days=1), datetime.min.time()),
                )
                .group_by(StockMinuteBar.symbol, day_col)
            )
        ).all()
    out: set[tuple[str, date]] = set()
    for sym, d in rows:
        if isinstance(d, datetime):
            d = d.date()
        out.add((normalize_symbol(sym), d))
    return out


async def set_backfill_progress(
    symbol: str,
    period: str,
    *,
    status: str,
    detail: dict[str, Any] | None = None,
) -> None:
    factory = get_session_factory()
    async with factory() as db:
        stmt = pg_insert(MinuteBarsBackfillProgress).values(
            {
                "symbol": normalize_symbol(symbol),
                "period": str(period),
                "status": status,
                "detail": dict(detail or {}),
                "updated_at": _now_utc(),
            }
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["symbol", "period"],
            set_={
                "status": stmt.excluded.status,
                "detail": stmt.excluded.detail,
                "updated_at": stmt.excluded.updated_at,
            },
        )
        await db.execute(stmt)
        await db.commit()


async def load_done_symbols(period: str) -> set[str]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(MinuteBarsBackfillProgress.symbol).where(
                    MinuteBarsBackfillProgress.period == period,
                    MinuteBarsBackfillProgress.status == "done",
                )
            )
        ).scalars().all()
    return {normalize_symbol(s) for s in rows}


def _parse_bound(s: str | None, *, end_of_day: bool = False) -> datetime | None:
    """Parse YYYY-MM-DD or ISO datetime → naive CN wall-clock datetime."""
    if not s:
        return None
    text = str(s).strip()
    try:
        if len(text) >= 19 and "T" in text[:20]:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone(CN_TZ).replace(tzinfo=None)
            return dt
        if len(text) >= 19 and text[10] == " ":
            return datetime.fromisoformat(text[:19])
        d = date.fromisoformat(text[:10])
        if end_of_day:
            return datetime(d.year, d.month, d.day, 23, 59, 59)
        return datetime(d.year, d.month, d.day, 0, 0, 0)
    except ValueError:
        return None


def _default_window_days(n: int = 5) -> tuple[datetime, datetime]:
    """Last N weekdays ending today (CN)."""
    end_d = datetime.now(CN_TZ).date()
    days: list[date] = []
    d = end_d
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    start_d = min(days) if days else end_d
    return (
        datetime(start_d.year, start_d.month, start_d.day, 0, 0, 0),
        datetime(end_d.year, end_d.month, end_d.day, 23, 59, 59),
    )


def _prev_close_from_snapshot(latest: float | None, change_pct: float | None) -> float | None:
    """Derive昨收 from snapshot latest + change_pct when no prev_close column."""
    if latest is None or change_pct is None:
        return None
    try:
        lat = float(latest)
        pct = float(change_pct)
        denom = 1.0 + pct / 100.0
        if denom == 0:
            return None
        return lat / denom
    except (TypeError, ValueError):
        return None


def _spark_points_from_ts_close(rows: list[tuple[Any, float]]) -> list[dict[str, Any]]:
    points: list[dict[str, Any]] = []
    for ts, close in rows:
        if isinstance(ts, datetime):
            t = ts.strftime("%H:%M")
        else:
            t = str(ts)[11:16] if len(str(ts)) >= 16 else str(ts)
        points.append({"t": t, "c": float(close)})
    return points


def _live_bars_to_points(bars: list[BarTuple], trade_date: date) -> list[dict[str, Any]]:
    day_rows = sorted(
        ((b[0], b[4]) for b in bars if b[0].date() == trade_date),
        key=lambda x: x[0],
    )
    return _spark_points_from_ts_close(day_rows)


_SPARK_CACHE: dict[tuple[date, tuple[str, ...]], tuple[dict[str, Any], float]] = {}
_SPARK_CACHE_TTL_S = 60.0
_SPARK_CACHE_MAX_KEYS = 200
_LIVE_FETCH_TIMEOUT_S = 3.0
_LIVE_FETCH_CONCURRENCY = 10


def _spark_cache_get(key: tuple[date, tuple[str, ...]]) -> dict[str, Any] | None:
    entry = _SPARK_CACHE.get(key)
    if entry is None:
        return None
    result, written_at = entry
    if time.time() - written_at > _SPARK_CACHE_TTL_S:
        _SPARK_CACHE.pop(key, None)
        return None
    out = copy.deepcopy(result)
    meta = dict(out.get("meta") or {})
    meta["cached"] = True
    out["meta"] = meta
    return out


def _spark_cache_put(key: tuple[date, tuple[str, ...]], result: dict[str, Any]) -> None:
    if len(_SPARK_CACHE) > _SPARK_CACHE_MAX_KEYS:
        sorted_keys = sorted(_SPARK_CACHE, key=lambda k: _SPARK_CACHE[k][1])
        for old_key in sorted_keys[: len(sorted_keys) // 2]:
            _SPARK_CACHE.pop(old_key, None)
    stored = copy.deepcopy(result)
    meta = dict(stored.get("meta") or {})
    meta["cached"] = False
    stored["meta"] = meta
    _SPARK_CACHE[key] = (stored, time.time())


async def _fetch_live_spark_points(symbol: str, trade_date: date) -> list[dict[str, Any]] | None:
    try:
        bars = await asyncio.wait_for(
            asyncio.to_thread(fetch_minute_bars_tx, symbol, "5"),
            timeout=_LIVE_FETCH_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("intraday spark live fetch fail %s: %s", symbol, exc)
        return None
    points = _live_bars_to_points(bars, trade_date)
    return points or None


async def query_intraday_spark(
    symbols: list[str],
    *,
    trade_date: date | None = None,
) -> dict[str, Any]:
    """Batch intraday 5m sparkline points + prev_close for screen table."""
    from server.market.capital_flow import resolve_trade_date

    codes = [normalize_symbol(s) for s in symbols if s][:100]
    if not codes:
        return {
            "trade_date": "",
            "items": {},
            "meta": {"db_n": 0, "live_n": 0, "empty_n": 0, "cached": False},
        }

    td = await resolve_trade_date(trade_date)
    cache_key = (td, tuple(sorted(codes)))
    cached = _spark_cache_get(cache_key)
    if cached is not None:
        return cached

    day_start = datetime(td.year, td.month, td.day, 9, 30, 0)
    day_end = datetime(td.year, td.month, td.day, 23, 59, 59)

    factory = get_session_factory()
    async with factory() as db:
        bar_rows = (
            await db.execute(
                select(StockMinuteBar)
                .where(
                    StockMinuteBar.symbol.in_(codes),
                    StockMinuteBar.period == "5",
                    StockMinuteBar.ts >= day_start,
                    StockMinuteBar.ts <= day_end,
                )
                .order_by(StockMinuteBar.symbol, StockMinuteBar.ts)
            )
        ).scalars().all()

        snaps = (
            await db.execute(select(StockSnapshot).where(StockSnapshot.symbol.in_(codes)))
        ).scalars().all()

        prev_td = (
            await db.execute(
                select(func.max(StockDaily.trade_date)).where(StockDaily.trade_date < td)
            )
        ).scalar_one_or_none()

        daily_prev: dict[str, float] = {}
        if prev_td is not None:
            daily_rows = (
                await db.execute(
                    select(StockDaily.symbol, StockDaily.close).where(
                        StockDaily.trade_date == prev_td,
                        StockDaily.symbol.in_(codes),
                        StockDaily.close.isnot(None),
                    )
                )
            ).all()
            daily_prev = {
                normalize_symbol(sym): float(close)
                for sym, close in daily_rows
                if close is not None
            }

    prev_by_sym: dict[str, float | None] = {sym: None for sym in codes}
    for snap in snaps:
        sym = normalize_symbol(snap.symbol)
        pc = _prev_close_from_snapshot(snap.latest, snap.change_pct)
        if pc is None and sym in daily_prev:
            pc = daily_prev[sym]
        prev_by_sym[sym] = pc

    for sym in codes:
        if prev_by_sym.get(sym) is None and sym in daily_prev:
            prev_by_sym[sym] = daily_prev[sym]

    by_sym_bars: dict[str, list[StockMinuteBar]] = {}
    for row in bar_rows:
        sym = normalize_symbol(row.symbol)
        by_sym_bars.setdefault(sym, []).append(row)

    items: dict[str, dict[str, Any]] = {}
    db_n = 0
    for sym, bars in by_sym_bars.items():
        if not bars:
            continue
        points = _spark_points_from_ts_close([(b.ts, b.close) for b in bars])
        items[sym] = {
            "points": points,
            "prev_close": prev_by_sym.get(sym),
        }
        db_n += 1

    missing = [sym for sym in codes if sym not in items]
    live_n = 0
    if missing:
        sem = asyncio.Semaphore(_LIVE_FETCH_CONCURRENCY)

        async def _fetch_one(sym: str) -> tuple[str, list[dict[str, Any]] | None]:
            async with sem:
                pts = await _fetch_live_spark_points(sym, td)
                return sym, pts

        live_results = await asyncio.gather(
            *[_fetch_one(sym) for sym in missing],
            return_exceptions=True,
        )
        for raw in live_results:
            if isinstance(raw, BaseException):
                continue
            sym, points = raw
            if not points:
                continue
            items[sym] = {
                "points": points,
                "prev_close": prev_by_sym.get(sym),
            }
            live_n += 1

    empty_n = len(codes) - len(items)
    result = {
        "trade_date": td.isoformat(),
        "items": items,
        "meta": {
            "db_n": db_n,
            "live_n": live_n,
            "empty_n": empty_n,
            "cached": False,
        },
    }
    _spark_cache_put(cache_key, result)
    return copy.deepcopy(result)


async def query_minute_bars(
    symbol: str,
    *,
    period: str,
    start: str | None = None,
    end: str | None = None,
    limit: int = 1000,
) -> dict[str, Any]:
    """Query stock_minute_bars; empty bars + count=0 when no rows (never raises)."""
    sym = normalize_symbol(symbol)
    per = str(period).strip()
    if per not in PERIODS:
        return {
            "bars": [],
            "meta": {
                "count": 0,
                "start": None,
                "end": None,
                "periods_covered_days": 0,
                "sources": [],
                "symbol": sym,
                "period": per,
                "error": f"period must be one of {sorted(PERIODS)}",
            },
        }
    lim = max(1, min(int(limit or 1000), 5000))
    start_dt = _parse_bound(start, end_of_day=False)
    end_dt = _parse_bound(end, end_of_day=True)
    if start_dt is None and end_dt is None:
        start_dt, end_dt = _default_window_days(5)
    elif start_dt is None and end_dt is not None:
        start_dt = end_dt - timedelta(days=7)
    elif end_dt is None and start_dt is not None:
        end_dt = start_dt.replace(hour=23, minute=59, second=59)

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockMinuteBar)
                .where(
                    StockMinuteBar.symbol == sym,
                    StockMinuteBar.period == per,
                    StockMinuteBar.ts >= start_dt,
                    StockMinuteBar.ts <= end_dt,
                )
                .order_by(StockMinuteBar.ts.asc())
                .limit(lim)
            )
        ).scalars().all()

    bars: list[dict[str, Any]] = []
    sources: set[str] = set()
    days: set[str] = set()
    for r in rows:
        ts = r.ts
        if isinstance(ts, datetime):
            ts_s = ts.strftime("%Y-%m-%d %H:%M:%S")
            days.add(ts.strftime("%Y-%m-%d"))
        else:
            ts_s = str(ts)
        if r.source:
            sources.add(str(r.source))
        bars.append(
            {
                "ts": ts_s,
                "open": float(r.open),
                "high": float(r.high),
                "low": float(r.low),
                "close": float(r.close),
                "volume": float(r.volume),
                "amount": float(r.amount) if r.amount is not None else None,
                "source": r.source or "",
            }
        )

    return {
        "bars": bars,
        "meta": {
            "count": len(bars),
            "start": start_dt.isoformat(sep=" ") if start_dt else None,
            "end": end_dt.isoformat(sep=" ") if end_dt else None,
            "periods_covered_days": len(days),
            "sources": sorted(sources),
            "symbol": sym,
            "period": per,
            "limit": lim,
        },
    }


async def minute_bars_coverage(symbol: str) -> dict[str, Any]:
    """Per-period min/max ts + counts for UI coverage line."""
    sym = normalize_symbol(symbol)
    factory = get_session_factory()
    out: dict[str, Any] = {"symbol": sym, "periods": {}}
    async with factory() as db:
        for per in ("5", "30", "60"):
            row = (
                await db.execute(
                    select(
                        func.count(),
                        func.min(StockMinuteBar.ts),
                        func.max(StockMinuteBar.ts),
                    ).where(
                        StockMinuteBar.symbol == sym,
                        StockMinuteBar.period == per,
                    )
                )
            ).one()
            cnt, mn, mx = int(row[0] or 0), row[1], row[2]
            out["periods"][per] = {
                "count": cnt,
                "min_ts": mn.strftime("%Y-%m-%d %H:%M:%S") if isinstance(mn, datetime) else None,
                "max_ts": mx.strftime("%Y-%m-%d %H:%M:%S") if isinstance(mx, datetime) else None,
                "min_date": mn.strftime("%Y-%m-%d") if isinstance(mn, datetime) else None,
                "max_date": mx.strftime("%Y-%m-%d") if isinstance(mx, datetime) else None,
            }
    # Global 5m accumulate hint (job start)
    out["note_5m"] = "落库自 2026-07-27 起积累"
    return out
