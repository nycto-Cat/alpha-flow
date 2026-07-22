"""Single-symbol quote / kline / financials multi-source fetchers."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pandas as pd

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AlphaFlow/1.0)",
    "Referer": "https://finance.sina.com.cn",
}


def normalize_symbol(symbol: str) -> str:
    s = (symbol or "").strip().upper()
    s = s.replace(".SH", "").replace(".SZ", "").replace(".BJ", "")
    if s.startswith(("SH", "SZ", "BJ")) and len(s) >= 8:
        s = s[2:]
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else s


def to_prefixed(symbol: str) -> str:
    code = normalize_symbol(symbol)
    if not re.fullmatch(r"\d{6}", code):
        return code
    if code.startswith(("5", "6", "9")):
        return f"sh{code}"
    if code.startswith(("4", "8")):
        return f"bj{code}"
    return f"sz{code}"


def to_em_secid(symbol: str) -> str:
    code = normalize_symbol(symbol)
    pref = to_prefixed(code)
    if pref.startswith("sh"):
        return f"1.{code}"
    return f"0.{code}"


def to_em_symbol_dot(symbol: str) -> str:
    """000001.SZ / 600519.SH for EM financial APIs (stock_financial_analysis_indicator_em)."""
    code = normalize_symbol(symbol)
    pref = to_prefixed(code)
    if pref.startswith("sh"):
        return f"{code}.SH"
    if pref.startswith("bj"):
        return f"{code}.BJ"
    return f"{code}.SZ"


def _f(v: Any) -> float | None:
    try:
        if v is None or v == "" or str(v) in ("-", "--", "None", "nan", "NaN"):
            return None
        if isinstance(v, str):
            s = v.strip().replace(",", "").replace("%", "")
            if not s or s in ("-", "--"):
                return None
            v = s
        x = float(v)
        if x != x:  # NaN
            return None
        return x
    except (TypeError, ValueError):
        return None


def _parse_report_date(value: Any) -> str | None:
    """Normalize report period to YYYY-MM-DD."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in {"nan", "none", "nat", "-"}:
        return None
    s = s.replace("/", "-")
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) >= 8 and s[:8].isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    try:
        ts = pd.to_datetime(s, errors="coerce")
        if pd.isna(ts):
            return None
        return ts.strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return None


def _latest_row_by_report_date(df: pd.DataFrame, date_col: str) -> pd.Series:
    work = df.copy()
    work["_rd"] = pd.to_datetime(work[date_col], errors="coerce")
    work = work.dropna(subset=["_rd"]).sort_values("_rd", ascending=False)
    if work.empty:
        raise RuntimeError(f"no valid {date_col} in financial table")
    return work.iloc[0]


def _eps_ttm_from_em(df: pd.DataFrame, latest: pd.Series) -> float | None:
    """Prefer latest annual EPS; fall back to latest row EPS (not true TTM)."""
    latest_eps = _f(latest.get("EPSJB"))
    if "REPORT_DATE" not in df.columns or "EPSJB" not in df.columns:
        return latest_eps
    work = df.copy()
    work["_rd"] = pd.to_datetime(work["REPORT_DATE"], errors="coerce")
    annual = work.dropna(subset=["_rd"])
    annual = annual[annual["_rd"].dt.month.eq(12) & annual["_rd"].dt.day.eq(31)]
    annual = annual.sort_values("_rd", ascending=False)
    if not annual.empty:
        return _f(annual.iloc[0].get("EPSJB")) or latest_eps
    return latest_eps


def _quote_payload(
    *,
    code: str,
    name: str,
    last: float | None,
    prev_close: float | None,
    open_p: float | None,
    high: float | None,
    low: float | None,
    volume: float | None,
    amount: float | None,
    pe: float | None = None,
    pb: float | None = None,
) -> dict[str, Any]:
    chg = None
    if last is not None and prev_close not in (None, 0):
        chg = round((last / prev_close - 1.0) * 100, 4)
    return {
        "symbol": code,
        "prefixed": to_prefixed(code),
        "name": name or code,
        "last": last,
        "change_pct": chg,
        "open": open_p,
        "high": high,
        "low": low,
        "volume": volume,
        "amount": amount,
        "prev_close": prev_close,
        "pe": pe,
        "pb": pb,
        "bid_ask": {},
    }


