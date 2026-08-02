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


def _levels_from_pairs(pairs: list[tuple[float | None, float | None]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for price, vol in pairs:
        if price is None:
            continue
        out.append({"price": price, "volume": float(vol or 0)})
    return out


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
    pe_ttm: float | None = None,
    pe_static: float | None = None,
    pb: float | None = None,
    turnover_rate: float | None = None,
    volume_ratio: float | None = None,
    amplitude: float | None = None,
    avg_price: float | None = None,
    inner_vol: float | None = None,
    outer_vol: float | None = None,
    total_market_cap: float | None = None,
    circ_market_cap: float | None = None,
    high_52w: float | None = None,
    low_52w: float | None = None,
    limit_up: float | None = None,
    limit_down: float | None = None,
    weibi: float | None = None,
    bids: list[dict[str, Any]] | None = None,
    asks: list[dict[str, Any]] | None = None,
    industry: str | None = None,
    ps_ttm: float | None = None,
    trade_time: datetime | None = None,
) -> dict[str, Any]:
    from server.market.quote_fields import (
        board_label,
        calc_amplitude,
        calc_avg_price,
        calc_limit_prices,
        calc_weibi,
    )

    chg = None
    if last is not None and prev_close not in (None, 0):
        chg = round((last / prev_close - 1.0) * 100, 4)
    if amplitude is None:
        amplitude = calc_amplitude(high, low, prev_close)
    if avg_price is None:
        avg_price = calc_avg_price(amount, volume)
    up, down = calc_limit_prices(prev_close, code)
    if limit_up is None:
        limit_up = up
    if limit_down is None:
        limit_down = down
    bids = bids or []
    asks = asks or []
    if weibi is None and (bids or asks):
        weibi = calc_weibi(bids, asks)
    pe_ttm = pe_ttm if pe_ttm is not None else pe
    return {
        "symbol": code,
        "prefixed": to_prefixed(code),
        "name": name or code,
        "board": board_label(code),
        "last": last,
        "change_pct": chg,
        "open": open_p,
        "high": high,
        "low": low,
        "volume": volume,
        "amount": amount,
        "prev_close": prev_close,
        "avg_price": avg_price,
        "amplitude": amplitude,
        "turnover_rate": turnover_rate,
        "volume_ratio": volume_ratio,
        "inner_vol": inner_vol,
        "outer_vol": outer_vol,
        "pe": pe_ttm,
        "pe_ttm": pe_ttm,
        "pe_static": pe_static,
        "pb": pb,
        "ps_ttm": ps_ttm,
        "total_market_cap": total_market_cap,
        "circ_market_cap": circ_market_cap,
        "high_52w": high_52w,
        "low_52w": low_52w,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "weibi": weibi,
        "industry": industry or "",
        "bid_ask": {"bids": bids, "asks": asks},
        "trade_time": trade_time.isoformat() if isinstance(trade_time, datetime) else trade_time,
    }


def parse_trade_time(*parts: Any) -> datetime | None:
    """Parse Sina/Tencent/EM trade timestamps into timezone-aware UTC datetime."""
    chunks = [str(p).strip() for p in parts if p is not None and str(p).strip()]
    if not chunks:
        return None
    joined = " ".join(chunks)
    # YYYYMMDDHHMMSS
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", joined.replace(" ", "").replace("-", "").replace(":", ""))
    if m and len(joined.replace(" ", "").replace("-", "").replace(":", "")) == 14:
        y, mo, d, h, mi, s = (int(x) for x in m.groups())
        try:
            return datetime(y, mo, d, h, mi, s, tzinfo=CN_TZ).astimezone(timezone.utc)
        except ValueError:
            return None
    # YYYY-MM-DD HH:MM:SS
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y%m%d %H%M%S"):
        try:
            return datetime.strptime(joined[:19], fmt).replace(tzinfo=CN_TZ).astimezone(timezone.utc)
        except ValueError:
            continue
    # unix seconds
    try:
        ts = float(chunks[0])
        if ts > 1e12:
            ts /= 1000.0
        if ts > 1e9:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        pass
    return None


def asof_from_quote(data: dict[str, Any]) -> datetime | None:
    tt = data.get("trade_time")
    if isinstance(tt, datetime):
        return tt if tt.tzinfo else tt.replace(tzinfo=timezone.utc)
    if isinstance(tt, str) and tt:
        try:
            dt = datetime.fromisoformat(tt.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return parse_trade_time(tt)
    return None


def fetch_quote_em(symbol: str) -> dict[str, Any]:
    """Eastmoney push2 single-stock quote (full panel fields + 五档)."""
    code = normalize_symbol(symbol)
    secid = to_em_secid(code)
    fields = (
        "f43,f44,f45,f46,f47,f48,f49,f50,f51,f52,f57,f58,f60,f71,f86,"
        "f116,f117,f127,f161,f162,f163,f164,f167,f168,f169,f170,f171,"
        "f11,f12,f13,f14,f15,f16,f17,f18,f19,f20,"
        "f31,f32,f33,f34,f35,f36,f37,f38,f39,f40"
    )
    last_exc: BaseException | None = None
    for host in (
        "https://82.push2.eastmoney.com/api/qt/stock/get",
        "https://push2.eastmoney.com/api/qt/stock/get",
        "https://push2delay.eastmoney.com/api/qt/stock/get",
    ):
        try:
            with httpx.Client(
                timeout=8.0,
                headers={**_HTTP_HEADERS, "Referer": "https://quote.eastmoney.com/"},
            ) as client:
                r = client.get(host, params={"secid": secid, "fields": fields, "fltt": "2"})
                r.raise_for_status()
                payload = r.json()
            data = (payload or {}).get("data") or {}
            if not data:
                raise RuntimeError(f"empty EM quote from {host}")
            last = _f(data.get("f43"))
            high = _f(data.get("f44"))
            low = _f(data.get("f45"))
            open_p = _f(data.get("f46"))
            vol_hand = _f(data.get("f47"))
            amount = _f(data.get("f48"))
            prev = _f(data.get("f60"))
            if last is not None and last > 10000:
                last, high, low, open_p, prev = (
                    x / 100 if x is not None else None for x in (last, high, low, open_p, prev)
                )
            vol = vol_hand * 100 if vol_hand is not None else None
            pe_ttm = _f(data.get("f162"))
            pe_static = _f(data.get("f163"))
            pb = _f(data.get("f167"))
            if pe_ttm is not None and pe_ttm > 1000:
                pe_ttm = pe_ttm / 100
            if pe_static is not None and pe_static > 1000:
                pe_static = pe_static / 100
            if pb is not None and pb > 100:
                pb = pb / 100
            # bids: f19/f20 … f11/f12 ; asks: f39/f40 … f31/f32
            bids = _levels_from_pairs(
                [
                    (_f(data.get("f19")), _f(data.get("f20"))),
                    (_f(data.get("f17")), _f(data.get("f18"))),
                    (_f(data.get("f15")), _f(data.get("f16"))),
                    (_f(data.get("f13")), _f(data.get("f14"))),
                    (_f(data.get("f11")), _f(data.get("f12"))),
                ]
            )
            asks = _levels_from_pairs(
                [
                    (_f(data.get("f39")), _f(data.get("f40"))),
                    (_f(data.get("f37")), _f(data.get("f38"))),
                    (_f(data.get("f35")), _f(data.get("f36"))),
                    (_f(data.get("f33")), _f(data.get("f34"))),
                    (_f(data.get("f31")), _f(data.get("f32"))),
                ]
            )
            # EM volume levels often in 手 → 股
            for lv in bids + asks:
                lv["volume"] = float(lv.get("volume") or 0) * 100
            # f49 外盘 / f161 内盘（手）→ 股；f116/f117 总/流通市值（元）
            outer_hand = _f(data.get("f49"))
            inner_hand = _f(data.get("f161"))
            out = _quote_payload(
                code=code,
                name=str(data.get("f58") or code),
                last=last,
                prev_close=prev,
                open_p=open_p,
                high=high,
                low=low,
                volume=vol,
                amount=amount,
                pe=pe_ttm,
                pe_ttm=pe_ttm,
                pe_static=pe_static,
                pb=pb,
                turnover_rate=_f(data.get("f168")),
                volume_ratio=_f(data.get("f50")),
                amplitude=_f(data.get("f171")),
                avg_price=_f(data.get("f71")),
                inner_vol=(inner_hand * 100) if inner_hand is not None else None,
                outer_vol=(outer_hand * 100) if outer_hand is not None else None,
                total_market_cap=_f(data.get("f116")),
                circ_market_cap=_f(data.get("f117")),
                limit_up=_f(data.get("f51")),
                limit_down=_f(data.get("f52")),
                industry=str(data.get("f127") or ""),
                bids=bids,
                asks=asks,
                trade_time=parse_trade_time(data.get("f86")),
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
    """Sina hq.sinajs.cn realtime quote (price/volume; no depth/PE)."""
    code = normalize_symbol(symbol)
    pref = to_prefixed(code)
    url = f"https://hq.sinajs.cn/list={pref}"
    with httpx.Client(timeout=8.0, headers=_HTTP_HEADERS) as client:
        r = client.get(url)
        r.raise_for_status()
        text = r.text
    m = re.search(r'="([^"]*)"', text)
    if not m or not m.group(1):
        raise RuntimeError("empty Sina quote")
    parts = m.group(1).split(",")
    if len(parts) < 10:
        raise RuntimeError(f"Sina quote malformed: {parts[:4]}")
    out = _quote_payload(
        code=code,
        name=parts[0],
        last=_f(parts[3]),
        prev_close=_f(parts[2]),
        open_p=_f(parts[1]),
        high=_f(parts[4]),
        low=_f(parts[5]),
        volume=_f(parts[8]),
        amount=_f(parts[9]),
        bids=_levels_from_pairs([(_f(parts[11]) if len(parts) > 11 else None, _f(parts[10]) if len(parts) > 10 else None)]),
        asks=_levels_from_pairs([(_f(parts[21]) if len(parts) > 21 else None, _f(parts[20]) if len(parts) > 20 else None)]),
        trade_time=parse_trade_time(
            parts[30] if len(parts) > 30 else None,
            parts[31] if len(parts) > 31 else None,
        ),
    )
    if out["last"] is None:
        raise RuntimeError("Sina quote missing last")
    return out


def fetch_quote_tencent(symbol: str) -> dict[str, Any]:
    """Tencent qt.gtimg.cn realtime quote — primary backup with full panel + 五档."""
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

    def gp(i: int) -> float | None:
        return _f(p[i]) if len(p) > i else None

    vol_hand = gp(6)
    vol = vol_hand * 100 if vol_hand is not None else None
    amount = gp(37)
    if amount is not None and amount < 1e8:
        # 万元 → 元
        amount = amount * 10000
    # 五档：9..18 bid, 19..28 ask (price,vol pairs); vol in 手
    bids = _levels_from_pairs(
        [(gp(9), gp(10)), (gp(11), gp(12)), (gp(13), gp(14)), (gp(15), gp(16)), (gp(17), gp(18))]
    )
    asks = _levels_from_pairs(
        [(gp(19), gp(20)), (gp(21), gp(22)), (gp(23), gp(24)), (gp(25), gp(26)), (gp(27), gp(28))]
    )
    for lv in bids + asks:
        lv["volume"] = float(lv.get("volume") or 0) * 100
    outer = gp(7)
    inner = gp(8)
    if outer is not None:
        outer *= 100
    if inner is not None:
        inner *= 100
    # 市值字段为亿元
    circ_yi = gp(44)
    total_yi = gp(45)
    out = _quote_payload(
        code=code,
        name=p[1],
        last=gp(3),
        prev_close=gp(4),
        open_p=gp(5),
        high=gp(33),
        low=gp(34),
        volume=vol,
        amount=amount,
        pe=gp(52) or gp(39),
        pe_ttm=gp(52) or gp(39),
        pe_static=gp(53),
        pb=gp(46),
        turnover_rate=gp(38),
        volume_ratio=gp(49),
        amplitude=gp(43),
        avg_price=gp(51),
        inner_vol=inner,
        outer_vol=outer,
        total_market_cap=(total_yi * 1e8) if total_yi is not None else None,
        circ_market_cap=(circ_yi * 1e8) if circ_yi is not None else None,
        high_52w=gp(67),
        low_52w=gp(68),
        limit_up=gp(47),
        limit_down=gp(48),
        weibi=gp(50) if gp(50) is not None else gp(86),
        bids=bids,
        asks=asks,
        trade_time=parse_trade_time(p[30] if len(p) > 30 else None),
    )
    if out["last"] is None:
        raise RuntimeError("Tencent quote missing last")
    return out


def _normalize_bars(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Normalize A-share daily bars. EM has 成交额/涨跌幅/换手率; Tencent amount is volume-in-hands."""
    # EM: 成交额; Sina: amount+turnover; TX: amount often means volume-in-hands (not 成交额)
    has_cny_amount = "成交额" in df.columns
    sina_like = ("turnover" in df.columns or "outstanding_share" in df.columns) and "成交额" not in df.columns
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
        ("涨跌幅", "change_pct"),
        ("pct_chg", "change_pct"),
        ("换手率", "turnover_rate"),
        ("turnover", "turnover_rate"),
    ):
        if src in df.columns and dst not in colmap.values():
            colmap[src] = dst
    if has_cny_amount:
        colmap["成交额"] = "amount"
    elif sina_like and "amount" in df.columns:
        colmap["amount"] = "amount"
        has_cny_amount = True
    d = df.rename(columns=colmap)
    bars: list[dict[str, Any]] = []
    for _, r in d.iterrows():
        vol = _f(r.get("volume"))
        amt = _f(r.get("amount")) if has_cny_amount else None
        if vol is None and not has_cny_amount:
            vtx = _f(r.get("amount"))
            vol = (vtx * 100) if vtx is not None else 0.0
        dt = str(r.get("date"))[:10]
        o, h, lo, c = _f(r.get("open")), _f(r.get("high")), _f(r.get("low")), _f(r.get("close"))
        if c is None:
            continue
        bar: dict[str, Any] = {
            "date": dt,
            "open": o if o is not None else c,
            "high": h if h is not None else c,
            "low": lo if lo is not None else c,
            "close": c,
            "volume": float(vol or 0),
        }
        if amt is not None:
            bar["amount"] = float(amt)
        chg = _f(r.get("change_pct"))
        if chg is not None:
            bar["change_pct"] = float(chg)
        tr = _f(r.get("turnover_rate"))
        if tr is not None:
            # Sina turnover may be fraction (0.02); EM is percent (2.0)
            if 0 < abs(tr) < 0.5:
                tr = tr * 100.0
            bar["turnover_rate"] = float(tr)
        bars.append(bar)
    if not bars:
        raise RuntimeError("empty kline bars")
    return bars


def enrich_hist_bars(
    bars: list[dict[str, Any]],
    *,
    source_tag: str,
) -> list[dict[str, Any]]:
    """Fill change_pct / amount for TX (or any sparse source); mark estimated amount."""
    out: list[dict[str, Any]] = []
    prev_close: float | None = None
    is_tx = "tx" in (source_tag or "").lower() or "tencent" in (source_tag or "").lower()
    for b in sorted(bars, key=lambda x: str(x.get("date") or "")):
        row = dict(b)
        close = _f(row.get("close"))
        if close is None:
            continue
        if row.get("change_pct") is None and prev_close is not None and prev_close != 0:
            row["change_pct"] = round((close - prev_close) / prev_close * 100.0, 4)
        o = _f(row.get("open"))
        h = _f(row.get("high"))
        lo = _f(row.get("low"))
        avg_parts = [x for x in (o, h, lo, close) if x is not None]
        avg = sum(avg_parts) / len(avg_parts) if avg_parts else close
        amt = _f(row.get("amount"))
        vol = float(row.get("volume") or 0)
        if amt is None:
            # 成交额 ≈ volume(股或手口径随源) × 均价；标注 estimated
            row["amount"] = float(vol) * float(avg)
            row["amount_estimated"] = True
        if is_tx:
            row["turnover_rate"] = None
        prev_close = close
        out.append(row)
    return out


def fetch_kline_em(symbol: str, start_s: str, end_s: str, adjust: str) -> list[dict[str, Any]]:
    import akshare as ak

    from server.market.errors import NoDataError
    from server.market.no_proxy import without_system_proxy

    code = normalize_symbol(symbol)
    window = f"{start_s}-{end_s}"
    with without_system_proxy():
        df = ak.stock_zh_a_hist(
            symbol=code,
            period="daily",
            start_date=start_s,
            end_date=end_s,
            adjust=adjust or "qfq",
        )
    if df is None or getattr(df, "empty", True):
        raise NoDataError(
            "empty EM kline",
            symbol=code,
            window=window,
            source="akshare.kline.em",
        )
    return _normalize_bars(df)


def fetch_kline_tx(symbol: str, start_s: str, end_s: str, adjust: str) -> list[dict[str, Any]]:
    import akshare as ak

    from server.market.errors import NoDataError
    from server.market.no_proxy import without_system_proxy

    pref = to_prefixed(symbol)
    code = normalize_symbol(symbol)
    window = f"{start_s}-{end_s}"
    with without_system_proxy():
        df = ak.stock_zh_a_hist_tx(
            symbol=pref,
            start_date=start_s,
            end_date=end_s,
            adjust=adjust or "qfq",
        )
    if df is None or getattr(df, "empty", True):
        raise NoDataError(
            "empty Tencent kline",
            symbol=code,
            window=window,
            source="akshare.kline.tx",
        )
    return _normalize_bars(df)


def fetch_kline_sina(symbol: str, start_s: str, end_s: str, adjust: str) -> list[dict[str, Any]]:
    import akshare as ak

    from server.market.errors import NoDataError
    from server.market.no_proxy import without_system_proxy

    pref = to_prefixed(symbol)
    code = normalize_symbol(symbol)
    window = f"{start_s}-{end_s}"
    with without_system_proxy():
        df = ak.stock_zh_a_daily(
            symbol=pref,
            start_date=start_s,
            end_date=end_s,
            adjust=adjust or "qfq",
        )
    if df is None or getattr(df, "empty", True):
        raise NoDataError(
            "empty Sina kline",
            symbol=code,
            window=window,
            source="akshare.kline.sina",
        )
    return _normalize_bars(df)


def fetch_daily_hist_failover(
    symbol: str,
    start: str,
    end: str,
    *,
    adjust: str = "qfq",
) -> tuple[list[dict[str, Any]], str]:
    """EM hist → Sina daily → TX hist (stock_daily backfill order)."""
    from server.market.failover import SourceSpec, run_chain

    code = normalize_symbol(symbol)
    start_s = start.replace("-", "")[:8]
    end_s = end.replace("-", "")[:8]
    start_iso = f"{start_s[:4]}-{start_s[4:6]}-{start_s[6:8]}" if len(start_s) == 8 else start[:10]
    end_iso = f"{end_s[:4]}-{end_s[4:6]}-{end_s[6:8]}" if len(end_s) == 8 else end[:10]
    window = f"{start_iso}:{end_iso}"
    adj = adjust if adjust is not None else "qfq"

    bars, tag = run_chain(
        f"stock_daily_backfill:{code}:{adj or 'raw'}",
        [
            SourceSpec(
                "em",
                "akshare.kline.em",
                25.0,
                lambda: fetch_kline_em(code, start_s, end_s, adj),
            ),
            SourceSpec(
                "sina",
                "akshare.kline.sina",
                25.0,
                lambda: fetch_kline_sina(code, start_s, end_s, adj),
            ),
            SourceSpec(
                "tx",
                "akshare.kline.tx",
                25.0,
                lambda: fetch_kline_tx(code, start_s, end_s, adj),
            ),
        ],
        per_source_cooldown=True,
        primary_probe_shared_key=f"stock_daily_backfill:{adj or 'raw'}:primary_probe",
        symbol=code,
        window=window,
    )
    return enrich_hist_bars(bars, source_tag=tag), tag


def _fetch_em_mainfina_df(em_symbol: str) -> pd.DataFrame:
    """东财 RPT_F10_FINANCE_MAINFINADATA — guard null `result` (akshare crashes)."""
    url = "https://datacenter.eastmoney.com/securities/api/data/get"
    params = {
        "type": "RPT_F10_FINANCE_MAINFINADATA",
        "sty": "APP_F10_MAINFINADATA",
        "quoteColumns": "",
        "filter": f'(SECUCODE="{em_symbol}")',
        "p": "1",
        "ps": "200",
        "sr": "-1",
        "st": "REPORT_DATE",
        "source": "HSF10",
        "client": "PC",
    }
    headers = {
        **_HTTP_HEADERS,
        "Referer": "https://emweb.securities.eastmoney.com/",
    }
    with httpx.Client(timeout=15.0, headers=headers, follow_redirects=True) as client:
        r = client.get(url, params=params)
        r.raise_for_status()
        payload = r.json()
    if not isinstance(payload, dict):
        raise RuntimeError("EM financials: unexpected JSON")
    result = payload.get("result")
    if result is None:
        raise RuntimeError("EM financials empty (result is null)")
    rows = result.get("data") if isinstance(result, dict) else None
    if not rows:
        raise RuntimeError("EM financials empty (no data rows)")
    return pd.DataFrame(rows)


def _fetch_ths_abstract_df(code: str) -> pd.DataFrame:
    """同花顺 finance.html #main JSON — guard missing node (akshare crashes on None.string)."""
    import json

    from bs4 import BeautifulSoup

    url = f"https://basic.10jqka.com.cn/new/{code}/finance.html"
    headers = {
        **_HTTP_HEADERS,
        "Referer": "https://basic.10jqka.com.cn/",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
    }
    with httpx.Client(timeout=15.0, headers=headers, follow_redirects=True) as client:
        r = client.get(url)
        r.raise_for_status()
        text = r.text
    soup = BeautifulSoup(text, features="lxml")
    node = soup.find(name="p", attrs={"id": "main"})
    if node is None:
        raise RuntimeError("THS financials empty (page missing #main)")
    data_text = node.string if node.string is not None else node.get_text()
    if not data_text or not str(data_text).strip():
        raise RuntimeError("THS financials empty (#main has no JSON)")
    data_json = json.loads(str(data_text))
    title = data_json.get("title") or []
    report = data_json.get("report") or []
    if not report or len(report) < 2:
        raise RuntimeError("THS financials empty (no report table)")
    df_index = [item[0] if isinstance(item, list) else item for item in title]
    temp_df = pd.DataFrame(report[1:], columns=report[0], index=df_index[1:])
    temp_df = temp_df.T
    temp_df.reset_index(inplace=True)
    temp_df.rename(columns={"index": "报告期"}, inplace=True)
    temp_df.sort_values(by="报告期", ignore_index=True, inplace=True)
    return temp_df


def fetch_financials_em(symbol: str) -> dict[str, Any]:
    """东财财务主要指标（按报告期）— 不含市价 PE/PB。"""
    code = normalize_symbol(symbol)
    df = _fetch_em_mainfina_df(to_em_symbol_dot(code))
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
    code = normalize_symbol(symbol)
    df = _fetch_ths_abstract_df(code)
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
