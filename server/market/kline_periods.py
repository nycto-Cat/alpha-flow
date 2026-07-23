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


def bars_for_period(symbol: str, period: Period = "day") -> tuple[list[dict[str, Any]], str]:
    """Return bars + source note for day/week/month/quarter/year/minute/minute5d."""
    if period in {"minute", "minute5d"}:
        return fetch_minute_bars(symbol, days=5 if period == "minute5d" else 1)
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
    """Intraday minutes: EM preferred, Tencent ifzq backup."""
    code = normalize_symbol(symbol)
    try:
        bars = _fetch_minute_em(code, days=days)
        if bars:
            return bars, "akshare.minute.em"
    except Exception as exc:  # noqa: BLE001
        logger.info("EM minute soft-fail %s: %s", code, exc)
    bars = _fetch_minute_tencent(code, days=days)
    return bars, "tencent.minute.ifzq"


def _fetch_minute_em(code: str, *, days: int = 1) -> list[dict[str, Any]]:
    """Eastmoney trends2 minute line (1 day) or hisMlKline-ish via push2."""
    secid = to_em_secid(code)
    # 1-day trends
    url = "https://push2.eastmoney.com/api/qt/stock/trends2/get"
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "iscr": "0",
        "ndays": str(max(1, min(days, 5))),
    }
    with httpx.Client(
        timeout=12.0, headers={**_HTTP_HEADERS, "Referer": "https://quote.eastmoney.com/"}
    ) as client:
        r = client.get(url, params=params)
        r.raise_for_status()
        payload = r.json()
    trends = ((payload or {}).get("data") or {}).get("trends") or []
    bars: list[dict[str, Any]] = []
    for row in trends:
        # "2026-07-22 09:31,price,avg,volume,amount,..."
        parts = str(row).split(",")
        if len(parts) < 4:
            continue
        ts = parts[0].strip()
        price = float(parts[1]) if parts[1] else None
        vol = float(parts[3]) if len(parts) > 3 and parts[3] else 0.0
        if price is None:
            continue
        bars.append(
            {
                "date": ts,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": vol,
            }
        )
    if not bars:
        raise RuntimeError("empty EM minute trends")
    return bars


def _fetch_minute_tencent(code: str, *, days: int = 1) -> list[dict[str, Any]]:
    pref = to_prefixed(code)
    if days > 1:
        # 5-day minute aggregate via mkline m1 with larger count
        url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={pref},m1,,1600"
        with httpx.Client(timeout=12.0, headers={**_HTTP_HEADERS, "Referer": "https://gu.qq.com/"}) as client:
            r = client.get(url)
            r.raise_for_status()
            payload = r.json()
        node = ((payload or {}).get("data") or {}).get(pref) or {}
        m1 = node.get("m1") or []
        bars: list[dict[str, Any]] = []
        for row in m1:
            # [datetime, open, close, high, low, volume, ...]
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            bars.append(
                {
                    "date": str(row[0]),
                    "open": float(row[1]),
                    "close": float(row[2]),
                    "high": float(row[3]),
                    "low": float(row[4]),
                    "volume": float(row[5]) * 100,  # 手→股
                }
            )
        if not bars:
            raise RuntimeError("empty Tencent mkline")
        return bars[-1200:] if days >= 5 else bars[-320:]

    url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={pref}"
    with httpx.Client(timeout=12.0, headers={**_HTTP_HEADERS, "Referer": "https://gu.qq.com/"}) as client:
        r = client.get(url)
        r.raise_for_status()
        payload = r.json()
    node = ((payload or {}).get("data") or {}).get(pref) or {}
    data = ((node.get("data") or {}).get("data")) or []
    bars = []
    for row in data:
        parts = str(row).split()
        if len(parts) < 3:
            continue
        # "0930 382.85 3605 138017425.00"
        hhmm, price, vol = parts[0], float(parts[1]), float(parts[2])
        bars.append(
            {
                "date": hhmm,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": vol * 100,
            }
        )
    if not bars:
        raise RuntimeError("empty Tencent minute")
    return bars
