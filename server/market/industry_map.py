"""Industry map for non-EM snapshot sources (TX / Sina)."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MAP: dict[str, str] = {}
_MAP_PATH = Path(__file__).resolve().parents[2] / "data" / "industry_map.json"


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
            else:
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


def try_fetch_sina_industry_map() -> int:
    """Best-effort: build map from sina industry boards (non-EM)."""
    try:
        import akshare as ak

        # stock_sector_detail / industry — prefer ths abstract name list if available
        df = None
        for fn_name in ("stock_board_industry_name_ths", "stock_industry_clf_hist_sina"):
            fn = getattr(ak, fn_name, None)
            if fn is None:
                continue
            try:
                df = fn()
                if df is not None and not getattr(df, "empty", True):
                    break
            except Exception:  # noqa: BLE001
                continue
        if df is None or getattr(df, "empty", True):
            return 0
        # Heuristic columns
        code_col = next((c for c in df.columns if "代码" in str(c) or str(c).lower() == "code"), None)
        ind_col = next(
            (c for c in df.columns if "行业" in str(c) or "板块" in str(c) or "name" in str(c).lower()),
            None,
        )
        if not code_col or not ind_col:
            return 0
        rows = [
            {"symbol": str(r[code_col]), "industry": str(r[ind_col])}
            for _, r in df.iterrows()
        ]
        before = len(_MAP)
        remember_industries(rows, persist=True)
        return max(0, len(_MAP) - before)
    except Exception as exc:  # noqa: BLE001
        logger.info("sina industry map soft-fail: %s", exc)
        return 0
