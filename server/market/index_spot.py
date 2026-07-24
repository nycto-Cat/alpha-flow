"""Index spot quotes — dedicated index APIs (never stock 000688 etc.)."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from server.market.failover import SourceSpec, run_chain

logger = logging.getLogger(__name__)

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AlphaFlow/1.0)",
    "Referer": "https://finance.sina.com.cn",
}

# Prefixed keys only — avoids bare-code collision (e.g. 科创50 sh000688 vs 股票 000688).
DEFAULT_WATCH_INDICES: list[dict[str, str]] = [
    {"key": "sh000001", "code": "000001", "market": "sh", "name": "上证指数"},
    {"key": "sz399001", "code": "399001", "market": "sz", "name": "深证成指"},
    {"key": "sz399006", "code": "399006", "market": "sz", "name": "创业板指"},
    {"key": "sh000300", "code": "000300", "market": "sh", "name": "沪深300"},
    {"key": "sh000688", "code": "000688", "market": "sh", "name": "科创50"},
    {"key": "bj899050", "code": "899050", "market": "bj", "name": "北证50"},
]

_DEFAULT_NAME: dict[str, str] = {r["key"]: r["name"] for r in DEFAULT_WATCH_INDICES}

# Eastmoney board slices that cover the default watch set (+ extras for custom env).
_EM_BOARDS = ("上证系列指数", "深证系列指数", "中证系列指数", "沪深重要指数")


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
        if x != x:
            return None
        return x
    except (TypeError, ValueError):
        return None


def parse_index_key(raw: str) -> dict[str, str] | None:
    """Parse ``sh000001`` / ``SZ399001`` / ``bj899050`` into market+code+key."""
    s = (raw or "").strip().lower().replace(".", "")
    if not s:
        return None
    m = re.fullmatch(r"(sh|sz|bj)(\d{6})", s)
    if m:
        market, code = m.group(1), m.group(2)
        key = f"{market}{code}"
        return {
            "key": key,
            "code": code,
            "market": market,
            "name": _DEFAULT_NAME.get(key, code),
        }
    # Reject bare 6-digit — ambiguous with stocks (000001 / 000688).
    return None


def watch_indices_from_settings(raw: str | None = None) -> list[dict[str, str]]:
    """Resolve ALPHAFLOW_WATCH_INDICES (comma-separated prefixed keys)."""
    if raw is None:
        from server.config import get_settings

        raw = get_settings().watch_indices
    text = (raw or "").strip()
    if not text:
        return [dict(x) for x in DEFAULT_WATCH_INDICES]
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for part in text.split(","):
        row = parse_index_key(part)
        if row is None:
            logger.warning("watch_indices skip invalid (need sh/sz/bj+6digits): %r", part)
            continue
        if row["key"] in seen:
            continue
        seen.add(row["key"])
        out.append(row)
    return out or [dict(x) for x in DEFAULT_WATCH_INDICES]


def _em_secid(market: str, code: str) -> str:
    # SH indices → 1.*; SZ/BJ indices → 0.*
    if market == "sh":
        return f"1.{code}"
    return f"0.{code}"


def _sina_list_key(market: str, code: str) -> str:
    """Sina index list uses ``s_`` prefix (distinct from stock hq without s_)."""
    return f"s_{market}{code}"


def _tx_list_key(market: str, code: str) -> str:
    return f"{market}{code}"


def _normalize_amount_wan_or_yuan(raw: float | None) -> float | None:
    """Sina/TX index amount is often 万元; BJ sometimes already yuan."""
    if raw is None:
        return None
    if abs(raw) >= 1e9:
        return raw
    return raw * 10_000.0


def _row(
    *,
    key: str,
    code: str,
    market: str,
    name: str,
    last: float | None,
    change_pct: float | None,
    change: float | None = None,
    amount: float | None = None,
    volume: float | None = None,
    prev_close: float | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "symbol": key,
        "code": code,
        "market": market,
        "name": name or _DEFAULT_NAME.get(key, code),
        "last": last,
        "change": change,
        "change_pct": change_pct,
        "amount": amount,
        "volume": volume,
        "prev_close": prev_close,
    }


def _asof_now_or_close() -> datetime:
    from server.plugins.akshare_bridge import is_cn_a_session, last_session_close_asof

    if is_cn_a_session():
        return datetime.now(timezone.utc)
    return last_session_close_asof()


def fetch_indices_em(wanted: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Eastmoney index spot: secid first (watch list), then akshare boards for gaps."""
    import akshare as ak

    by_code: dict[str, dict[str, Any]] = {}
    _fill_em_secids(wanted, by_code)

    missing = [w for w in wanted if w["code"] not in by_code or by_code[w["code"]].get("last") is None]
    # Boards are slow; only chase gaps when EM already returned something.
    if missing and len(missing) < len(wanted):
        for board in _EM_BOARDS:
            try:
                df = ak.stock_zh_index_spot_em(symbol=board)
            except Exception as exc:  # noqa: BLE001
                logger.info("index em board %s soft-fail: %s", board, exc)
                continue
            if df is None or getattr(df, "empty", True):
                continue
            ccol = "代码" if "代码" in df.columns else None
            if ccol is None:
                continue
            for _, r in df.iterrows():
                code = str(r.get(ccol) or "").strip().zfill(6)
                if not re.fullmatch(r"\d{6}", code):
                    continue
                if by_code.get(code) and by_code[code].get("last") is not None:
                    continue
                by_code[code] = {
                    "name": str(r.get("名称") or "").strip(),
                    "last": _f(r.get("最新价")),
                    "change_pct": _f(r.get("涨跌幅")),
                    "change": _f(r.get("涨跌额")),
                    "amount": _f(r.get("成交额")),
                    "volume": _f(r.get("成交量")),
                    "prev_close": _f(r.get("昨收")),
                }
            missing = [
                w for w in wanted if w["code"] not in by_code or by_code[w["code"]].get("last") is None
            ]
            if not missing:
                break

    out: list[dict[str, Any]] = []
    for w in wanted:
        hit = by_code.get(w["code"])
        if not hit or hit.get("last") is None:
            raise RuntimeError(f"EM index miss: {w['key']}")
        out.append(
            _row(
                key=w["key"],
                code=w["code"],
                market=w["market"],
                name=hit.get("name") or w["name"],
                last=hit.get("last"),
                change_pct=hit.get("change_pct"),
                change=hit.get("change"),
                amount=hit.get("amount"),
                volume=hit.get("volume"),
                prev_close=hit.get("prev_close"),
            )
        )
    return out


