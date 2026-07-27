"""akshare_bridge — realtime A-share quote/news + macro (active).

Performance: all akshare calls via asyncio.to_thread, 15s timeout, 2 retries
(exponential backoff). Spot board responses cached 60s in-memory.

Symbol: accept 600519 externally; normalize to sh600519 / sz000001 internally.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pandas as pd

from server.core.tools import ToolResult, require_symbol
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
REQUEST_TIMEOUT_S = 15.0
MAX_ATTEMPTS = 3  # 1 + 2 retries
SPOT_CACHE_TTL_S = 60.0

_LAST_SUCCESS: dict[str, datetime] = {}
_LAST_ASOF: dict[str, datetime] = {}
_LAST_ERROR: dict[str, str] = {}

# EM 个股新闻：连续失败 ≥3 次后本进程跳过（重启重置）
_EM_NEWS_FAIL_COUNT = 0
_EM_NEWS_DEAD = False
_EM_NEWS_FAIL_THRESHOLD = 3

# Spot board cache: {key: (fetched_at_monotonic, dataframe)}
_SPOT_CACHE: dict[str, tuple[float, pd.DataFrame]] = {}

# Multi-source failover — EM → Tencent → Sina
SOURCE_SPOT_EM = "akshare.spot_em"
SOURCE_SPOT_TX = "akshare.spot_tx"
SOURCE_SPOT_SINA = "akshare.spot_sina"
_SPOT_SOURCE: str = SOURCE_SPOT_EM
_SPOT_FAILOVER_KEY = "spot_board"

_PRIMARY_TIMEOUT_S = 90.0  # full EM board often 50–70s on this host
_TX_TIMEOUT_S = 90.0
_BACKUP_TIMEOUT_S = 60.0
_PRIMARY_FAIL_THRESHOLD = 3
_PRIMARY_COOLDOWN_S = 30 * 60

_source_last_error: dict[str, str] = {}

MONTHS = 24


def spot_board_source() -> str:
    """Provenance tag for the last successful full-board pull."""
    return _SPOT_SOURCE


def clear_spot_board_cache() -> None:
    """Drop in-memory board cache (forced snapshot refresh)."""
    _SPOT_CACHE.clear()


def spot_failover_status() -> dict[str, Any]:
    """In-memory failover counters (for logs / diagnostics)."""
    from server.market.failover import failover_status

    fo = failover_status(_SPOT_FAILOVER_KEY)
    sources = fo.get("sources") or {}
    em = sources.get("em") or {}
    return {
        "source": _SPOT_SOURCE,
        "primary": SOURCE_SPOT_EM,
        "chain": [SOURCE_SPOT_EM, SOURCE_SPOT_TX, SOURCE_SPOT_SINA],
        "backup": SOURCE_SPOT_TX,
        "tertiary": SOURCE_SPOT_SINA,
        "primary_fail_count": em.get("fail_count", fo.get("fail_count", 0)),
        "primary_cooldown_remaining_s": em.get(
            "cooldown_remaining_s", fo.get("cooldown_remaining_s", 0)
        ),
        "primary_skipped": bool(em.get("skipped", fo.get("skipped"))),
        "sources": sources,
        "last_errors": dict(_source_last_error),
        "last_source": fo.get("last_source") or _SPOT_SOURCE,
    }


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_cn() -> datetime:
    return datetime.now(CN_TZ)


def _touch(key: str, asof: datetime | None) -> None:
    _LAST_SUCCESS[key] = _now()
    if asof is not None:
        if asof.tzinfo is None:
            asof = asof.replace(tzinfo=timezone.utc)
        _LAST_ASOF[key] = asof
    _LAST_ERROR.pop(key, None)


def _fail(key: str, err: str) -> None:
    _LAST_ERROR[key] = err
    logger.warning("akshare_bridge %s failed: %s", key, err)


# ----- symbol normalize -----


def normalize_symbol(symbol: str) -> str:
    """Accept 600519 / sh600519 / SZ000001 → bare 6-digit code."""
    s = (symbol or "").strip().upper()
    s = s.replace(".SH", "").replace(".SZ", "").replace(".BJ", "")
    if s.startswith(("SH", "SZ", "BJ")) and len(s) >= 8:
        s = s[2:]
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else s


def to_prefixed(symbol: str) -> str:
    """Internal format: sh600519 / sz000001 / bj8xxxxx."""
    code = normalize_symbol(symbol)
    if not re.fullmatch(r"\d{6}", code):
        return code
    if code.startswith(("5", "6", "9")):
        return f"sh{code}"
    if code.startswith(("4", "8")):
        return f"bj{code}"
    return f"sz{code}"


def to_em_secid(symbol: str) -> str:
    """Eastmoney secid: 1.600519 (SH) / 0.000001 (SZ)."""
    code = normalize_symbol(symbol)
    pref = to_prefixed(code)
    if pref.startswith("sh"):
        return f"1.{code}"
    if pref.startswith("bj"):
        return f"0.{code}"
    return f"0.{code}"


# ----- trading calendar (simplified CN A-share sessions) -----


def is_cn_a_session(now: datetime | None = None) -> bool:
    """True during Mon–Fri 09:30–11:30 / 13:00–15:00 Asia/Shanghai (no holiday calendar)."""
    now = now or _now_cn()
    if now.tzinfo is None:
        now = now.replace(tzinfo=CN_TZ)
    else:
        now = now.astimezone(CN_TZ)
    if now.weekday() >= 5:
        return False
    t = now.hour * 60 + now.minute
    morning = 9 * 60 + 30 <= t <= 11 * 60 + 30
    afternoon = 13 * 60 <= t <= 15 * 60
    return morning or afternoon


def last_session_close_asof(now: datetime | None = None) -> datetime:
    """Last *completed* regular close (15:00 CN) as UTC.

    Before today's 15:00 (pre-open, lunch, or morning/afternoon session),
    returns the previous weekday's close — never a future timestamp.
    """
    now = now or _now_cn()
    if now.tzinfo is None:
        now = now.replace(tzinfo=CN_TZ)
    else:
        now = now.astimezone(CN_TZ)
    d = now.date()
    # walk back to weekday
    while d.weekday() >= 5:
        d = d - timedelta(days=1)
    close_cn = datetime(d.year, d.month, d.day, 15, 0, tzinfo=CN_TZ)
    if now < close_cn:
        # Today's cash auction not finished → previous weekday close
        d = d - timedelta(days=1)
        while d.weekday() >= 5:
            d = d - timedelta(days=1)
        close_cn = datetime(d.year, d.month, d.day, 15, 0, tzinfo=CN_TZ)
    return close_cn.astimezone(timezone.utc)


# ----- async thread bridge -----


async def _ak_call_async(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    last_exc: BaseException | None = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(fn, *args, **kwargs),
                timeout=REQUEST_TIMEOUT_S,
            )
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < MAX_ATTEMPTS - 1:
                delay = 0.5 * (2**attempt)
                logger.info(
                    "akshare retry %s/%s after %s: %s",
                    attempt + 1,
                    MAX_ATTEMPTS - 1,
                    type(exc).__name__,
                    exc,
                )
                await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc


def _ak_call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Sync ToolHandler entry: bridge ``_ak_call_async`` onto the main loop.

    ``_ak_call_async`` only does ``asyncio.to_thread(akshare_fn)`` (HTTP / DF) and
    does not touch shared asyncpg. Still use ``run_coro_on_main`` so we never spawn
    a nested loop while the uvicorn loop is live (after ``to_thread(run_tool)``).
    """
    from server.core.loopref import run_coro_on_main

    async def _runner() -> Any:
        return await _ak_call_async(fn, *args, **kwargs)

    return run_coro_on_main(
        lambda: _runner(),
        timeout=REQUEST_TIMEOUT_S * MAX_ATTEMPTS + 30,
        label="akshare",
    )


def _friendly_err(exc: BaseException) -> str:
    msg = str(exc) or type(exc).__name__
    low = msg.lower()
    if any(
        x in low
        for x in ("connection", "timed out", "timeout", "disconnected", "unreachable", "name or service")
    ):
        return f"数据源暂时不可用（网络/超时）：{msg[:160]}"
    # Already localized / actionable — don't double-wrap
    if any(x in msg for x in ("无个股财报", "财报三源均失败", "代码歧义", "请换股票", "请改用")):
        return msg[:240]
    return f"数据获取失败：{msg[:200]}"


def _err_result(tool: str, source: str, exc: BaseException, *, symbol: str | None = None) -> ToolResult:
    _fail(tool, str(exc))
    data: dict[str, Any] = {"error": str(exc), "ok": False}
    if symbol:
        data["symbol"] = normalize_symbol(symbol)
    return ToolResult(
        data=data,
        summary=_friendly_err(exc),
        source=source,
        data_asof=_now(),
    )