def fetch_quote_em(symbol: str) -> dict[str, Any]:
    """Eastmoney push2/push2delay single-stock quote."""
    code = normalize_symbol(symbol)
    secid = to_em_secid(code)
    fields = "f43,f44,f45,f46,f47,f48,f57,f58,f60,f162,f167,f169,f170"
    last_exc: BaseException | None = None
    for host in (
        "https://82.push2.eastmoney.com/api/qt/stock/get",
        "https://push2.eastmoney.com/api/qt/stock/get",
        "https://push2delay.eastmoney.com/api/qt/stock/get",
    ):
        try:
            with httpx.Client(timeout=8.0, headers={**_HTTP_HEADERS, "Referer": "https://quote.eastmoney.com/"}) as client:
                r = client.get(host, params={"secid": secid, "fields": fields, "fltt": "2"})
                r.raise_for_status()
                payload = r.json()
            data = (payload or {}).get("data") or {}
            if not data:
                raise RuntimeError(f"empty EM quote from {host}")
            # fltt=2 → already yuan; without fltt prices are in 厘
            last = _f(data.get("f43"))
            high = _f(data.get("f44"))
            low = _f(data.get("f45"))
            open_p = _f(data.get("f46"))
            vol = _f(data.get("f47"))
            amount = _f(data.get("f48"))
            prev = _f(data.get("f60"))
            # Some hosts return 厘 integers when fltt ignored
            if last is not None and last > 10000:
                last, high, low, open_p, prev = (x / 100 if x is not None else None for x in (last, high, low, open_p, prev))
            pe = _f(data.get("f162"))
            pb = _f(data.get("f167"))
            if pe is not None and pe > 1000:
                pe = pe / 100
            if pb is not None and pb > 100:
                pb = pb / 100
            name = str(data.get("f58") or code)
            out = _quote_payload(
                code=code,
                name=name,
                last=last,
                prev_close=prev,
                open_p=open_p,
                high=high,
                low=low,
                volume=vol,
                amount=amount,
                pe=pe,
                pb=pb,
            )
            if out["last"] is None:
                raise RuntimeError("EM quote missing last price")
            return out
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            continue
    assert last_exc is not None
    raise last_exc


def fetch_quote_sina(symbol: str) -> dict[str, Any]:
    """Sina hq.sinajs.cn realtime quote."""
    code = normalize_symbol(symbol)
    pref = to_prefixed(code)
    url = f"https://hq.sinajs.cn/list={pref}"
    with httpx.Client(timeout=8.0, headers=_HTTP_HEADERS) as client:
        r = client.get(url)
        r.raise_for_status()
        text = r.text
    # var hq_str_sh600519="name,open,prev,last,high,low,...";
    m = re.search(r'="([^"]*)"', text)
    if not m or not m.group(1):
        raise RuntimeError("empty Sina quote")
    parts = m.group(1).split(",")
    if len(parts) < 10:
        raise RuntimeError(f"Sina quote malformed: {parts[:4]}")
    name = parts[0]
    open_p = _f(parts[1])
    prev = _f(parts[2])
    last = _f(parts[3])
    high = _f(parts[4])
    low = _f(parts[5])
    vol = _f(parts[8])
    amount = _f(parts[9])
    out = _quote_payload(
        code=code,
        name=name,
        last=last,
        prev_close=prev,
        open_p=open_p,
        high=high,
        low=low,
        volume=vol,
        amount=amount,
    )
    if out["last"] is None:
        raise RuntimeError("Sina quote missing last")
    return out


def fetch_quote_tencent(symbol: str) -> dict[str, Any]:
    """Tencent qt.gtimg.cn realtime quote."""
    code = normalize_symbol(symbol)
    pref = to_prefixed(code)
    url = f"https://qt.gtimg.cn/q={pref}"
    with httpx.Client(timeout=8.0, headers={**_HTTP_HEADERS, "Referer": "https://gu.qq.com/"}) as client:
        r = client.get(url)
        r.raise_for_status()
        text = r.text
    m = re.search(r'="([^"]*)"', text)
    if not m or not m.group(1):
        raise RuntimeError("empty Tencent quote")
    p = m.group(1).split("~")
    if len(p) < 50:
        raise RuntimeError(f"Tencent quote short: len={len(p)}")
    name = p[1]
    last = _f(p[3])
    prev = _f(p[4])
    open_p = _f(p[5])
    vol = _f(p[6])  # 手
    if vol is not None:
        vol = vol * 100  # → 股
    high = _f(p[33]) if len(p) > 33 else None
    low = _f(p[34]) if len(p) > 34 else None
    amount = _f(p[37]) if len(p) > 37 else None
    pe = _f(p[39]) if len(p) > 39 else None
    # pb sometimes at 46
    pb = _f(p[46]) if len(p) > 46 else None
    out = _quote_payload(
        code=code,
        name=name,
        last=last,
        prev_close=prev,
        open_p=open_p,
        high=high,
        low=low,
        volume=vol,
        amount=amount,
        pe=pe,
        pb=pb,
    )
    if out["last"] is None:
        raise RuntimeError("Tencent quote missing last")
    return out


