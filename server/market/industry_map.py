"""Industry map for snapshot sources (EM / TX / Sina)."""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MAP: dict[str, str] = {}
_MAP_PATH = Path(__file__).resolve().parents[2] / "data" / "industry_map.json"
_MAP_FETCHED_MONO = 0.0
_MAP_TTL_S = 24 * 3600.0


def _norm_code(code: str) -> str:
    m = re.search(r"(\d{6})", str(code))
    return m.group(1) if m else str(code).zfill(6)


def remember_industries(rows: list[dict[str, Any]] | None = None, *, persist: bool = False) -> None:
    """Update in-memory industry map from board rows (typically EM)."""
    global _MAP
    if not rows:
        return
    changed = False
    for r in rows:
        code = _norm_code(str(r.get("symbol") or r.get("代码") or ""))
        ind = str(r.get("industry") or r.get("所属行业") or r.get("行业") or "").strip()
        if code and ind and ind not in ("nan", "None", "-"):
            if _MAP.get(code) != ind:
                _MAP[code] = ind[:64]
                changed = True
    if persist and changed:
        _persist_map()


def _persist_map() -> None:
    try:
        _MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
        _MAP_PATH.write_text(json.dumps(_MAP, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.info("persist industry map failed: %s", exc)


def load_industry_map() -> dict[str, str]:
    global _MAP
    if _MAP:
        return _MAP
    try:
        if _MAP_PATH.exists():
            data = json.loads(_MAP_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _MAP = {str(k).zfill(6): str(v)[:64] for k, v in data.items() if v}
    except Exception as exc:  # noqa: BLE001
        logger.info("load industry map failed: %s", exc)
    return _MAP


def apply_industry_map(df_rows: list[dict[str, Any]]) -> int:
    """Fill empty 所属行业 / industry from map. Returns filled count."""
    m = load_industry_map()
    if not m:
        return 0
    n = 0
    for r in df_rows:
        cur = str(r.get("所属行业") or r.get("industry") or "").strip()
        if cur and cur not in ("nan", "None"):
            continue
        code = _norm_code(str(r.get("代码") or r.get("symbol") or ""))
        ind = m.get(code)
        if ind:
            if "所属行业" in r or "代码" in r:
                r["所属行业"] = ind
            r["industry"] = ind
            n += 1
    return n


async def hydrate_industry_map_from_db() -> int:
    """Seed map from existing stock_snapshots with non-empty industry."""
    from sqlalchemy import select

    from server.storage.db import get_session_factory
    from server.storage.models import StockSnapshot

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockSnapshot.symbol, StockSnapshot.industry).where(
                    StockSnapshot.industry != ""
                )
            )
        ).all()
    payload = [{"symbol": s, "industry": i} for s, i in rows if i]
    remember_industries(payload, persist=True)
    return len(payload)


def try_fetch_em_industry_map() -> int:
    """Build symbol→行业 from Eastmoney clist field f100 (所属行业)."""
    global _MAP, _MAP_FETCHED_MONO
    try:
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
            "fields": "f12,f14,f100,f3",
        }
        df = fetch_paginated_data(url, params)
        if df is None or getattr(df, "empty", True):
            return 0
        if "f12" not in df.columns or "f100" not in df.columns:
            logger.info("em industry map unexpected columns: %s", list(df.columns))
            return 0
        rows: list[dict[str, Any]] = []
        for _, r in df.iterrows():
            code = _norm_code(str(r.get("f12") or ""))
            ind = str(r.get("f100") or "").strip()
            if code and ind and ind not in ("nan", "None", "-", ""):
                rows.append({"symbol": code, "industry": ind[:64]})
        before = len(_MAP)
        remember_industries(rows, persist=True)
        _MAP_FETCHED_MONO = time.monotonic()
        logger.info(
            "em industry map refreshed size=%d rows=%d prev=%d",
            len(_MAP),
            len(rows),
            before,
        )
        return len(rows)
    except Exception as exc:  # noqa: BLE001
        logger.info("em industry map soft-fail: %s", exc)
        return 0


def try_fetch_sina_industry_map() -> int:
    """Deprecated fallback — prefer try_fetch_em_industry_map."""
    return try_fetch_em_industry_map()


def ensure_industry_map(*, force: bool = False, max_age_s: float = _MAP_TTL_S) -> dict[str, str]:
    """Ensure in-memory map is populated (disk cache or EM f100 fetch)."""
    global _MAP_FETCHED_MONO
    m = load_industry_map()
    if m and not force:
        if _MAP_PATH.exists():
            try:
                age = time.time() - _MAP_PATH.stat().st_mtime
                if age <= max_age_s:
                    return m
            except OSError:
                return m
        else:
            return m
    try_fetch_em_industry_map()
    return load_industry_map()