def _fill_em_secids(missing: list[dict[str, str]], by_code: dict[str, dict[str, Any]]) -> None:
    """Direct Eastmoney qt/stock/get for index secids (covers 北证50 etc.)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _one(w: dict[str, str]) -> tuple[str, dict[str, Any] | None]:
        secid = _em_secid(w["market"], w["code"])
        try:
            with httpx.Client(
                timeout=4.0,
                headers={**_HTTP_HEADERS, "Referer": "https://quote.eastmoney.com/"},
            ) as client:
                r = client.get(
                    "https://push2.eastmoney.com/api/qt/stock/get",
                    params={
                        "secid": secid,
                        "fields": "f43,f44,f45,f46,f47,f48,f57,f58,f60,f169,f170",
                        "fltt": "2",
                    },
                )
                r.raise_for_status()
                data = (r.json() or {}).get("data") or {}
        except Exception as exc:  # noqa: BLE001
            logger.info("index em secid %s soft-fail: %s", secid, exc)
            return w["code"], None
        last = _f(data.get("f43"))
        if last is None:
            return w["code"], None
        return w["code"], {
            "name": str(data.get("f58") or w["name"]).strip(),
            "last": last,
            "change_pct": _f(data.get("f170")),
            "change": _f(data.get("f169")),
            "amount": _f(data.get("f48")),
            "volume": _f(data.get("f47")),
            "prev_close": _f(data.get("f60")),
        }

    if not missing:
        return
    with ThreadPoolExecutor(max_workers=min(6, len(missing))) as pool:
        futs = [pool.submit(_one, w) for w in missing]
        for fut in as_completed(futs):
            code, hit = fut.result()
            if hit:
                by_code[code] = hit


def fetch_indices_sina(wanted: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Sina hq.sinajs.cn with ``s_`` index keys (not stock list without s_)."""
    keys = [_sina_list_key(w["market"], w["code"]) for w in wanted]
    url = f"https://hq.sinajs.cn/list={','.join(keys)}"
    with httpx.Client(timeout=10.0, headers=_HTTP_HEADERS) as client:
        r = client.get(url)
        r.raise_for_status()
        text = r.content.decode("gbk", errors="replace")

    by_sina: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        m = re.search(r"hq_str_(s_(?:sh|sz|bj)\d{6})=\"([^\"]*)\"", line)
        if not m or not m.group(2):
            continue
        sina_key = m.group(1)  # s_sh000001
        parts = m.group(2).split(",")
        if len(parts) < 4:
            continue
        # name, last, change, change_pct, volume, amount
        last = _f(parts[1])
        change = _f(parts[2]) if len(parts) > 2 else None
        change_pct = _f(parts[3]) if len(parts) > 3 else None
        volume = _f(parts[4]) if len(parts) > 4 else None
        amount = _normalize_amount_wan_or_yuan(_f(parts[5]) if len(parts) > 5 else None)
        pref = sina_key[2:]  # sh000001
        by_sina[pref] = {
            "name": parts[0].strip(),
            "last": last,
            "change": change,
            "change_pct": change_pct,
            "volume": volume,
            "amount": amount,
        }

    out: list[dict[str, Any]] = []
    for w in wanted:
        hit = by_sina.get(w["key"])
        if not hit or hit.get("last") is None:
            raise RuntimeError(f"Sina index miss: {w['key']}")
        out.append(
            _row(
                key=w["key"],
                code=w["code"],
                market=w["market"],
                name=hit.get("name") or w["name"],
                last=hit.get("last"),
                change_pct=hit.get("change_pct"),
                change=hit.get("change"),
                amount=hit.get("amount"),
                volume=hit.get("volume"),
            )
        )
    return out


