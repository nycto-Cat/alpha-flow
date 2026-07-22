"""Tencent qt.gtimg.cn full A-share board (batch quotes)."""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx
import pandas as pd

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

SOURCE_SPOT_TX = "akshare.spot_tx"
TX_BATCH = 800
TX_WORKERS = 8
TX_TIMEOUT_S = 45.0

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AlphaFlow/1.0)",
    "Referer": "https://gu.qq.com/",
}

# Cached universe after any successful board (any source)
_CODE_CACHE: list[str] = []


def remember_universe_codes(codes: list[str]) -> None:
    global _CODE_CACHE
    uniq = []
    seen: set[str] = set()
    for c in codes:
        m = re.search(r"(\d{6})", str(c))
        if not m:
            continue
        code = m.group(1)
        if code not in seen:
            seen.add(code)
            uniq.append(code)
    if len(uniq) >= 1000:
        _CODE_CACHE = uniq


def _to_pref(code: str) -> str:
    code = str(code).zfill(6)
    if code.startswith(("5", "6", "9")):
        return f"sh{code}"
    if code.startswith(("4", "8")):
        return f"bj{code}"
    return f"sz{code}"


def _f(v: Any) -> float | None:
    try:
        if v is None or v == "" or str(v) in ("-", "--", "None"):
            return None
        x = float(v)
        if x != x:
            return None
        return x
    except (TypeError, ValueError):
        return None


def _parse_line(line: str) -> dict[str, Any] | None:
    m = re.search(r'="([^"]*)"', line)
    if not m or not m.group(1):
        return None
    p = m.group(1).split("~")
    if len(p) < 40:
        return None
    code = str(p[2]).zfill(6)
    if not code.isdigit():
        return None
    name = str(p[1] or code).replace(" ", "")
    last = _f(p[3])
    change_pct = _f(p[32]) if len(p) > 32 else None
    vol_hand = _f(p[6])
    volume = vol_hand * 100 if vol_hand is not None else None  # 手 → 股
    amt_wan = _f(p[37]) if len(p) > 37 else None
    turnover = amt_wan * 10000 if amt_wan is not None else None  # 万元 → 元
    turnover_rate = _f(p[38]) if len(p) > 38 else None
    pe = _f(p[39]) if len(p) > 39 else None
    circ_yi = _f(p[44]) if len(p) > 44 else None
    tot_yi = _f(p[45]) if len(p) > 45 else None
    # Intentionally omit PB (index 46) — filled via BPS enrichment per product rule
    return {
        "代码": code,
        "名称": name[:64],
        "最新价": last,
        "涨跌幅": change_pct,
        "成交量": volume,
        "成交额": turnover,
        "换手率": turnover_rate,
        "市盈率-动态": pe,
        "总市值": tot_yi * 1e8 if tot_yi is not None else None,  # 亿 → 元
        "流通市值": circ_yi * 1e8 if circ_yi is not None else None,
        "市净率": None,
        "所属行业": "",
    }


def _fetch_batch(prefs: list[str]) -> list[dict[str, Any]]:
    if not prefs:
        return []
    url = "https://qt.gtimg.cn/q=" + ",".join(prefs)
    with httpx.Client(timeout=20.0, headers=_HTTP_HEADERS) as client:
        r = client.get(url)
        r.raise_for_status()
        text = r.text
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or '="' not in line:
            continue
        parsed = _parse_line(line)
        if parsed and parsed.get("最新价") is not None:
            rows.append(parsed)
    return rows


def _universe_from_db() -> list[str]:
    try:
        from sqlalchemy import select

        from server.storage.db import get_session_factory
        from server.storage.models import StockSnapshot

        # Sync bridge: use sync engine if available via run — called from worker thread
        import asyncio

        async def _load() -> list[str]:
            factory = get_session_factory()
            async with factory() as db:
                rows = (await db.execute(select(StockSnapshot.symbol))).scalars().all()
            return [str(s) for s in rows if s]

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_load())
        # Inside running loop but this function is sync in worker — shouldn't happen
        # Fall through to empty
        _ = loop
        return []
    except Exception as exc:  # noqa: BLE001
        logger.info("TX universe from DB failed: %s", exc)
        return []


def _universe_from_ak() -> list[str]:
    import akshare as ak

    df = ak.stock_info_a_code_name()
    if df is None or df.empty:
        return []
    col = "code" if "code" in df.columns else df.columns[0]
    return [str(c).zfill(6) for c in df[col].tolist()]


def resolve_universe_codes() -> list[str]:
    if len(_CODE_CACHE) >= 1000:
        return list(_CODE_CACHE)
    codes = _universe_from_db()
    if len(codes) >= 1000:
        remember_universe_codes(codes)
        return codes
    codes = _universe_from_ak()
    if len(codes) >= 1000:
        remember_universe_codes(codes)
        return codes
    if _CODE_CACHE:
        return list(_CODE_CACHE)
    raise RuntimeError("no A-share universe codes for Tencent board")


def fetch_spot_tencent_board() -> pd.DataFrame:
    """Pull full board via qt.gtimg.cn batches (800 × concurrent)."""
    t0 = time.monotonic()
    codes = resolve_universe_codes()
    prefs = [_to_pref(c) for c in codes]
    chunks = [prefs[i : i + TX_BATCH] for i in range(0, len(prefs), TX_BATCH)]
    workers = min(TX_WORKERS, max(1, len(chunks)))
    rows: list[dict[str, Any]] = []
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_fetch_batch, ch): i for i, ch in enumerate(chunks)}
        for fut in as_completed(futs):
            idx = futs[fut]
            try:
                part = fut.result()
                rows.extend(part)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"batch{idx}:{type(exc).__name__}")

    elapsed = time.monotonic() - t0
    if not rows:
        sched_log.info(
            "spot source %s failed elapsed=%.1fs batches=%d errors=%s",
            SOURCE_SPOT_TX,
            elapsed,
            len(chunks),
            errors[:6],
        )
        raise RuntimeError(f"empty Tencent board (errors={errors[:5]})")

    df = pd.DataFrame(rows)
    # Dedupe by code
    if "代码" in df.columns:
        df = df.drop_duplicates(subset=["代码"], keep="last")
    remember_universe_codes(df["代码"].astype(str).tolist())
    sched_log.info(
        "spot source %s success mode=batch rows=%d batches=%d workers=%d elapsed=%.1fs errors=%d",
        SOURCE_SPOT_TX,
        len(df),
        len(chunks),
        workers,
        elapsed,
        len(errors),
    )
    return df
