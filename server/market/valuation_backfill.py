"""Historical PE/PB/market-cap backfill into stock_daily (fill NULL only).

Primary: ak.stock_a_indicator_lg (乐咕) when available; akshare≥1.18 removed it,
so we fall through to ak.stock_value_em (东财，同为一次拉全历史) under the
「乐咕/主源」bucket. Fallback: ak.stock_zh_valuation_baidu.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select, text

from server.market.stock_daily_backfill import _sync_session_factory
from server.research.freshness import append_status_history
from server.storage.models import DataSourceStatus, StockDaily

logger = logging.getLogger(__name__)

SOURCE_LG = "valuation.lg"
SOURCE_EM = "valuation.em"
SOURCE_BAIDU = "valuation.baidu"
MIN_SYMBOL_INTERVAL_S = 0.3
MAX_WORKERS = 4
# Index codes parked in stock_daily (no A-share valuation series)
_INDEX_CODES = frozenset(
    {"000001", "000300", "000905", "000688", "399001", "399006", "399300"}
)

_status_lock = threading.Lock()
_rate_lock = threading.Lock()
_last_fetch_mono = 0.0


def _norm_symbol(symbol: str) -> str:
    m = re.search(r"(\d{6})", str(symbol or ""))
    return m.group(1) if m else ""


def _f(v: Any) -> float | None:
    try:
        if v is None or v == "" or str(v) in ("-", "--", "nan", "None"):
            return None
        x = float(v)
        if x != x:
            return None
        return x
    except (TypeError, ValueError):
        return None


def _to_date(v: Any) -> date | None:
    if v is None:
        return None
    if isinstance(v, date) and not isinstance(v, datetime):
        return v
    if hasattr(v, "date") and callable(v.date):
        try:
            d = v.date()
            if isinstance(d, date):
                return d
        except Exception:  # noqa: BLE001
            pass
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _throttle() -> None:
    """Ensure ≥ MIN_SYMBOL_INTERVAL_S between remote fetches (process-wide)."""
    global _last_fetch_mono
    with _rate_lock:
        now = time.monotonic()
        wait = MIN_SYMBOL_INTERVAL_S - (now - _last_fetch_mono)
        if wait > 0:
            time.sleep(wait)
        _last_fetch_mono = time.monotonic()


def _upsert_source_status_sync(
    source: str,
    *,
    status: str,
    note: str,
    success: bool = False,
) -> None:
    now = datetime.now(timezone.utc)
    Session = _sync_session_factory()
    with _status_lock:
        with Session() as db:
            row = db.get(DataSourceStatus, source)
            if row is None:
                row = DataSourceStatus(
                    source=source,
                    category="quote",
                    last_success_at=now if success else None,
                    last_data_asof=now if success else None,
                    threshold_min=7 * 24 * 60,
                    status=status,
                    detail=append_status_history(
                        {"note": note},
                        now=now,
                        status=status,
                        last_success_at=now if success else None,
                        last_data_asof=now if success else None,
                        note=note,
                    ),
                )
                db.add(row)
            else:
                row.category = "quote"
                row.status = status
                if success:
                    row.last_success_at = now
                    row.last_data_asof = now
                row.detail = append_status_history(
                    row.detail if isinstance(row.detail, dict) else {},
                    now=now,
                    status=status,
                    last_success_at=row.last_success_at,
                    last_data_asof=row.last_data_asof,
                    note=note,
                )
            db.commit()


def _parse_lg_frame(df: Any) -> dict[date, dict[str, float | None]]:
    """Parse legulegu stock_a_indicator_lg frame → {date: {pe,pb,total_market_cap}}."""
    out: dict[date, dict[str, float | None]] = {}
    if df is None or getattr(df, "empty", True):
        return out
    cols = {str(c).lower(): c for c in df.columns}
    date_col = (
        cols.get("trade_date")
        or cols.get("date")
        or cols.get("日期")
        or df.columns[0]
    )
    pe_col = cols.get("pe") or cols.get("pe_ttm") or cols.get("市盈率")
    pb_col = cols.get("pb") or cols.get("市净率")
    mv_col = (
        cols.get("total_mv")
        or cols.get("total_market_cap")
        or cols.get("总市值")
        or cols.get("mv")
    )
    for _, r in df.iterrows():
        td = _to_date(r.get(date_col))
        if td is None:
            continue
        pe = _f(r.get(pe_col)) if pe_col else None
        pb = _f(r.get(pb_col)) if pb_col else None
        mv = _f(r.get(mv_col)) if mv_col else None
        # lg total_mv often in 万元 → detect scale vs yuan
        if mv is not None and mv < 1e10:
            # 万元 or 亿: prefer 万元×1e4 if mid-range, else 亿×1e8
            mv = mv * 1e8 if mv < 1e6 else mv * 1e4
        if pe is None and pb is None and mv is None:
            continue
        out[td] = {"pe": pe, "pb": pb, "total_market_cap": mv, "circ_market_cap": None}
    return out


def _parse_em_frame(df: Any) -> dict[date, dict[str, float | None]]:
    out: dict[date, dict[str, float | None]] = {}
    if df is None or getattr(df, "empty", True):
        return out
    for _, r in df.iterrows():
        td = _to_date(r.get("数据日期"))
        if td is None:
            continue
        pe = _f(r.get("PE(TTM)"))
        pb = _f(r.get("市净率"))
        tmv = _f(r.get("总市值"))
        cmv = _f(r.get("流通市值"))
        if pe is None and pb is None and tmv is None:
            continue
        out[td] = {
            "pe": pe,
            "pb": pb,
            "total_market_cap": tmv,
            "circ_market_cap": cmv,
        }
    return out


def _fetch_baidu_series(symbol: str) -> dict[date, dict[str, float | None]]:
    """Merge baidu PE/PB/总市值 series (亿 → 元)."""
    import akshare as ak

    out: dict[date, dict[str, float | None]] = {}

    def _one(indicator: str, field: str, *, yi: bool = False) -> None:
        _throttle()
        df = ak.stock_zh_valuation_baidu(symbol=symbol, indicator=indicator, period="全部")
        if df is None or getattr(df, "empty", True):
            return
        for _, r in df.iterrows():
            td = _to_date(r.get("date") or r.get("日期"))
            if td is None:
                continue
            val = _f(r.get("value") or r.get("估值"))
            if val is None:
                continue
            if yi:
                val = val * 1e8
            slot = out.setdefault(
                td,
                {"pe": None, "pb": None, "total_market_cap": None, "circ_market_cap": None},
            )
            slot[field] = val

    _one("市盈率(TTM)", "pe")
    _one("市净率", "pb")
    _one("总市值", "total_market_cap", yi=True)
    return out


def fetch_primary_valuation(symbol: str) -> tuple[dict[date, dict[str, float | None]], str, str | None]:
    """Return (by_date, source_id, error_or_none). Prefers lg, else东财 stock_value_em."""
    import akshare as ak

    code = _norm_symbol(symbol)
    if not code:
        return {}, SOURCE_LG, "invalid symbol"

    lg_fn = getattr(ak, "stock_a_indicator_lg", None)
    if callable(lg_fn):
        try:
            _throttle()
            df = lg_fn(symbol=code)
            parsed = _parse_lg_frame(df)
            if parsed:
                return parsed, SOURCE_LG, None
            err = "empty lg frame"
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        # fall through to EM
    else:
        err = "akshare.stock_a_indicator_lg unavailable"

    try:
        _throttle()
        df = ak.stock_value_em(symbol=code)
        parsed = _parse_em_frame(df)
        if parsed:
            return parsed, SOURCE_EM, None
        return {}, SOURCE_EM, err + "; empty stock_value_em"
    except Exception as exc:  # noqa: BLE001
        return {}, SOURCE_EM, f"{err}; em={type(exc).__name__}: {exc}"


def list_null_pe_pairs(
    *,
    start: date,
    end: date,
    symbols: list[str] | None = None,
) -> dict[str, list[date]]:
    """stock_daily rows with pe IS NULL, grouped by symbol."""
    Session = _sync_session_factory()
    with Session() as db:
        stmt = (
            select(StockDaily.symbol, StockDaily.trade_date)
            .where(
                StockDaily.trade_date >= start,
                StockDaily.trade_date <= end,
                StockDaily.pe.is_(None),
            )
            .order_by(StockDaily.symbol, StockDaily.trade_date)
        )
        if symbols:
            codes = [_norm_symbol(s) for s in symbols if _norm_symbol(s)]
            if codes:
                stmt = stmt.where(StockDaily.symbol.in_(codes))
        rows = db.execute(stmt).all()
    grouped: dict[str, list[date]] = {}
    for sym, td in rows:
        code = _norm_symbol(str(sym))
        if not code or td is None or code in _INDEX_CODES:
            continue
        grouped.setdefault(code, []).append(td)
    return grouped


def _apply_fills_sync(
    symbol: str,
    need_dates: set[date],
    by_date: dict[date, dict[str, float | None]],
) -> int:
    """COALESCE-fill pe/pb/caps for matching dates; return rows touched."""
    if not need_dates or not by_date:
        return 0
    Session = _sync_session_factory()
    updated = 0
    with Session() as db:
        for td in sorted(need_dates):
            vals = by_date.get(td)
            if not vals:
                continue
            pe, pb, tmv, cmv = (
                vals.get("pe"),
                vals.get("pb"),
                vals.get("total_market_cap"),
                vals.get("circ_market_cap"),
            )
            if pe is None and pb is None and tmv is None and cmv is None:
                continue
            # Only touch rows still missing pe (idempotent resume)
            if pe is None:
                # Gate on pe: only fill rows whose pe is still null when we have a pe value
                continue
            result = db.execute(
                text(
                    """
                    UPDATE stock_daily
                    SET
                        pe = COALESCE(pe, :pe),
                        pb = COALESCE(pb, :pb),
                        total_market_cap = COALESCE(total_market_cap, :tmv),
                        circ_market_cap = COALESCE(circ_market_cap, :cmv)
                    WHERE symbol = :symbol
                      AND trade_date = :trade_date
                      AND pe IS NULL
                    """
                ),
                {
                    "symbol": symbol,
                    "trade_date": td,
                    "pe": pe,
                    "pb": pb,
                    "tmv": tmv,
                    "cmv": cmv,
                },
            )
            updated += int(result.rowcount or 0)
        db.commit()
    return updated


def _process_symbol(
    symbol: str,
    need_dates: list[date],
) -> dict[str, Any]:
    need_set = set(need_dates)
    filled_lg = 0
    filled_baidu = 0
    primary_src = SOURCE_LG
    err: str | None = None

    by_date, primary_src, err = fetch_primary_valuation(symbol)
    if by_date:
        n = _apply_fills_sync(symbol, need_set, by_date)
        filled_lg = n
        # recount remaining nulls for this symbol
        Session = _sync_session_factory()
        with Session() as db:
            left = {
                r[0]
                for r in db.execute(
                    select(StockDaily.trade_date).where(
                        StockDaily.symbol == symbol,
                        StockDaily.trade_date.in_(list(need_set)),
                        StockDaily.pe.is_(None),
                    )
                ).all()
                if r[0] is not None
            }
        need_set = left
        _upsert_source_status_sync(
            primary_src,
            status="fresh",
            note=f"{symbol}: filled {n} rows via {primary_src}",
            success=True,
        )
    else:
        _upsert_source_status_sync(
            SOURCE_LG if primary_src == SOURCE_LG else primary_src,
            status="warning",
            note=f"{symbol}: primary fail — {err}",
            success=False,
        )

    if need_set:
        try:
            baidu = _fetch_baidu_series(symbol)
            if baidu:
                n2 = _apply_fills_sync(symbol, need_set, baidu)
                filled_baidu = n2
                _upsert_source_status_sync(
                    SOURCE_BAIDU,
                    status="fresh",
                    note=f"{symbol}: filled {n2} rows via baidu",
                    success=True,
                )
            else:
                _upsert_source_status_sync(
                    SOURCE_BAIDU,
                    status="warning",
                    note=f"{symbol}: empty baidu valuation",
                    success=False,
                )
        except Exception as exc:  # noqa: BLE001
            _upsert_source_status_sync(
                SOURCE_BAIDU,
                status="error",
                note=f"{symbol}: {type(exc).__name__}: {exc}",
                success=False,
            )

    Session = _sync_session_factory()
    with Session() as db:
        still = len(
            db.execute(
                select(StockDaily.trade_date).where(
                    StockDaily.symbol == symbol,
                    StockDaily.trade_date.in_(list(need_dates)),
                    StockDaily.pe.is_(None),
                )
            ).all()
        )

    return {
        "symbol": symbol,
        "needed": len(need_dates),
        "filled_lg": filled_lg,
        "filled_baidu": filled_baidu,
        "still_missing": still,
        "primary_source": primary_src,
        "error": err,
    }


def run_valuation_backfill(
    *,
    start: str | date,
    end: str | date | None = None,
    workers: int = 2,
    symbols: list[str] | None = None,
    progress_every: int = 20,
) -> dict[str, Any]:
    """Fill pe-null stock_daily rows in [start, end]. Thread-safe, resumable."""
    start_d = start if isinstance(start, date) else date.fromisoformat(str(start)[:10])
    end_d = (
        end
        if isinstance(end, date)
        else (date.fromisoformat(str(end)[:10]) if end else date.today())
    )
    workers = max(1, min(int(workers or 1), MAX_WORKERS))
    grouped = list_null_pe_pairs(start=start_d, end=end_d, symbols=symbols)
    target_rows = sum(len(v) for v in grouped.values())
    if target_rows == 0:
        return {
            "ok": True,
            "start": start_d.isoformat(),
            "end": end_d.isoformat(),
            "target_rows": 0,
            "filled_lg": 0,
            "filled_baidu": 0,
            "still_missing": 0,
            "symbols_done": 0,
            "symbols_total": 0,
            "primary_api": "stock_a_indicator_lg|stock_value_em",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    filled_lg = 0
    filled_baidu = 0
    still_missing = 0
    done = 0
    errors: list[str] = []
    items = list(grouped.items())
    logger.info(
        "valuation backfill start symbols=%d target_rows=%d workers=%d range=%s..%s",
        len(items),
        target_rows,
        workers,
        start_d,
        end_d,
    )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(_process_symbol, sym, dates): sym for sym, dates in items
        }
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                res = fut.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{sym}: {type(exc).__name__}: {exc}")
                logger.warning("valuation backfill symbol fail %s: %s", sym, exc)
                continue
            filled_lg += int(res.get("filled_lg") or 0)
            filled_baidu += int(res.get("filled_baidu") or 0)
            still_missing += int(res.get("still_missing") or 0)
            done += 1
            if progress_every and done % progress_every == 0:
                logger.info(
                    "valuation backfill progress %d/%d filled_lg=%d filled_baidu=%d",
                    done,
                    len(items),
                    filled_lg,
                    filled_baidu,
                )

    report = {
        "ok": True,
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "target_rows": target_rows,
        "filled_lg": filled_lg,
        "filled_baidu": filled_baidu,
        "still_missing": still_missing,
        "symbols_done": done,
        "symbols_total": len(items),
        "workers": workers,
        "errors": errors[:50],
        "primary_api": "stock_a_indicator_lg|stock_value_em",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    logger.info(
        "valuation backfill done target=%d lg=%d baidu=%d still=%d",
        target_rows,
        filled_lg,
        filled_baidu,
        still_missing,
    )
    return report