# ----- datetime helpers (shared with macro) -----


def _to_dt(val: Any) -> datetime | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day, tzinfo=timezone.utc)
    if isinstance(val, pd.Timestamp):
        dt = val.to_pydatetime()
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    s = str(val).strip()
    m = re.match(r"(\d{4})\s*年\s*(\d{1,2})\s*月", s)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), 1, tzinfo=timezone.utc)
    if re.fullmatch(r"\d{6}", s):
        return datetime(int(s[:4]), int(s[4:6]), 1, tzinfo=timezone.utc)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d", "%Y%m%d"):
        try:
            if fmt == "%Y%m%d":
                raw = s[:8]
            elif " " in fmt:
                raw = s[:19] if fmt.endswith("%S") else s[:16]
            else:
                raw = s[:10]
            naive = datetime.strptime(raw.replace("/", "-") if fmt != "%Y%m%d" else raw, fmt)
            # Market timestamps without TZ are China local
            if " " in fmt:
                return naive.replace(tzinfo=CN_TZ).astimezone(timezone.utc)
            return naive.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        parsed = pd.to_datetime(s)
        dt = parsed.to_pydatetime()
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        return None


# ----- spot cache / multi-source failover -----


def _is_network_exc(exc: BaseException) -> bool:
    msg = str(exc).lower()
    name = type(exc).__name__.lower()
    needles = (
        "connection",
        "disconnected",
        "timed out",
        "timeout",
        "proxy",
        "unreachable",
        "reset",
        "ssl",
        "name or service",
        "temporarily unavailable",
    )
    return any(x in msg or x in name for x in needles)


def _looks_like_proxy_tun(exc: BaseException | str) -> bool:
    text = f"{type(exc).__name__ if not isinstance(exc, str) else ''} {exc}".lower()
    return any(
        x in text
        for x in (
            "remotedisconnected",
            "remote end closed",
            "proxyerror",
            "tunnel connection failed",
            "cannot connect to proxy",
            "proxyerror(",
        )
    )