def _normalize_bars(df: pd.DataFrame) -> list[dict[str, Any]]:
    colmap: dict[str, str] = {}
    for src, dst in (
        ("日期", "date"),
        ("date", "date"),
        ("开盘", "open"),
        ("open", "open"),
        ("收盘", "close"),
        ("close", "close"),
        ("最高", "high"),
        ("high", "high"),
        ("最低", "low"),
        ("low", "low"),
        ("成交量", "volume"),
        ("volume", "volume"),
        ("amount", "amount"),
    ):
        if src in df.columns and dst not in colmap.values():
            colmap[src] = dst
    d = df.rename(columns=colmap)
    bars: list[dict[str, Any]] = []
    for _, r in d.iterrows():
        vol = _f(r.get("volume"))
        if vol is None:
            # Tencent hist: amount is volume in 手
            vtx = _f(r.get("amount"))
            vol = (vtx * 100) if vtx is not None else 0.0
        dt = str(r.get("date"))[:10]
        o, h, lo, c = _f(r.get("open")), _f(r.get("high")), _f(r.get("low")), _f(r.get("close"))
        if c is None:
            continue
        bars.append(
            {
                "date": dt,
                "open": o if o is not None else c,
                "high": h if h is not None else c,
                "low": lo if lo is not None else c,
                "close": c,
                "volume": float(vol or 0),
            }
        )
    if not bars:
        raise RuntimeError("empty kline bars")
    return bars


def fetch_kline_em(symbol: str, start_s: str, end_s: str, adjust: str) -> list[dict[str, Any]]:
    import akshare as ak

    code = normalize_symbol(symbol)
    df = ak.stock_zh_a_hist(
        symbol=code,
        period="daily",
        start_date=start_s,
        end_date=end_s,
        adjust=adjust or "qfq",
    )
    if df is None or getattr(df, "empty", True):
        raise RuntimeError("empty EM kline")
    return _normalize_bars(df)


def fetch_kline_tx(symbol: str, start_s: str, end_s: str, adjust: str) -> list[dict[str, Any]]:
    import akshare as ak

    pref = to_prefixed(symbol)
    df = ak.stock_zh_a_hist_tx(
        symbol=pref,
        start_date=start_s,
        end_date=end_s,
        adjust=adjust or "qfq",
    )
    if df is None or getattr(df, "empty", True):
        raise RuntimeError("empty Tencent kline")
    return _normalize_bars(df)


def fetch_kline_sina(symbol: str, start_s: str, end_s: str, adjust: str) -> list[dict[str, Any]]:
    import akshare as ak

    pref = to_prefixed(symbol)
    df = ak.stock_zh_a_daily(
        symbol=pref,
        start_date=start_s,
        end_date=end_s,
        adjust=adjust or "qfq",
    )
    if df is None or getattr(df, "empty", True):
        raise RuntimeError("empty Sina kline")
    return _normalize_bars(df)


def fetch_financials_em(symbol: str) -> dict[str, Any]:
    """东财财务主要指标（按报告期）— 不含市价 PE/PB。"""
    import akshare as ak

    code = normalize_symbol(symbol)
    df = ak.stock_financial_analysis_indicator_em(
        symbol=to_em_symbol_dot(code),
        indicator="按报告期",
    )
    if df is None or df.empty or "REPORT_DATE" not in df.columns:
        raise RuntimeError("EM financials empty")
    row = _latest_row_by_report_date(df, "REPORT_DATE")
    report_date = _parse_report_date(row.get("REPORT_DATE"))
    eps = _f(row.get("EPSJB"))
    eps_ttm = _eps_ttm_from_em(df, row)
    bps = _f(row.get("BPS"))
    roe = _f(row.get("ROEJQ"))
    rev_yoy = _f(row.get("TOTALOPERATEREVETZ"))
    profit_yoy = _f(row.get("PARENTNETPROFITTZ"))
    if report_date is None and eps is None and roe is None:
        raise RuntimeError("EM financials missing key metrics")
    return {
        "symbol": code,
        "prefixed": to_prefixed(code),
        "eps": eps,
        "eps_ttm": eps_ttm,
        "bps": bps,
        "roe": roe,
        "revenue_yoy": rev_yoy,
        "net_profit_yoy": profit_yoy,
        "report_date": report_date,
        "field_mapping": {
            "eps": "东财·EPSJB",
            "eps_ttm": "东财·最近年报EPSJB(近似TTM)",
            "bps": "东财·BPS",
            "roe": "东财·ROEJQ",
            "revenue_yoy": "东财·TOTALOPERATEREVETZ",
            "net_profit_yoy": "东财·PARENTNETPROFITTZ",
        },
    }


