"""K-line period helpers: daily resample + intraday minute lines."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
import pandas as pd

from server.market.symbol_sources import (
    _HTTP_HEADERS,
    normalize_symbol,
    to_em_secid,
    to_prefixed,
)

logger = logging.getLogger(__name__)

Period = Literal["day", "week", "month", "quarter", "year", "minute", "minute5d"]

# A-share session slots matching Eastmoney trends2 (241 pts/day):
# 09:30–11:30 inclusive + 13:01–15:00 inclusive (no 13:00; lunch spliced).
_AM_START = 9 * 60 + 30
_AM_END = 11 * 60 + 30
_PM_START = 13 * 60 + 1
_PM_END = 15 * 60


def session_hhmm_slots() -> list[str]:
    """Fixed trading-minute labels for one A-share session (241)."""
    out: list[str] = []
    for m in range(_AM_START, _AM_END + 1):
        out.append(f"{m // 60:02d}:{m % 60:02d}")
    for m in range(_PM_START, _PM_END + 1):
        out.append(f"{m // 60:02d}:{m % 60:02d}")
    return out


_SESSION_SLOTS = session_hhmm_slots()


def _daily_bars(symbol: str, *, days: int = 400) -> list[dict[str, Any]]:
    """Fetch ~days of daily bars via query_kline(day) — direct call, not run_tool.

    Avoids tool-registry dependency and recursion when week/month resample
    is invoked from inside query_kline itself.
    """
    from server.plugins.akshare_bridge import query_kline

    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")
    start_s = f"{start[:4]}-{start[4:6]}-{start[6:8]}"
    end_s = f"{end[:4]}-{end[4:6]}-{end[6:8]}"
    tr = query_kline(symbol, start=start_s, end=end_s, adjust="qfq", period="day")
    bars = (tr.data or {}).get("bars") or []
    if not bars:
        raise RuntimeError(tr.summary or "empty daily bars")
    return bars


def week52_from_daily(symbol: str) -> tuple[float | None, float | None]:
    try:
        bars = _daily_bars(symbol, days=400)
        # ~250 trading days
        window = bars[-250:] if len(bars) >= 60 else bars
        highs = [float(b["high"]) for b in window if b.get("high") is not None]
        lows = [float(b["low"]) for b in window if b.get("low") is not None]
        if not highs or not lows:
            return None, None
        return round(max(highs), 4), round(min(lows), 4)
    except Exception as exc:  # noqa: BLE001
        logger.info("week52 soft-fail %s: %s", symbol, exc)
        return None, None


def resample_ohlcv(bars: list[dict[str, Any]], rule: str) -> list[dict[str, Any]]:
    """Resample daily OHLCV with pandas (W-FRI / ME / QE / YE)."""
    if not bars:
        return []
    df = pd.DataFrame(bars)
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    for col in ("open", "high", "low", "close", "volume"):
        if col not in df.columns:
            df[col] = None
        df[col] = pd.to_numeric(df[col], errors="coerce")
    agg = df.resample(rule).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    agg = agg.dropna(subset=["close"])
    out: list[dict[str, Any]] = []
    for ts, row in agg.iterrows():
        out.append(
            {
                "date": ts.strftime("%Y-%m-%d"),
                "open": float(row["open"]) if pd.notna(row["open"]) else float(row["close"]),
                "high": float(row["high"]) if pd.notna(row["high"]) else float(row["close"]),
                "low": float(row["low"]) if pd.notna(row["low"]) else float(row["close"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]) if pd.notna(row["volume"]) else 0.0,
            }
        )
    return out


def bars_for_period(
    symbol: str, period: Period = "day"
) -> tuple[list[dict[str, Any]] | dict[str, Any], str]:
    """Return bars (+ minute meta dict) and source note."""
    if period in {"minute", "minute5d"}:
        return fetch_minute_series(symbol, days=5 if period == "minute5d" else 1)
    daily = _daily_bars(symbol, days=800 if period in {"quarter", "year"} else 400)
    if period == "day":
        return daily, "akshare.kline.daily"
    rule = {
        "week": "W-FRI",
        "month": "ME",
        "quarter": "QE",
        "year": "YE",
    }.get(period)
    if not rule:
        return daily, "akshare.kline.daily"
    return resample_ohlcv(daily, rule), f"resample.{period}.from_daily"


def fetch_minute_bars(symbol: str, *, days: int = 1) -> tuple[list[dict[str, Any]], str]:
    """Backward-compatible: returns (bars, source). Prefer fetch_minute_series."""
    payload, tag = fetch_minute_series(symbol, days=days)
    if isinstance(payload, dict):
        return list(payload.get("bars") or []), tag
    return list(payload or []), tag


def fetch_minute_series(symbol: str, *, days: int = 1) -> tuple[dict[str, Any], str]:
    """Intraday minutes with avg / prev_close: EM preferred, Tencent backup."""
    code = normalize_symbol(symbol)
    try:
        payload = _fetch_minute_em(code, days=days)
        if payload.get("bars"):
            payload = _anchor_prev_close(code, payload, days=days)
            return payload, "akshare.minute.em"
    except Exception as exc:  # noqa: BLE001
        logger.info("EM minute soft-fail %s: %s", code, exc)
    payload = _fetch_minute_tencent(code, days=days)
    payload = _anchor_prev_close(code, payload, days=days)
    return payload, "tencent.minute.ifzq"


def _anchor_prev_close(code: str, payload: dict[str, Any], *, days: int) -> dict[str, Any]:
    """For 5-day charts, anchor to the first day's previous close (not today's)."""
    if days <= 1:
        return payload
    bars = list(payload.get("bars") or [])
    if not bars:
        return payload
    first_day = str(bars[0].get("date") or "")[:10]
    if len(first_day) < 10:
        return payload
    try:
        daily = _daily_bars(code, days=40)
        prev: float | None = None
        for b in daily:
            d = str(b.get("date") or "")[:10]
            if d < first_day and b.get("close") is not None:
                prev = float(b["close"])
            elif d >= first_day:
                break
        if prev is not None and prev > 0:
            payload = dict(payload)
            payload["prev_close"] = prev
            payload["prev_close_anchor"] = "first_day"
    except Exception as exc:  # noqa: BLE001
        logger.info("minute first-day prev_close soft-fail %s: %s", code, exc)
    return payload


def _parse_em_trend_row(row: str) -> dict[str, Any] | None:
    """EM trends2 CSV: time,open,close,high,low,volume,amount,avg."""
    parts = str(row).split(",")
    if len(parts) < 6:
        return None
    ts = parts[0].strip()
    try:
        open_p = float(parts[1]) if parts[1] else None
        close_p = float(parts[2]) if parts[2] else open_p
        high_p = float(parts[3]) if len(parts) > 3 and parts[3] else close_p
        low_p = float(parts[4]) if len(parts) > 4 and parts[4] else close_p
        vol = float(parts[5]) if parts[5] else 0.0
        amount = float(parts[6]) if len(parts) > 6 and parts[6] else None
        avg = float(parts[7]) if len(parts) > 7 and parts[7] else None
    except (TypeError, ValueError):
        return None
    if close_p is None:
        return None
    hhmm = _hhmm_from_ts(ts)
    if hhmm and not _is_session_hhmm(hhmm):
        return None
    if avg is None and amount is not None and vol > 0:
        avg = amount / vol
    return {
        "date": ts,
        "time": hhmm,
        "open": open_p if open_p is not None else close_p,
        "high": high_p if high_p is not None else close_p,
        "low": low_p if low_p is not None else close_p,
        "close": close_p,
        "volume": vol,
        "amount": amount,
        "avg": round(avg, 4) if avg is not None else close_p,
    }


def _hhmm_from_ts(ts: str) -> str | None:
    s = (ts or "").strip()
    if len(s) >= 16 and s[10] == " ":
        return s[11:16]
    if len(s) == 4 and s.isdigit():
        return f"{s[:2]}:{s[2:]}"
    if len(s) == 5 and s[2] == ":":
        return s
    return None


def _is_session_hhmm(hhmm: str) -> bool:
    try:
        h, m = hhmm.split(":")
        mins = int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return False
    return (_AM_START <= mins <= _AM_END) or (_PM_START <= mins <= _PM_END)


def _enrich_avg_cumsum(bars: list[dict[str, Any]]) -> None:
    """Fill missing avg via cumulative amount÷volume when amount present."""
    cum_amt = 0.0
    cum_vol = 0.0
    for b in bars:
        amt = b.get("amount")
        vol = float(b.get("volume") or 0)
        if amt is not None:
            try:
                cum_amt += float(amt)
            except (TypeError, ValueError):
                pass
        cum_vol += vol
        if b.get("avg") is None and cum_vol > 0 and cum_amt > 0:
            b["avg"] = round(cum_amt / cum_vol, 4)
        elif b.get("avg") is None:
            b["avg"] = b.get("close")


def _fetch_minute_em(code: str, *, days: int = 1) -> dict[str, Any]:
    """Eastmoney trends2 — push2 for 1d, push2his for multi-day."""
    secid = to_em_secid(code)
    ndays = max(1, min(int(days), 5))
    host = "push2his" if ndays > 1 else "push2"
    url = f"https://{host}.eastmoney.com/api/qt/stock/trends2/get"
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "iscr": "0",
        "ndays": str(ndays),
    }
    with httpx.Client(
        timeout=12.0, headers={**_HTTP_HEADERS, "Referer": "https://quote.eastmoney.com/"}
    ) as client:
        r = client.get(url, params=params)
        r.raise_for_status()
        payload = r.json()
    data = (payload or {}).get("data") or {}
    trends = data.get("trends") or []
    bars: list[dict[str, Any]] = []
    for row in trends:
        parsed = _parse_em_trend_row(str(row))
        if parsed:
            bars.append(parsed)
    if not bars:
        raise RuntimeError("empty EM minute trends")
    _enrich_avg_cumsum(bars)
    prev_close = data.get("preClose") or data.get("prePrice")
    try:
        prev_close_f = float(prev_close) if prev_close is not None else None
    except (TypeError, ValueError):
        prev_close_f = None
    return {
        "bars": bars,
        "prev_close": prev_close_f,
        "session_slots": list(_SESSION_SLOTS),
        "trends_total": data.get("trendsTotal") or len(_SESSION_SLOTS),
    }


def _fetch_minute_tencent(code: str, *, days: int = 1) -> dict[str, Any]:
    pref = to_prefixed(code)
    bars: list[dict[str, Any]] = []
    prev_close: float | None = None

    if days > 1:
        url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={pref},m1,,1600"
        with httpx.Client(timeout=12.0, headers={**_HTTP_HEADERS, "Referer": "https://gu.qq.com/"}) as client:
            r = client.get(url)
            r.raise_for_status()
            payload = r.json()
        node = ((payload or {}).get("data") or {}).get(pref) or {}
        m1 = node.get("m1") or []
        for row in m1:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            ts = str(row[0])
            hhmm = _hhmm_from_ts(ts) or (ts[8:10] + ":" + ts[10:12] if len(ts) >= 12 else None)
            if hhmm and not _is_session_hhmm(hhmm):
                continue
            close_p = float(row[2])
            vol = float(row[5]) * 100
            bars.append(
                {
                    "date": ts if " " in ts or "-" in ts else f"{ts[:4]}-{ts[4:6]}-{ts[6:8]} {hhmm or ''}".strip(),
                    "time": hhmm,
                    "open": float(row[1]),
                    "close": close_p,
                    "high": float(row[3]),
                    "low": float(row[4]),
                    "volume": vol,
                    "amount": None,
                    "avg": None,
                }
            )
        if not bars:
            raise RuntimeError("empty Tencent mkline")
        bars = bars[-1200:] if days >= 5 else bars[-320:]
    else:
        url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={pref}"
        with httpx.Client(timeout=12.0, headers={**_HTTP_HEADERS, "Referer": "https://gu.qq.com/"}) as client:
            r = client.get(url)
            r.raise_for_status()
            payload = r.json()
        node = ((payload or {}).get("data") or {}).get(pref) or {}
        data = ((node.get("data") or {}).get("data")) or []
        try:
            prev_close = float((node.get("data") or {}).get("qt", {}).get(pref, [None])[4])
        except (TypeError, ValueError, IndexError, AttributeError):
            prev_close = None
        # qt fallback: often qt[pref] = [name, ..., prev_close at index varies]
        if prev_close is None:
            qt = (node.get("qt") or {}).get(pref) or (node.get("data") or {}).get("qt") or []
            if isinstance(qt, list) and len(qt) > 4:
                try:
                    prev_close = float(qt[4])
                except (TypeError, ValueError):
                    prev_close = None
        today = datetime.now().strftime("%Y-%m-%d")
        cum_amt = 0.0
        cum_vol = 0.0
        for row in data:
            parts = str(row).split()
            if len(parts) < 3:
                continue
            hhmm_raw, price_s, vol_s = parts[0], parts[1], parts[2]
            hhmm = f"{hhmm_raw[:2]}:{hhmm_raw[2:]}" if len(hhmm_raw) == 4 else hhmm_raw
            if not _is_session_hhmm(hhmm):
                continue
            price = float(price_s)
            vol = float(vol_s) * 100
            amount = float(parts[3]) if len(parts) > 3 else None
            if amount is not None:
                cum_amt += amount
            else:
                # approximate: price * volume
                cum_amt += price * vol
            cum_vol += vol
            avg = cum_amt / cum_vol if cum_vol > 0 else price
            bars.append(
                {
                    "date": f"{today} {hhmm}",
                    "time": hhmm,
                    "open": price,
                    "high": price,
                    "low": price,
                    "close": price,
                    "volume": vol,
                    "amount": amount,
                    "avg": round(avg, 4),
                }
            )
        if not bars:
            raise RuntimeError("empty Tencent minute")

    _enrich_avg_cumsum(bars)
    return {
        "bars": bars,
        "prev_close": prev_close,
        "session_slots": list(_SESSION_SLOTS),
        "trends_total": len(_SESSION_SLOTS),
    }