def _run_with_timeout(fn: Callable[[], Any], timeout_s: float, *, label: str) -> Any:
    """Run sync fn in a worker thread; raise TimeoutError on overrun."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(fn)
        try:
            return fut.result(timeout=timeout_s)
        except concurrent.futures.TimeoutError as exc:
            raise TimeoutError(f"{label} timed out after {timeout_s:.0f}s") from exc


def _normalize_sina_spot(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "代码" not in out.columns:
        return out
    code_col = out["代码"]
    # Duplicate rename targets can yield a DataFrame instead of Series
    if isinstance(code_col, pd.DataFrame):
        code_col = code_col.iloc[:, 0]
        out = out.loc[:, ~out.columns.duplicated()].copy()
        out["代码"] = code_col
    out["代码"] = (
        code_col.astype(str).str.replace(r"^(sh|sz|bj)", "", regex=True).str.zfill(6)
    )
    return out


def _fetch_spot_em() -> pd.DataFrame:
    """Primary: Eastmoney full A board, including 所属行业 (clist f100).

    Mirrors ``ak.stock_zh_a_spot_em`` but requests ``f100`` so行情中心 can show industry.
    """
    import pandas as pd
    from akshare.utils.func import fetch_paginated_data

    url = "https://82.push2.eastmoney.com/api/qt/clist/get"
    params = {
        "pn": "1",
        "pz": "100",
        "po": "1",
        "np": "1",
        "ut": "bd1d9ddb04089700cf9c27f6f7426281",
        "fltt": "2",
        "invt": "2",
        "fid": "f12",
        "fs": "m:0 t:6,m:0 t:80,m:1 t:2,m:1 t:23,m:0 t:81 s:2048",
        "fields": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f12,f13,f14,f15,f16,f17,f18,"
        "f20,f21,f23,f24,f25,f22,f11,f62,f128,f136,f115,f152,f100",
    }
    raw = fetch_paginated_data(url, params)
    rename = {
        "f12": "代码",
        "f14": "名称",
        "f2": "最新价",
        "f3": "涨跌幅",
        "f4": "涨跌额",
        "f5": "成交量",
        "f6": "成交额",
        "f7": "振幅",
        "f15": "最高",
        "f16": "最低",
        "f17": "今开",
        "f18": "昨收",
        "f10": "量比",
        "f8": "换手率",
        "f9": "市盈率-动态",
        "f23": "市净率",
        "f20": "总市值",
        "f21": "流通市值",
        "f22": "涨速",
        "f11": "5分钟涨跌",
        "f24": "60日涨跌幅",
        "f25": "年初至今涨跌幅",
        "f100": "所属行业",
    }
    df = raw.rename(columns=rename)
    keep = [
        "代码",
        "名称",
        "最新价",
        "涨跌幅",
        "涨跌额",
        "成交量",
        "成交额",
        "振幅",
        "最高",
        "最低",
        "今开",
        "昨收",
        "量比",
        "换手率",
        "市盈率-动态",
        "市净率",
        "总市值",
        "流通市值",
        "涨速",
        "5分钟涨跌",
        "60日涨跌幅",
        "年初至今涨跌幅",
        "所属行业",
    ]
    missing = [c for c in keep if c not in df.columns]
    if missing:
        raise RuntimeError(f"EM spot missing columns: {missing}")
    df = df[keep].copy()
    df.insert(0, "序号", range(1, len(df) + 1))
    for col in keep:
        if col in ("代码", "名称", "所属行业"):
            continue
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["所属行业"] = (
        df["所属行业"].astype(str).str.strip().replace({"nan": "", "None": "", "-": ""})
    )
    if df.empty:
        raise RuntimeError("empty board from stock_zh_a_spot_em")
    return df


def _fetch_spot_sina() -> pd.DataFrame:
    """Backup: Sina full A board with parallel page fetch (ThreadPoolExecutor 8)."""
    import time as _time

    import pandas as pd
    import requests
    from akshare.stock.stock_zh_a_sina import (
        _get_zh_a_page_count,
        zh_sina_a_stock_payload,
        zh_sina_a_stock_url,
    )
    from akshare.utils import demjson

    t0 = _time.monotonic()
    page_count = int(_get_zh_a_page_count())
    workers = min(8, max(1, page_count))

    def _one_page(page: int) -> list[dict]:
        payload = dict(zh_sina_a_stock_payload)
        payload.update({"page": str(page)})
        r = requests.get(zh_sina_a_stock_url, params=payload, timeout=20)
        r.raise_for_status()
        data_json = demjson.decode(r.text)
        if not isinstance(data_json, list):
            return []
        return data_json

    rows: list[dict] = []
    errors: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_one_page, p): p for p in range(1, page_count + 1)}
        for fut in concurrent.futures.as_completed(futs):
            page = futs[fut]
            try:
                part = fut.result()
                if part:
                    rows.extend(part)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"page{page}:{type(exc).__name__}")

    elapsed = _time.monotonic() - t0
    sched = logging.getLogger("alphaflow.scheduler")
    if not rows:
        msg = f"empty board from stock_zh_a_spot (pages={page_count} errors={errors[:5]})"
        sched.info(
            "spot source %s failed elapsed=%.1fs pages=%d errors=%s",
            SOURCE_SPOT_SINA,
            elapsed,
            page_count,
            errors[:8],
        )
        raise RuntimeError(msg)

    big_df = pd.DataFrame(rows)
    # Align with akshare.stock_zh_a_spot column handling
    try:
        big_df = big_df.astype(
            {
                "trade": "float",
                "pricechange": "float",
                "changepercent": "float",
                "buy": "float",
                "sell": "float",
                "settlement": "float",
                "open": "float",
                "high": "float",
                "low": "float",
                "volume": "float",
                "amount": "float",
                "per": "float",
                "pb": "float",
                "mktcap": "float",
                "nmc": "float",
                "turnoverratio": "float",
            },
            errors="ignore",
        )
    except (TypeError, ValueError, KeyError):
        pass

    # Raw sina JSON keys → Chinese columns used downstream (one source key per target)
    rename_map = {
        "symbol": "代码",
        "name": "名称",
        "trade": "最新价",
        "pricechange": "涨跌额",
        "changepercent": "涨跌幅",
        "buy": "买入",
        "sell": "卖出",
        "settlement": "昨收",
        "open": "今开",
        "high": "最高",
        "low": "最低",
        "volume": "成交量",
        "amount": "成交额",
        "ticktime": "时间戳",
    }
    if "symbol" in big_df.columns or "trade" in big_df.columns:
        big_df = big_df.rename(columns={k: v for k, v in rename_map.items() if k in big_df.columns})
        big_df = big_df.loc[:, ~big_df.columns.duplicated()]

    keep = [
        "代码",
        "名称",
        "最新价",
        "涨跌额",
        "涨跌幅",
        "买入",
        "卖出",
        "昨收",
        "今开",
        "最高",
        "最低",
        "成交量",
        "成交额",
        "时间戳",
    ]
    present = [c for c in keep if c in big_df.columns]
    if len(present) < 3:
        # Last resort: use upstream serial API (slower) if schema unexpected
        sched.info(
            "spot source %s parallel schema unexpected cols=%s elapsed=%.1fs — fallback serial",
            SOURCE_SPOT_SINA,
            list(big_df.columns)[:12],
            elapsed,
        )
        import akshare as ak

        df = ak.stock_zh_a_spot()
        if df is None or getattr(df, "empty", True):
            raise RuntimeError("empty board from stock_zh_a_spot")
        sched.info(
            "spot source %s success mode=serial rows=%d elapsed=%.1fs",
            SOURCE_SPOT_SINA,
            len(df),
            _time.monotonic() - t0,
        )
        return _normalize_sina_spot(df)

    big_df = big_df[present]
    sched.info(
        "spot source %s success mode=parallel rows=%d pages=%d workers=%d elapsed=%.1fs errors=%d",
        SOURCE_SPOT_SINA,
        len(big_df),
        page_count,
        workers,
        elapsed,
        len(errors),
    )
    return _normalize_sina_spot(big_df)


def _record_source_error(source: str, exc: BaseException) -> None:
    msg = f"{type(exc).__name__}: {exc}"
    _source_last_error[source] = msg[:300]
    logger.warning("spot source %s failed: %s", source, msg)


def _compose_all_sources_failed(errors: dict[str, str]) -> str:
    parts = [f"{src}: {err}" for src, err in errors.items()]
    detail = "；".join(parts) if parts else "unknown"
    hint = ""
    if any(_looks_like_proxy_tun(e) for e in errors.values()):
        hint = (
            "。疑似代理 TUN 模式劫持，请关闭代理工具 TUN 模式或配置直连规则"
            "（push2*.eastmoney.com / qt.gtimg.cn / 新浪行情域名）"
        )
    return f"全 A 快照全部数据源失败：{detail}{hint}"


def _fetch_spot_tx() -> pd.DataFrame:
    from server.market.spot_tencent import fetch_spot_tencent_board

    return fetch_spot_tencent_board()


def _pull_spot_board_failover() -> tuple[pd.DataFrame, str]:
    """
    EM (15s) → Tencent (45s) → Sina (60s).
    Each source: independent fail count + 30min cooldown / probe.
    """
    global _SPOT_SOURCE

    from server.market.failover import SourceSpec, run_chain
    from server.market.spot_tencent import remember_universe_codes

    t0 = time.monotonic()
    try:
        df, tag = run_chain(
            _SPOT_FAILOVER_KEY,
            [
                SourceSpec("em", SOURCE_SPOT_EM, _PRIMARY_TIMEOUT_S, _fetch_spot_em),
                SourceSpec("tx", SOURCE_SPOT_TX, _TX_TIMEOUT_S, _fetch_spot_tx),
                SourceSpec("sina", SOURCE_SPOT_SINA, _BACKUP_TIMEOUT_S, _fetch_spot_sina),
            ],
            fail_threshold=_PRIMARY_FAIL_THRESHOLD,
            cooldown_s=_PRIMARY_COOLDOWN_S,
            per_source_cooldown=True,
        )
    except RuntimeError as exc:
        # Mirror errors into _source_last_error for diagnostics
        text = str(exc)
        for src in (SOURCE_SPOT_EM, SOURCE_SPOT_TX, SOURCE_SPOT_SINA):
            if src in text and src not in _source_last_error:
                _source_last_error[src] = text[:300]
        raise RuntimeError(
            _compose_all_sources_failed(dict(_source_last_error) or {"all": text})
        ) from exc

    _SPOT_SOURCE = tag
    _source_last_error.pop(tag, None)
    if "代码" in df.columns:
        remember_universe_codes(df["代码"].astype(str).tolist())
    logger.info(
        "spot board via %s rows=%d elapsed=%.1fs",
        tag,
        len(df),
        time.monotonic() - t0,
    )
    logging.getLogger("alphaflow.scheduler").info(
        "spot failover chose %s rows=%d elapsed=%.1fs",
        tag,
        len(df),
        time.monotonic() - t0,
    )
    return df, tag


def _get_spot_board() -> pd.DataFrame:
    global _SPOT_SOURCE

    # Cache key includes last completed session close date so after-hours
    # boards never span across trading days.
    close_key = last_session_close_asof().astimezone(CN_TZ).strftime("%Y%m%d")
    key = f"stock_zh_a_spot_board:{close_key}"
    now_m = time.monotonic()
    hit = _SPOT_CACHE.get(key)
    if hit and (now_m - hit[0]) < SPOT_CACHE_TTL_S:
        return hit[1]

    # Drop stale keys from other close dates
    for k in list(_SPOT_CACHE.keys()):
        if k.startswith("stock_zh_a_spot_board:") and k != key:
            _SPOT_CACHE.pop(k, None)

    df, source = _pull_spot_board_failover()
    if df is None or getattr(df, "empty", True):
        raise RuntimeError("empty spot board")
    _SPOT_SOURCE = source
    _SPOT_CACHE[key] = (now_m, df)
    return df


def _row_float(row: Any, *keys: str, default: float | None = None) -> float | None:
    for k in keys:
        if k in row.index if hasattr(row, "index") else k in row:
            try:
                v = row[k]
                if v is None or (isinstance(v, float) and pd.isna(v)):
                    continue
                return float(v)
            except (TypeError, ValueError):
                continue
    return default


# ========== Market tools ==========


def query_quote(
    symbol: str | None = None,
    skip_week52: bool = False,
    **_extra: Any,
) -> ToolResult:
    """Realtime quote: EM push2 → Tencent gtimg → Sina hq (same chain as spot board).

    skip_week52: when True, omit nested 400d kline fetch for 52w high/low
    (overview fills them from the parallel kline bars instead).
    """
    from server.market.failover import SourceSpec, run_chain
    from server.market import instrument_registry as ireg
    from server.market import symbol_sources as ss
    from server.market.quote_fields import annotate_quote_fields

    code_in, err = require_symbol(symbol, source="akshare.quote")
    if err is not None:
        return err
    if _extra.get("skip_week52") is not None:
        skip_week52 = bool(_extra.get("skip_week52"))
    try:
        resolved = ireg.resolve_stock(code_in)
    except ValueError as exc:
        return ToolResult(
            data={"ok": False, "error": str(exc), "symbol": code_in},
            summary=str(exc),
            source="akshare.quote.resolve",
            data_asof=_now(),
            granularity="realtime",
        )
    code = resolved["code"]
    try:
        data, tag = run_chain(
            f"quote:{code}",
            [
                SourceSpec("em", "akshare.quote.em", 8.0, lambda: ss.fetch_quote_em(code)),
                SourceSpec("tencent", "tencent.gtimg", 8.0, lambda: ss.fetch_quote_tencent(code)),
                SourceSpec("sina", "sina.hq", 8.0, lambda: ss.fetch_quote_sina(code)),
            ],
        )
        # Prefer exchange trade time; fall back to session-aware close/now
        asof = ss.asof_from_quote(data)
        if asof is None:
            asof = _now() if is_cn_a_session() else last_session_close_asof()
        try:
            ireg.assert_name_matches_stock(
                code=code,
                got_name=str(data.get("name") or ""),
                expected_name=resolved.get("name"),
            )
        except ValueError as nexc:
            return ToolResult(
                data={"ok": False, "error": str(nexc), "symbol": code, "got_name": data.get("name")},
                summary=str(nexc),
                source=tag,
                data_asof=asof,
                granularity="realtime",
            )
        data["symbol"] = code
        data["prefixed"] = resolved["prefixed"]
        if resolved.get("name") and not data.get("name"):
            data["name"] = resolved["name"]
        _touch("quote", asof)
        asof_s = asof.isoformat() if hasattr(asof, "isoformat") else str(asof)
        missing: dict[str, str] = {}
        field_sources: dict[str, str] = {}
        field_asof: dict[str, str | None] = {}

        # EM primary may omit depth/caps after hours — backfill those fields from Tencent
        if tag.startswith("akshare.quote.em") or tag.endswith(".em"):
            try:
                from server.market.quote_fields import backfill_quote_from_tencent

                tx = ss.fetch_quote_tencent(code)
                data, field_sources, field_asof = backfill_quote_from_tencent(
                    data, tencent=tx, asof=asof_s
                )
            except Exception:  # noqa: BLE001
                pass

        # Fill 52w from local daily kline (~250 bars) when source omitted.
        # Overview passes skip_week52=True to avoid a second full kline HTTP chain.
        if (
            not skip_week52
            and (data.get("high_52w") is None or data.get("low_52w") is None)
        ):
            try:
                from server.market.kline_periods import week52_from_daily

                h52, l52 = week52_from_daily(code)
                if data.get("high_52w") is None and h52 is not None:
                    data["high_52w"] = h52
                    field_sources["high_52w"] = "kline.local.52w"
                    field_asof["high_52w"] = asof_s
                if data.get("low_52w") is None and l52 is not None:
                    data["low_52w"] = l52
                    field_sources["low_52w"] = "kline.local.52w"
                    field_asof["low_52w"] = asof_s
                if data.get("high_52w") is None:
                    missing["high_52w"] = "本地日K不足或拉取失败，无法计算52周最高"
                if data.get("low_52w") is None:
                    missing["low_52w"] = "本地日K不足或拉取失败，无法计算52周最低"
            except Exception:  # noqa: BLE001
                missing["high_52w"] = "本地日K不足或拉取失败，无法计算52周最高"
                missing["low_52w"] = "本地日K不足或拉取失败，无法计算52周最低"
        elif skip_week52:
            if data.get("high_52w") is None:
                missing["high_52w"] = "由概览K线补齐52周最高"
            if data.get("low_52w") is None:
                missing["low_52w"] = "由概览K线补齐52周最低"
        if data.get("ps_ttm") is None:
            missing["ps_ttm"] = "市销率需营收TTM，当前未接入业绩口径"
        if tag.startswith("sina"):
            for k in (
                "turnover_rate",
                "volume_ratio",
                "pe_ttm",
                "pe_static",
                "pb",
                "total_market_cap",
                "circ_market_cap",
                "inner_vol",
                "outer_vol",
            ):
                if data.get(k) is None:
                    missing.setdefault(k, "新浪单票接口未提供该字段")
        data = annotate_quote_fields(
            data,
            source=tag,
            data_asof=asof_s,
            missing_map=missing,
            field_sources=field_sources,
            field_asof=field_asof,
        )
        name = data.get("name") or code
        ba = data.get("bid_ask") or {}
        depth_n = len(ba.get("bids") or [])
        summary = (
            f"{name}({code}) 最新价 {data.get('last')}，涨跌幅 {data.get('change_pct')}%；"
            f"今开 {data.get('open')} 最高 {data.get('high')} 最低 {data.get('low')} "
            f"换手 {data.get('turnover_rate')}% 量比 {data.get('volume_ratio')} "
            f"五档{depth_n}档 [{tag} {asof.astimezone(CN_TZ).strftime('%Y-%m-%d %H:%M')}]"
        )
        return ToolResult(data=data, summary=summary, source=tag, data_asof=asof, granularity="realtime")
    except Exception as exc:  # noqa: BLE001
        return _err_result("quote", f"akshare.quote.{code}", exc, symbol=code)


def query_kline(
    symbol: str | None = None,
    start: str | None = None,
    end: str | None = None,
    adjust: str = "qfq",
    period: str = "day",
    **_extra: Any,
) -> ToolResult:
    """OHLCV: day (EM→TX→Sina); week/month/quarter/year resample; minute/minute5d."""
    from server.market.failover import SourceSpec, run_chain
    from server.market import instrument_registry as ireg
    from server.market import symbol_sources as ss

    code_in, err = require_symbol(symbol, source="akshare.kline")
    if err is not None:
        return err
    try:
        resolved = ireg.resolve_stock(code_in)
        code = resolved["code"]
    except ValueError as exc:
        return ToolResult(
            data={"ok": False, "error": str(exc), "symbol": code_in},
            summary=str(exc),
            source="akshare.kline.resolve",
            data_asof=_now(),
            granularity="daily",
        )
    period = (period or "day").lower().strip()
    if period in {"1d", "daily", "d"}:
        period = "day"
    if period in {"1w", "weekly", "w"}:
        period = "week"
    if period in {"1m", "monthly", "mon"}:
        period = "month"
    if period in {"1q", "quarterly", "q"}:
        period = "quarter"
    if period in {"1y", "yearly", "y"}:
        period = "year"
    if period in {"min", "1min", "intraday"}:
        period = "minute"
    if period in {"5d", "5day", "five"}:
        period = "minute5d"

    if period in {"week", "month", "quarter", "year", "minute", "minute5d"}:
        try:
            from server.market.kline_periods import bars_for_period

            raw, tag = bars_for_period(code, period)  # type: ignore[arg-type]
            minute_meta: dict[str, Any] = {}
            if period in {"minute", "minute5d"} and isinstance(raw, dict):
                bars = list(raw.get("bars") or [])
                minute_meta = {
                    "prev_close": raw.get("prev_close"),
                    "session_slots": raw.get("session_slots"),
                    "trends_total": raw.get("trends_total"),
                }
            else:
                bars = list(raw or [])  # type: ignore[arg-type]
            if not bars:
                raise RuntimeError(f"empty {period} bars for {code}")
            first, last = bars[0], bars[-1]
            if period in {"minute", "minute5d"}:
                asof = _to_dt(last.get("date")) or _now()
            else:
                asof = ss.asof_from_bar_date(str(last.get("date") or "")[:10])
            _touch("kline", asof)
            data: dict[str, Any] = {
                "symbol": code,
                "prefixed": to_prefixed(code),
                "period": period,
                "start": first.get("date"),
                "end": last.get("date"),
                "adjust": adjust if period not in {"minute", "minute5d"} else "",
                "bars": bars,
                "bar_count": len(bars),
                "last_close": last.get("close"),
                **minute_meta,
            }
            return ToolResult(
                data=data,
                summary=f"{code} {period} K线 {len(bars)} 根 [{tag}]",
                source=tag,
                data_asof=asof,
                granularity="realtime" if period in {"minute", "minute5d"} else "daily",
            )
        except Exception as exc:  # noqa: BLE001
            return _err_result("kline", f"akshare.kline.{period}.{code}", exc, symbol=code)

    adjust = adjust or "qfq"
    if start and end:
        start_s = start.replace("-", "")[:8]
        end_s = end.replace("-", "")[:8]
    else:
        start_s, end_s = ss.default_kline_range()
        if start:
            start_s = start.replace("-", "")[:8]
        if end:
            end_s = end.replace("-", "")[:8]
    try:
        start_iso = f"{start_s[:4]}-{start_s[4:6]}-{start_s[6:8]}" if len(start_s) == 8 else start_s
        end_iso = f"{end_s[:4]}-{end_s[4:6]}-{end_s[6:8]}" if len(end_s) == 8 else end_s
        bars, tag = run_chain(
            f"kline:{code}",
            [
                SourceSpec(
                    "em",
                    "akshare.kline.em",
                    12.0,
                    lambda: ss.fetch_kline_em(code, start_s, end_s, adjust),
                ),
                SourceSpec(
                    "tencent",
                    "akshare.kline.tx",
                    12.0,
                    lambda: ss.fetch_kline_tx(code, start_s, end_s, adjust),
                ),
                SourceSpec(
                    "sina",
                    "akshare.kline.sina",
                    15.0,
                    lambda: ss.fetch_kline_sina(code, start_s, end_s, adjust),
                ),
            ],
            symbol=code,
            window=f"{start_iso}:{end_iso}",
        )
        first, last = bars[0], bars[-1]
        ret = (last["close"] / first["close"] - 1.0) * 100 if first["close"] else 0.0
        last5 = bars[-5:]
        trend = "、".join(f"{b['date'][5:]}:{b['close']:.2f}" for b in last5)
        asof = ss.asof_from_bar_date(last["date"])
        _touch("kline", asof)
        summary = (
            f"{code} 日线 {first['date']}→{last['date']} 最新收盘 {last['close']}，"
            f"区间涨跌 {ret:.2f}%；近5日 {trend} [{tag}]"
        )
        return ToolResult(
            data={
                "symbol": code,
                "prefixed": to_prefixed(code),
                "period": "day",
                "start": first["date"],
                "end": last["date"],
                "adjust": adjust,
                "bars": bars,
                "bar_count": len(bars),
                "interval_return_pct": round(ret, 4),
                "last_close": last["close"],
            },
            summary=summary,
            source=tag,
            data_asof=asof,
            granularity="daily",
        )
    except Exception as exc:  # noqa: BLE001
        return _err_result("kline", f"akshare.kline.{code}", exc, symbol=code)


def query_news(symbol: str | None = None, limit: int = 20, **_extra: Any) -> ToolResult:
    """Per-symbol news: EM → Sina → CNINFO announcements-as-news; mark degraded source."""
    import akshare as ak

    from server.market import instrument_registry as ireg

    global _EM_NEWS_DEAD, _EM_NEWS_FAIL_COUNT

    code_in, err = require_symbol(symbol, source="akshare.news")
    if err is not None:
        return err
    try:
        resolved = ireg.resolve_stock(code_in)
        code = resolved["code"]
        expect_name = resolved.get("name")
        idx_name = resolved.get("index_name")
    except ValueError as exc:
        return ToolResult(
            data={"ok": False, "error": str(exc), "symbol": code_in},
            summary=str(exc),
            source="akshare.news.resolve",
            data_asof=_now(),
            granularity="daily",
        )
    limit = max(1, min(int(limit or 20), 50))
    errors: list[str] = []
    items: list[dict[str, Any]] = []
    source = "akshare.news.em"
    degraded = False

    # --- EM ---
    if _EM_NEWS_DEAD:
        errors.append("em:skipped_dead")
    else:
        try:
            df = _ak_call(ak.stock_news_em, symbol=code)
            if df is None or df.empty:
                raise RuntimeError("empty news")
            for _, r in df.head(limit).iterrows():
                title = str(r.get("新闻标题") or r.get("标题") or "")
                pub = r.get("发布时间") or r.get("时间")
                content = str(r.get("新闻内容") or r.get("内容") or title)
                link = str(r.get("新闻链接") or r.get("链接") or "")
                asof_i = _to_dt(pub) or _now()
                items.append(
                    {
                        "title": title,
                        "published_at": asof_i.isoformat(),
                        "content": content[:2000],
                        "url": link,
                    }
                )
            source = "akshare.news.em"
            _EM_NEWS_FAIL_COUNT = 0
        except Exception as exc:  # noqa: BLE001
            errors.append(f"em:{exc}")
            items = []
            _EM_NEWS_FAIL_COUNT += 1
            if _EM_NEWS_FAIL_COUNT >= _EM_NEWS_FAIL_THRESHOLD:
                _EM_NEWS_DEAD = True

    # --- Sina bulletins fallback ---
    if not items:
        try:
            from server.market import cninfo as cninfo_svc

            anns = cninfo_svc.fetch_sina_bulletins(code, limit=limit)
            for it in anns[:limit]:
                title = str(it.get("title") or "")
                if expect_name and idx_name and idx_name in title and expect_name not in title:
                    continue
                pub = it.get("published_at")
                asof_i = _to_dt(pub) or _now()
                items.append(
                    {
                        "title": title,
                        "published_at": asof_i.isoformat() if hasattr(asof_i, "isoformat") else str(asof_i),
                        "content": title[:2000],
                        "url": str(it.get("url") or ""),
                    }
                )
            if items:
                source = "sina.bulletin.degraded"
                degraded = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"sina:{exc}")

    # --- CNINFO announcements as news proxy ---
    if not items:
        try:
            from server.market import cninfo as cninfo_svc
            from server.market.org_map import get_org_map_sync

            org = get_org_map_sync(code)
            org_id = str(org.get("org_id") or "")
            if not org_id:
                raise RuntimeError("no cninfo org_id")
            payload = cninfo_svc.query_announcements_cninfo(code, org_id=org_id, days=60, page_size=limit)
            for it in payload.get("items") or []:
                title = str(it.get("title") or "")
                if expect_name and idx_name and idx_name in title and expect_name not in title:
                    continue
                pub = it.get("published_at")
                asof_i = _to_dt(pub) or _now()
                items.append(
                    {
                        "title": title,
                        "published_at": asof_i.isoformat() if hasattr(asof_i, "isoformat") else str(asof_i),
                        "content": title[:2000],
                        "url": str(it.get("pdf_url") or ""),
                    }
                )
            if items:
                source = "cninfo.announcement.degraded"
                degraded = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"cninfo:{exc}")

    # --- Local knowledge base merge (RSS 管道/公告入库的新闻) ---
    kb_latest = None
    try:
        from sqlalchemy import select

        from server.core.loopref import run_coro_on_main
        from server.storage.db import get_session_factory
        from server.storage.models import KnowledgeItem

        async def _kb_news():
            factory = get_session_factory()
            async with factory() as db:
                cutoff = _now() - timedelta(days=7)
                rows = (
                    await db.execute(
                        select(KnowledgeItem)
                        .where(KnowledgeItem.symbols.any(code))
                        .where(KnowledgeItem.data_asof >= cutoff)
                        .where(~KnowledgeItem.source.like("rss:demo:%"))
                        .order_by(KnowledgeItem.data_asof.desc())
                        .limit(limit)
                    )
                ).scalars().all()
                return [
                    {
                        "title": r.title,
                        "published_at": r.data_asof.isoformat(),
                        "content": (r.body or r.title)[:2000],
                        "url": (r.meta or {}).get("url") or "",
                        "_kb": True,
                    }
                    for r in rows
                ]

        kb_items = run_coro_on_main(_kb_news, timeout=30, label="kb_news")
        for it in kb_items:
            dt = _to_dt(it["published_at"])
            if dt and (kb_latest is None or dt > kb_latest):
                kb_latest = dt
        seen = {(it.get("title") or "").strip()[:64] for it in items}
        seen |= {it.get("url") for it in items if it.get("url")}
        for it in kb_items:
            key = (it.get("title") or "").strip()[:64]
            if key in seen or (it.get("url") and it["url"] in seen):
                continue
            items.append(it)
            seen.add(key)
        items.sort(key=lambda x: x.get("published_at") or "", reverse=True)
        items = items[:limit]
        if kb_items:
            has_live = any(not i.get("_kb") for i in items)
            source = f"{source}+kb" if has_live else "kb.local"
    except Exception as exc:  # noqa: BLE001
        errors.append(f"kb:{exc}")

    if not items:
        _fail("news", "; ".join(errors) or "empty")
        return ToolResult(
            data={
                "symbol": code,
                "name": expect_name,
                "items": [],
                "ingested": 0,
                "degraded": True,
                "error": "; ".join(errors) or "news unavailable",
            },
            summary=f"新闻源暂不可用（已尝试东财/新浪/巨潮）[{'; '.join(errors)[:120]}]",
            source="akshare.news.degraded",
            data_asof=_now(),
            persist=False,
            granularity="daily",
        )

    # Name consistency: reject batch if titles clearly about index twin
    if expect_name and idx_name and idx_name != expect_name:
        cleaned = [
            it
            for it in items
            if not (
                idx_name in (it.get("title") or "")
                and expect_name not in (it.get("title") or "")
            )
        ]
        if cleaned:
            items = cleaned

    content_asof = _to_dt(items[0]["published_at"]) if items else None
    fetched_at = _now()
    _touch("news", content_asof or fetched_at)
    ingested = 0
    skip_ingest = bool(_extra.get("skip_ingest"))
    if not skip_ingest:
        try:
            # ingest_document uses shared asyncpg — bridge to main loop (never nested asyncio.run).
            from server.core.loopref import run_coro_on_main
            from server.knowledge.ingest import ingest_document

            async def _ingest_all() -> int:
                n = 0
                for it in items[:5]:
                    await ingest_document(
                        title=it["title"] or f"{code} 新闻",
                        body=it.get("content") or it["title"],
                        source=source,
                        source_type="tool",
                        data_asof=_to_dt(it["published_at"]),
                        symbols=[code],
                        meta={"url": it.get("url"), "plugin": "akshare_bridge", "degraded": degraded},
                    )
                    n += 1
                return n

            ingested = run_coro_on_main(lambda: _ingest_all(), timeout=45, label="news_ingest")
        except Exception as ing_exc:  # noqa: BLE001
            logger.warning("news ingest skipped: %s", ing_exc)

    titles = "；".join(it["title"][:40] for it in items[:5])
    deg_note = "（降级）" if degraded else ""
    summary = (
        f"{expect_name or code}({code}) 最新新闻 {len(items)} 条{deg_note}"
        + (f"（已入库 {ingested}）" if ingested else "")
        + f"：{titles} [{source}]"
    )
    if content_asof is not None:
        try:
            from server.core.freshness_policy import last_trading_close, weekday_trading_days_behind

            close = last_trading_close(fetched_at)
            behind = weekday_trading_days_behind(content_asof, close)
            if behind > 1:
                summary += (
                    f"（注：该股最新相关新闻为 {_to_cn_date(content_asof)}，近期可能无重大消息）"
                )
        except Exception:  # noqa: BLE001
            pass
    return ToolResult(
        data={
            "symbol": code,
            "name": expect_name,
            "items": items,
            "ingested": ingested,
            "degraded": degraded,
            "latest_item_at": content_asof.isoformat() if content_asof else None,
            "source_ok": True,
            "fetched_at": fetched_at.isoformat(),
        },
        summary=summary,
        source=source,
        data_asof=fetched_at,
        persist=False,
        granularity="daily",
    )


def _to_cn_date(dt: datetime) -> str:
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return aware.astimezone(CN_TZ).strftime("%Y-%m-%d")


def query_financials(symbol: str | None = None, **_extra: Any) -> ToolResult:
    """Fundamentals: EM abstract → THS abstract → Sina (stale-sina last).

    Rejects sources whose report_date is older than the A-share disclosure calendar
    expectation; if all sources are stale, still returns the newest available row
    with report_stale=true.

    Indices (e.g. 399001 深证成指) have no corporate financials — soft-fail early
    instead of cascading EM/THS/Sina NoneType crashes.
    """
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout

    from server.market import instrument_registry as ir
    from server.market import symbol_sources as ss
    from server.market.report_calendar import (
        expected_latest_report_period,
        is_report_period_fresh,
        period_label,
        report_staleness,
    )

    code_in, err = require_symbol(symbol, source="akshare.financials")
    if err is not None:
        return err

    reject = ir.financials_reject_reason(code_in)
    if reject:
        code = normalize_symbol(code_in) or str(code_in).strip()
        logger.info("financials reject index/non-stock %s: %s", code, reject)
        return ToolResult(
            data={
                "ok": False,
                "error": reject,
                "symbol": code,
                "reason": "index_no_financials",
            },
            summary=reject,
            source="akshare.financials.n/a",
            data_asof=_now(),
            granularity="report",
        )

    code = normalize_symbol(code_in)

    def _timed(fn: Callable[[], dict[str, Any]], timeout_s: float, label: str) -> dict[str, Any]:
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(fn)
            try:
                return fut.result(timeout=timeout_s)
            except FuturesTimeout as exc:
                raise TimeoutError(f"{label} timed out after {timeout_s:.0f}s") from exc

    def _clean_num(v: Any) -> float | None:
        if v is None:
            return None
        try:
            x = float(v)
        except (TypeError, ValueError):
            return None
        if x != x:  # NaN
            return None
        return x

    def _fmt(v: Any, *, pct: bool = False, digits: int = 2) -> str | None:
        x = _clean_num(v)
        if x is None:
            return None
        body = f"{x:.{digits}f}".rstrip("0").rstrip(".")
        return f"{body}%" if pct else body

    def _enrich_pe_pb(payload: dict[str, Any]) -> dict[str, Any]:
        """PE/PB are market multiples — compute last / EPS(TTM) / BPS; omit if missing."""
        out = dict(payload)
        last = None
        for fetch_q in (ss.fetch_quote_em, ss.fetch_quote_sina, ss.fetch_quote_tencent):
            try:
                q = fetch_q(code)
                last = _clean_num(q.get("last"))
                if last is not None and last > 0:
                    break
            except Exception:  # noqa: BLE001
                continue
        eps = _clean_num(out.get("eps_ttm")) or _clean_num(out.get("eps"))
        bps = _clean_num(out.get("bps"))
        pe = pb = None
        mapping = dict(out.get("field_mapping") or {})
        if last is not None and eps is not None and abs(eps) > 1e-9:
            pe = round(last / eps, 2)
            mapping["pe"] = "最新价÷EPS(TTM近似)"
        if last is not None and bps is not None and abs(bps) > 1e-9:
            pb = round(last / bps, 2)
            mapping["pb"] = "最新价÷每股净资产"
        # Drop None/nan market multiples — never emit "PE None"
        if pe is not None:
            out["pe"] = pe
        else:
            out.pop("pe", None)
        if pb is not None:
            out["pb"] = pb
        else:
            out.pop("pb", None)
        out["last_for_multiples"] = last
        out["field_mapping"] = mapping
        # Sanitize other numeric fields
        for k in ("eps", "eps_ttm", "bps", "roe", "revenue_yoy", "net_profit_yoy"):
            cleaned = _clean_num(out.get(k))
            if cleaned is None:
                out.pop(k, None)
            else:
                out[k] = cleaned
        return out

    def _build_summary(payload: dict[str, Any], tag: str, *, stale_meta: dict[str, Any]) -> str:
        parts: list[str] = [f"{code} 财务"]
        pe_s = _fmt(payload.get("pe"))
        pb_s = _fmt(payload.get("pb"))
        roe_s = _fmt(payload.get("roe"), pct=True)
        rev_s = _fmt(payload.get("revenue_yoy"), pct=True)
        np_s = _fmt(payload.get("net_profit_yoy"), pct=True)
        metrics: list[str] = []
        if pe_s is not None:
            metrics.append(f"PE {pe_s}")
        if pb_s is not None:
            metrics.append(f"PB {pb_s}")
        if roe_s is not None:
            metrics.append(f"ROE {roe_s}")
        if rev_s is not None:
            metrics.append(f"营收同比 {rev_s}")
        if np_s is not None:
            metrics.append(f"净利同比 {np_s}")
        if metrics:
            parts.append("：" + "，".join(metrics))
        rd = payload.get("report_date")
        if rd:
            parts.append(f"（报告期 {rd}）")
        parts.append(f"[{tag}]")
        summary = "".join(parts)
        if stale_meta.get("report_stale"):
            got_l = stale_meta.get("report_period_label") or period_label(rd)
            exp_l = stale_meta.get("expected_period_label") or period_label(
                expected_latest_report_period()
            )
            summary += f"；最新可得财报为 {got_l}（应披露 {exp_l}），数据滞后"
        # Hard scrub residual None/nan tokens
        for bad in (" None", " none", " nan", " NaN", "nan%", "None%"):
            summary = summary.replace(bad, "")
        return summary

    chain: list[tuple[str, str, float, Callable[[], dict[str, Any]]]] = [
        ("em", "akshare.financials.em", 12.0, lambda: ss.fetch_financials_em(code)),
        ("ths", "akshare.financials.ths", 12.0, lambda: ss.fetch_financials_ths(code)),
        ("sina", "akshare.financials.stale-sina", 15.0, lambda: ss.fetch_financials_sina(code)),
    ]

    errors: dict[str, str] = {}
    best_stale: tuple[dict[str, Any], str] | None = None
    best_period: date | None = None

    try:
        for _sid, tag, timeout_s, fn in chain:
            try:
                raw = _timed(fn, timeout_s, tag)
            except Exception as exc:  # noqa: BLE001
                errors[tag] = str(exc)[:200]
                logger.info("financials %s fail: %s", tag, exc)
                continue
            data = _enrich_pe_pb(raw)
            rd = data.get("report_date")
            if is_report_period_fresh(rd):
                stale_meta = report_staleness(rd)
                data.update(
                    {
                        "report_stale": False,
                        "expected_period": stale_meta["expected_period"],
                    }
                )
                asof = _to_dt(rd) or (
                    _now() if is_cn_a_session() else last_session_close_asof()
                )
                _touch("financials", asof)
                return ToolResult(
                    data=data,
                    summary=_build_summary(data, tag, stale_meta=stale_meta),
                    source=tag,
                    data_asof=asof,
                    granularity="report",
                )
            # Stale vs calendar — keep newest among stale candidates, try next source
            try:
                got = date.fromisoformat(str(rd)[:10]) if rd else None
            except ValueError:
                got = None
            if best_stale is None or (got is not None and (best_period is None or got > best_period)):
                best_stale = (data, tag)
                best_period = got

        if best_stale is not None:
            data, tag = best_stale
            stale_meta = report_staleness(data.get("report_date"))
            data.update(
                {
                    "report_stale": True,
                    "expected_period": stale_meta["expected_period"],
                    "expected_period_label": stale_meta["expected_period_label"],
                    "report_period_label": stale_meta["report_period_label"],
                }
            )
            asof = _to_dt(data.get("report_date")) or (
                _now() if is_cn_a_session() else last_session_close_asof()
            )
            _touch("financials", asof)
            return ToolResult(
                data=data,
                summary=_build_summary(data, tag, stale_meta=stale_meta),
                source=tag,
                data_asof=asof,
                granularity="report",
            )

        detail = "; ".join(f"{k}: {v}" for k, v in errors.items()) or "no source"
        raise RuntimeError(
            f"{code} 财报三源均失败（{detail}）。"
            "若目标是指数请改用 query_index；个股可稍后重试。"
        )
    except Exception as exc:  # noqa: BLE001
        return _err_result("financials", f"akshare.financials.{code}", exc, symbol=code)


# ========== Macro (retained) ==========


def _series_points(
    dates: list[Any],
    values: list[Any],
    *,
    limit: int = MONTHS,
) -> list[dict[str, Any]]:
    rows: list[tuple[datetime, float]] = []
    for d, v in zip(dates, values, strict=False):
        dt = _to_dt(d)
        if dt is None:
            continue
        try:
            if v is None or (isinstance(v, float) and pd.isna(v)):
                continue
            fv = float(v)
        except (TypeError, ValueError):
            continue
        rows.append((dt, fv))
    rows.sort(key=lambda x: x[0])
    if len(rows) > limit:
        rows = rows[-limit:]
    return [{"date": dt.date().isoformat(), "value": round(val, 4)} for dt, val in rows]


def _direction(points: list[dict[str, Any]], window: int = 6) -> str:
    if len(points) < 2:
        return "持平"
    tail = points[-window:] if len(points) >= window else points
    first = float(tail[0]["value"])
    last = float(tail[-1]["value"])
    delta = last - first
    thr = max(0.05, abs(first) * 0.01) if first else 0.05
    if delta > thr:
        return "上行"
    if delta < -thr:
        return "下行"
    return "持平"


def _jin10_yearly(fn: Any, indicator: str) -> list[dict[str, Any]]:
    df = _ak_call(fn)
    if df is None or df.empty:
        raise RuntimeError("empty dataframe")
    date_col = "日期" if "日期" in df.columns else df.columns[1]
    val_col = "今值" if "今值" in df.columns else df.columns[2]
    pts = _series_points(list(df[date_col]), list(df[val_col]))
    if not pts:
        raise RuntimeError("no parseable points")
    asof = _to_dt(pts[-1]["date"])
    _touch(indicator, asof)
    return pts


def _fetch_pmi() -> dict[str, list[dict[str, Any]]]:
    import akshare as ak

    df = _ak_call(ak.macro_china_pmi)
    if df is None or df.empty:
        raise RuntimeError("empty PMI dataframe")
    months = list(df["月份"])
    man = _series_points(months, list(df["制造业-指数"]))
    non = _series_points(months, list(df["非制造业-指数"]))
    if man:
        _touch("pmi_manufacturing", _to_dt(man[-1]["date"]))
    if non:
        _touch("pmi_non_manufacturing", _to_dt(non[-1]["date"]))
    return {"pmi_manufacturing": man, "pmi_non_manufacturing": non}


def _fetch_social_financing_yoy() -> list[dict[str, Any]]:
    import akshare as ak

    df = _ak_call(ak.macro_china_shrzgm)
    if df is None or df.empty:
        raise RuntimeError("empty social financing dataframe")
    rows: list[tuple[str, float]] = []
    for _, r in df.iterrows():
        month = str(r["月份"])
        try:
            val = float(r["社会融资规模增量"])
        except (TypeError, ValueError):
            continue
        rows.append((month, val))
    rows.sort(key=lambda x: x[0])
    by_month = {m: v for m, v in rows}
    yoy_pts: list[dict[str, Any]] = []
    for month, val in rows:
        if len(month) != 6:
            continue
        y, m = int(month[:4]), int(month[4:6])
        prev = f"{y - 1}{m:02d}"
        if prev not in by_month or by_month[prev] == 0:
            continue
        yoy = (val / by_month[prev] - 1.0) * 100.0
        dt = _to_dt(month)
        if dt is None:
            continue
        yoy_pts.append({"date": dt.date().isoformat(), "value": round(yoy, 4)})
    if len(yoy_pts) > MONTHS:
        yoy_pts = yoy_pts[-MONTHS:]
    if not yoy_pts:
        raise RuntimeError("cannot compute social financing YoY")
    _touch("social_financing_yoy", _to_dt(yoy_pts[-1]["date"]))
    return yoy_pts


def _fetch_unemployment() -> list[dict[str, Any]]:
    import akshare as ak

    df = _ak_call(ak.macro_china_urban_unemployment)
    if df is None or df.empty:
        raise RuntimeError("empty unemployment dataframe")
    if "指标" in df.columns:
        exact = df["指标"].astype(str).str.contains("全国城镇调查失业率", na=False)
        sub = df[exact] if exact.any() else df
    else:
        sub = df
    date_col = "日期" if "日期" in sub.columns else ("月份" if "月份" in sub.columns else sub.columns[0])
    val_col = "值" if "值" in sub.columns else sub.columns[-1]
    pts = _series_points(list(sub[date_col]), list(sub[val_col]))
    if not pts:
        raise RuntimeError("no unemployment points")
    _touch("urban_unemployment", _to_dt(pts[-1]["date"]))
    return pts


FETCHERS: dict[str, Any] = {}
LABELS: dict[str, str] = {
    "pmi_manufacturing": "制造业PMI",
    "pmi_non_manufacturing": "非制造业PMI",
    "cpi_yoy": "CPI同比",
    "ppi_yoy": "PPI同比",
    "social_financing_yoy": "社融增量同比",
    "m2_yoy": "M2同比",
    "urban_unemployment": "城镇调查失业率",
    "exports_yoy": "出口同比",
    "imports_yoy": "进口同比",
}
ALIASES: dict[str, list[str]] = {
    "pmi_manufacturing": ["pmi", "制造业pmi", "制造业", "官方pmi"],
    "pmi_non_manufacturing": ["非制造业pmi", "非制造业", "服务业pmi"],
    "cpi_yoy": ["cpi", "cpi同比", "通胀"],
    "ppi_yoy": ["ppi", "ppi同比"],
    "social_financing_yoy": ["社融", "社融存量同比", "社融同比", "社会融资"],
    "m2_yoy": ["m2", "m2同比", "货币供应"],
    "urban_unemployment": ["失业率", "城镇调查失业率", "失业"],
    "exports_yoy": ["出口", "出口同比", "exports"],
    "imports_yoy": ["进口", "进口同比", "imports"],
}


def _bind_fetchers() -> None:
    import akshare as ak

    FETCHERS.clear()
    FETCHERS.update(
        {
            "pmi_manufacturing": lambda: _fetch_pmi()["pmi_manufacturing"],
            "pmi_non_manufacturing": lambda: _fetch_pmi()["pmi_non_manufacturing"],
            "cpi_yoy": lambda: _jin10_yearly(ak.macro_china_cpi_yearly, "cpi_yoy"),
            "ppi_yoy": lambda: _jin10_yearly(ak.macro_china_ppi_yearly, "ppi_yoy"),
            "social_financing_yoy": _fetch_social_financing_yoy,
            "m2_yoy": lambda: _jin10_yearly(ak.macro_china_m2_yearly, "m2_yoy"),
            "urban_unemployment": _fetch_unemployment,
            "exports_yoy": lambda: _jin10_yearly(ak.macro_china_exports_yoy, "exports_yoy"),
            "imports_yoy": lambda: _jin10_yearly(ak.macro_china_imports_yoy, "imports_yoy"),
        }
    )


_bind_fetchers()

_pmi_cache: dict[str, list[dict[str, Any]]] | None = None


def resolve_indicators(name: str | None) -> list[str]:
    raw = (name or "all").strip().lower()
    if raw in ("", "all", "*", "宏观", "macro"):
        return list(FETCHERS.keys())
    parts = [p.strip() for p in re.split(r"[,，、\s]+", raw) if p.strip()]
    found: list[str] = []
    for part in parts:
        key = part.lower().replace(" ", "")
        if key in FETCHERS:
            if key not in found:
                found.append(key)
            continue
        for ind, aliases in ALIASES.items():
            if key in aliases or any(a in key for a in aliases):
                if ind not in found:
                    found.append(ind)
    return found or list(FETCHERS.keys())


def fetch_all(indicators: list[str]) -> dict[str, Any]:
    global _pmi_cache
    _pmi_cache = None
    out: dict[str, Any] = {}
    errors: dict[str, str] = {}
    need_pmi = [i for i in indicators if i.startswith("pmi_")]
    if need_pmi:
        try:
            _pmi_cache = _fetch_pmi()
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
            for i in need_pmi:
                _fail(i, err)
                errors[i] = err
    for ind in indicators:
        if ind.startswith("pmi_"):
            if _pmi_cache and ind in _pmi_cache and _pmi_cache[ind]:
                out[ind] = {
                    "label": LABELS[ind],
                    "source": f"akshare.{ind}",
                    "series": _pmi_cache[ind],
                    "unit": "index",
                }
            continue
        try:
            pts = FETCHERS[ind]()
            out[ind] = {
                "label": LABELS.get(ind, ind),
                "source": f"akshare.{ind}",
                "series": pts,
                "unit": "%",
            }
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
            _fail(ind, err)
            errors[ind] = err
    if errors:
        out["_errors"] = errors
    return out


MACRO_STALE_DAYS = 45  # monthly/quarterly series older than this → lag warning


def _series_latest_date(point: dict[str, Any]) -> date | None:
    raw = point.get("date")
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    s = str(raw).strip()[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def collect_stale_indicators(
    data: dict[str, Any],
    *,
    today: date | None = None,
    stale_days: int = MACRO_STALE_DAYS,
) -> list[dict[str, Any]]:
    """Flag monthly/quarterly macro series whose latest point is older than stale_days."""
    ref = today or date.today()
    stale: list[dict[str, Any]] = []
    for ind, payload in data.items():
        if ind.startswith("_") or not isinstance(payload, dict):
            continue
        series = payload.get("series") or []
        if not series:
            continue
        latest_d = _series_latest_date(series[-1])
        if latest_d is None:
            continue
        age = (ref - latest_d).days
        if age <= stale_days:
            continue
        lag_months = max(1, round(age / 30))
        ym = latest_d.strftime("%Y-%m")
        stale.append(
            {
                "indicator": ind,
                "label": payload.get("label") or LABELS.get(ind, ind),
                "latest_date": ym,
                "age_days": age,
                "lag_months": lag_months,
            }
        )
    return stale


def build_summary(
    data: dict[str, Any],
    *,
    stale_indicators: list[dict[str, Any]] | None = None,
) -> str:
    lines: list[str] = []
    for ind, payload in data.items():
        if ind.startswith("_") or not isinstance(payload, dict):
            continue
        series = payload.get("series") or []
        if not series:
            continue
        latest = series[-1]
        label = payload.get("label") or LABELS.get(ind, ind)
        lines.append(
            f"{label} 最新 {latest['value']}（{latest['date']}），近6个月{_direction(series, 6)}"
        )
    for ind, err in (data.get("_errors") or {}).items():
        lines.append(f"{LABELS.get(ind, ind)} 暂不可用：{err[:80]}")
    body = "；".join(lines) if lines else "宏观指标抓取失败，无可用数据"
    stale = stale_indicators or []
    if not stale:
        return body
    worst = max(stale, key=lambda x: int(x.get("age_days") or 0))
    lag = int(worst.get("lag_months") or 1)
    ym = str(worst.get("latest_date") or "")
    warn = f"⚠️ 宏观数据滞后 {lag} 个月（最新 {ym}），请谨慎用于当前周期判断"
    return f"{warn}；{body}"


def query_macro(name: str = "all", **_extra: Any) -> ToolResult:
    indicators = resolve_indicators(str(name) if name is not None else "all")
    try:
        data = fetch_all(indicators)
    except Exception as exc:  # noqa: BLE001
        return _err_result("macro", "akshare.macro", exc)
    stale_indicators = collect_stale_indicators(data)
    summary = build_summary(data, stale_indicators=stale_indicators)
    asofs: list[datetime] = []
    sources: list[str] = []
    for ind, payload in data.items():
        if ind.startswith("_") or not isinstance(payload, dict):
            continue
        series = payload.get("series") or []
        if series:
            dt = _to_dt(series[-1]["date"])
            if dt:
                asofs.append(dt)
            sources.append(str(payload.get("source") or f"akshare.{ind}"))
    source = sources[0] if len(indicators) == 1 and sources else "akshare.macro"
    return ToolResult(
        data={
            "indicators": {k: v for k, v in data.items() if not k.startswith("_")},
            "requested": indicators,
            "errors": data.get("_errors") or {},
            "window_months": MONTHS,
            "stale_indicators": stale_indicators,
        },
        summary=summary,
        source=source,
        data_asof=max(asofs) if asofs else _now(),
        persist=True,
        granularity="slow",
    )


def query_index(code: str = "000001", **_extra: Any) -> ToolResult:
    """Index quote/daily. Dual-use codes require index:XXXX or Chinese alias (科创50)."""
    import akshare as ak

    from server.market import instrument_registry as ireg

    try:
        resolved = ireg.resolve_index(code)
    except ValueError as exc:
        return ToolResult(
            data={"ok": False, "error": str(exc), "symbol": code},
            summary=str(exc),
            source="akshare.index.resolve",
            data_asof=_now(),
            granularity="realtime",
        )
    idx_code = resolved["code"]
    idx_symbol = resolved["prefixed"]
    try:
        df = _ak_call(ak.stock_zh_index_daily, symbol=idx_symbol)
        if df is None or df.empty:
            # try alternate prefix
            alt = f"sz{idx_code}" if idx_symbol.startswith("sh") else f"sh{idx_code}"
            df = _ak_call(ak.stock_zh_index_daily, symbol=alt)
        if df is None or df.empty:
            raise RuntimeError(f"empty index daily for {idx_symbol}")
        tail = df.tail(1).iloc[0]
        close = float(tail["close"])
        d = _to_dt(tail["date"] if "date" in df.columns else tail.name)
        asof = d or _now()
        name = resolved.get("name") or idx_code
        # Name consistency vs stock twin
        stock_n = ireg.stock_name(idx_code)
        if stock_n and name == stock_n:
            return ToolResult(
                data={"ok": False, "error": f"代码歧义：{idx_code} 命中股票而非指数", "symbol": idx_code},
                summary=f"代码歧义：{idx_code} 命中股票「{stock_n}」而非指数",
                source="akshare.index",
                data_asof=asof,
                granularity="realtime",
            )
        _touch("index", asof)
        return ToolResult(
            data={
                "code": idx_code,
                "name": name,
                "prefixed": idx_symbol,
                "close": close,
                "date": asof.date().isoformat() if hasattr(asof, "date") else str(asof)[:10],
            },
            summary=f"指数 {name}({idx_code}) 最新收盘 {close}（{asof.date().isoformat() if hasattr(asof, 'date') else asof}）",
            source="akshare.index",
            data_asof=asof,
            granularity="daily",
        )
    except Exception as exc:  # noqa: BLE001
        return _err_result("index", "akshare.index", exc, symbol=idx_code)


class AkshareBridgePlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="akshare_bridge",
        version="0.2.0",
        category="data",
        description="A 股实时行情/K线/新闻/财务 + 中国宏观（akshare）",
        env_keys=[],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_quote",
                description="查询 A 股实时行情快照（最新价/涨跌幅/开高低/成交量额/买卖盘）。",
                parameters={
                    "type": "object",
                    "properties": {"symbol": {"type": "string", "description": "如 600519"}},
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="query_kline",
                description="查询 A 股 K 线（日/周/月/季/年由日K重采样；分时/五日分钟线）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "start": {"type": "string", "description": "YYYY-MM-DD"},
                        "end": {"type": "string", "description": "YYYY-MM-DD"},
                        "adjust": {"type": "string", "default": "qfq", "description": "qfq/hfq/''"},
                        "period": {
                            "type": "string",
                            "default": "day",
                            "description": "day|week|month|quarter|year|minute|minute5d",
                        },
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="query_news",
                description="查询个股新闻（标题+时间），并自动入库知识库。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "limit": {"type": "integer", "default": 20},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="query_financials",
                description="查询主要财务/估值指标（PE/PB/ROE/营收净利同比）。",
                parameters={
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="query_macro",
                description="查询中国宏观指标最近24个月序列（PMI/CPI/PPI/社融/M2/失业率/进出口）。",
                parameters={
                    "type": "object",
                    "properties": {"name": {"type": "string", "default": "all"}},
                    "required": [],
                },
            ),
            Tool(
                name="query_index",
                description="查询指数最新收盘价。",
                parameters={
                    "type": "object",
                    "properties": {"code": {"type": "string"}},
                    "required": ["code"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "query_quote": query_quote,
            "query_kline": query_kline,
            "query_news": query_news,
            "query_financials": query_financials,
            "query_macro": query_macro,
            "query_index": query_index,
        }

    def healthcheck(self) -> bool:
        try:
            import akshare  # noqa: F401

            return True
        except Exception:  # noqa: BLE001
            return False

    def freshness(self) -> FreshnessReport:
        successes = list(_LAST_SUCCESS.values())
        asofs = list(_LAST_ASOF.values())
        last_success = max(successes) if successes else None
        last_asof = max(asofs) if asofs else None
        detail_parts = []
        for key in ("quote", "kline", "news", "financials", "macro"):
            ts = _LAST_SUCCESS.get(key)
            asof = _LAST_ASOF.get(key)
            err = _LAST_ERROR.get(key)
            if err:
                detail_parts.append(f"{key}=err")
            elif ts:
                detail_parts.append(
                    f"{key}=ok@{asof.astimezone(CN_TZ).strftime('%Y-%m-%d %H:%M') if asof else 'n/a'}"
                )
            else:
                detail_parts.append(f"{key}=idle")

        if not successes:
            status: str = "down"
        elif not is_cn_a_session():
            # After hours: frozen at last close is expected — not stale
            status = "fresh"
        else:
            age = None
            if last_asof:
                age = (_now() - last_asof).total_seconds() / 60.0
            # In session: stale if quote older than ~15 minutes
            status = "stale" if age is not None and age > 15 else "fresh"

        return FreshnessReport(
            source="plugin.akshare_bridge",
            category="quote",
            last_success_at=last_success,
            last_data_asof=last_asof,
            status=status,  # type: ignore[arg-type]
            detail="; ".join(detail_parts)[:500],
        )