def fetch_financials_ths(symbol: str) -> dict[str, Any]:
    """同花顺财务摘要（按报告期）— 行序常为旧→新，须按报告期排序。"""
    import akshare as ak

    code = normalize_symbol(symbol)
    df = ak.stock_financial_abstract_ths(symbol=code, indicator="按报告期")
    if df is None or df.empty or "报告期" not in df.columns:
        raise RuntimeError("empty THS financials")
    row = _latest_row_by_report_date(df, "报告期")
    report_date = _parse_report_date(row.get("报告期"))
    eps = _f(row.get("基本每股收益"))
    bps = _f(row.get("每股净资产"))
    roe = _f(row.get("净资产收益率"))
    rev_yoy = _f(row.get("营业总收入同比增长率"))
    profit_yoy = _f(row.get("净利润同比增长率"))
    # Approximate TTM: latest annual 基本每股收益 if present
    eps_ttm = eps
    work = df.copy()
    work["_rd"] = pd.to_datetime(work["报告期"], errors="coerce")
    annual = work.dropna(subset=["_rd"])
    annual = annual[annual["_rd"].dt.month.eq(12) & annual["_rd"].dt.day.eq(31)]
    annual = annual.sort_values("_rd", ascending=False)
    if not annual.empty:
        eps_ttm = _f(annual.iloc[0].get("基本每股收益")) or eps
    if roe is None and rev_yoy is None and profit_yoy is None and eps is None:
        raise RuntimeError("THS financials missing key metrics")
    return {
        "symbol": code,
        "prefixed": to_prefixed(code),
        "eps": eps,
        "eps_ttm": eps_ttm,
        "bps": bps,
        "roe": roe,
        "revenue_yoy": rev_yoy,
        "net_profit_yoy": profit_yoy,
        "report_date": report_date,
        "field_mapping": {
            "eps": "同花顺·基本每股收益",
            "eps_ttm": "同花顺·最近年报基本每股收益(近似TTM)",
            "bps": "同花顺·每股净资产",
            "roe": "同花顺·净资产收益率",
            "revenue_yoy": "同花顺·营业总收入同比增长率",
            "net_profit_yoy": "同花顺·净利润同比增长率",
        },
    }


def fetch_financials_sina(symbol: str) -> dict[str, Any]:
    """新浪财务分析指标 — 末位备用；调用方应标记 stale-sina。"""
    import akshare as ak

    code = normalize_symbol(symbol)
    # Pull enough history so latest periods are included even if primary years lag
    year = str(max(2018, date.today().year - 3))
    df = ak.stock_financial_analysis_indicator(symbol=code, start_year=year)
    if df is None or df.empty:
        raise RuntimeError("empty Sina financials")
    date_col = "日期" if "日期" in df.columns else None
    if date_col is None:
        raise RuntimeError("Sina financials missing 日期")
    latest = _latest_row_by_report_date(df, date_col)
    report_date = _parse_report_date(latest.get(date_col))
    roe = rev_yoy = profit_yoy = eps = bps = None
    for col in df.columns:
        cs = str(col)
        if "净资产收益率" in cs and roe is None:
            roe = _f(latest[col])
        if "主营业务收入增长率" in cs and rev_yoy is None:
            rev_yoy = _f(latest[col])
        if cs in ("净利润增长率(%)", "净利润增长率") and profit_yoy is None:
            profit_yoy = _f(latest[col])
        if ("每股收益" in cs or cs.upper() == "EPS") and eps is None:
            eps = _f(latest[col])
        if "每股净资产" in cs and bps is None:
            bps = _f(latest[col])
    if report_date is None and roe is None and eps is None:
        raise RuntimeError("Sina financials missing key metrics")
    return {
        "symbol": code,
        "prefixed": to_prefixed(code),
        "eps": eps,
        "eps_ttm": eps,
        "bps": bps,
        "roe": roe,
        "revenue_yoy": rev_yoy,
        "net_profit_yoy": profit_yoy,
        "report_date": report_date,
        "field_mapping": {
            "roe": "新浪·净资产收益率",
            "revenue_yoy": "新浪·主营业务收入增长率",
            "net_profit_yoy": "新浪·净利润增长率",
            "eps": "新浪·每股收益(若有)",
            "bps": "新浪·每股净资产(若有)",
        },
    }


def default_kline_range() -> tuple[str, str]:
    today = date.today()
    end = today.isoformat().replace("-", "")
    start = (today - timedelta(days=120)).isoformat().replace("-", "")
    return start, end


def asof_from_bar_date(d: str) -> datetime:
    try:
        return datetime.strptime(d[:10], "%Y-%m-%d").replace(tzinfo=CN_TZ).astimezone(timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)