def fetch_indices_tencent(wanted: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Tencent qt.gtimg.cn index quotes (prefixed sh/sz/bj — not bare stock codes)."""
    keys = [_tx_list_key(w["market"], w["code"]) for w in wanted]
    url = f"https://qt.gtimg.cn/q={','.join(keys)}"
    with httpx.Client(
        timeout=10.0,
        headers={**_HTTP_HEADERS, "Referer": "https://gu.qq.com/"},
    ) as client:
        r = client.get(url)
        r.raise_for_status()
        text = r.content.decode("gbk", errors="replace")

    by_tx: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        m = re.search(r"v_((?:sh|sz|bj)\d{6})=\"([^\"]*)\"", line)
        if not m or not m.group(2):
            continue
        pref = m.group(1)
        p = m.group(2).split("~")
        if len(p) < 33:
            continue
        last = _f(p[3])
        prev = _f(p[4])
        change = _f(p[31])
        change_pct = _f(p[32])
        vol = _f(p[6])
        amount = _normalize_amount_wan_or_yuan(_f(p[37]) if len(p) > 37 else None)
        # Prefer slash detail amount (yuan) when present: last/vol/amount
        if len(p) > 35 and "/" in (p[35] or ""):
            bits = p[35].split("/")
            if len(bits) >= 3:
                amt2 = _f(bits[2])
                if amt2 is not None and amt2 > 0:
                    amount = amt2
        by_tx[pref] = {
            "name": (p[1] or "").strip(),
            "last": last,
            "prev_close": prev,
            "change": change,
            "change_pct": change_pct,
            "volume": vol,
            "amount": amount,
        }

    out: list[dict[str, Any]] = []
    for w in wanted:
        hit = by_tx.get(w["key"])
        if not hit or hit.get("last") is None:
            raise RuntimeError(f"Tencent index miss: {w['key']}")
        out.append(
            _row(
                key=w["key"],
                code=w["code"],
                market=w["market"],
                name=hit.get("name") or w["name"],
                last=hit.get("last"),
                change_pct=hit.get("change_pct"),
                change=hit.get("change"),
                amount=hit.get("amount"),
                volume=hit.get("volume"),
                prev_close=hit.get("prev_close"),
            )
        )
    return out


def fetch_watch_indices(
    wanted: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """
    EM index spot → Sina ``s_`` → Tencent index quote.

    Returns payload for GET /api/indices/spot.
    """
    from server.plugins.akshare_bridge import is_cn_a_session

    items_spec = wanted or watch_indices_from_settings()
    rows, source = run_chain(
        "index_spot:watch",
        [
            SourceSpec(
                "em",
                "akshare.index_spot.em",
                12.0,
                lambda: fetch_indices_em(items_spec),
            ),
            SourceSpec(
                "sina",
                "sina.index_spot",
                12.0,
                lambda: fetch_indices_sina(items_spec),
            ),
            SourceSpec(
                "tx",
                "tencent.index_spot",
                12.0,
                lambda: fetch_indices_tencent(items_spec),
            ),
        ],
        per_source_cooldown=True,
    )
    asof = _asof_now_or_close()
    session_active = is_cn_a_session()
    return {
        "items": rows,
        "count": len(rows),
        "source": source,
        "data_asof": asof.isoformat(),
        "session_active": session_active,
        "refresh_interval_s": 60 if session_active else 300,
    }
