"""Lazy PB (price÷BPS) enrichment when snapshot source is TX / Sina."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# Symbols whose PB was filled via price÷BPS (cleared on EM restore)
_PB_COMPUTED: set[str] = set()
_BPS_CACHE: dict[str, float] = {}
_IN_FLIGHT: set[str] = set()
_enrich_task: asyncio.Task[None] | None = None
_MAX_BATCH = 40


def clear_computed_pb() -> None:
    _PB_COMPUTED.clear()


def is_pb_computed(symbol: str) -> bool:
    code = _norm(symbol)
    return code in _PB_COMPUTED


def mark_pb_computed(symbols: list[str]) -> None:
    for s in symbols:
        c = _norm(s)
        if c:
            _PB_COMPUTED.add(c)


def _norm(symbol: str) -> str:
    m = re.search(r"(\d{6})", str(symbol or ""))
    return m.group(1) if m else ""


def _fetch_bps_sync(code: str) -> float | None:
    if code in _BPS_CACHE:
        return _BPS_CACHE[code]
    from server.market import symbol_sources as ss

    # Prefer non-EM when board is already on TX/Sina
    for fn in (ss.fetch_financials_ths, ss.fetch_financials_sina, ss.fetch_financials_em):
        try:
            data = fn(code)
            bps = data.get("bps")
            if bps is None:
                continue
            x = float(bps)
            if x == x and abs(x) > 1e-9:
                _BPS_CACHE[code] = x
                return x
        except Exception:  # noqa: BLE001
            continue
    return None


async def enrich_pb_for_symbols(symbols: list[str]) -> int:
    """Compute PB = latest/BPS for symbols missing pb; write back to stock_snapshots."""
    codes = []
    seen: set[str] = set()
    for s in symbols:
        c = _norm(s)
        if c and c not in seen and c not in _IN_FLIGHT:
            seen.add(c)
            codes.append(c)
    if not codes:
        return 0

    from sqlalchemy import select, update

    from server.storage.db import get_session_factory
    from server.storage.models import StockSnapshot

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockSnapshot.symbol, StockSnapshot.latest, StockSnapshot.pb).where(
                    StockSnapshot.symbol.in_(codes)
                )
            )
        ).all()

    need: list[tuple[str, float]] = []
    for sym, latest, pb in rows:
        if pb is not None:
            continue
        if latest is None or float(latest) <= 0:
            continue
        need.append((str(sym), float(latest)))

    if not need:
        return 0

    updated = 0
    for code, latest in need[:_MAX_BATCH]:
        _IN_FLIGHT.add(code)
        try:
            bps = await asyncio.to_thread(_fetch_bps_sync, code)
            if bps is None:
                continue
            pb_val = round(latest / bps, 2)
            async with factory() as db:
                await db.execute(
                    update(StockSnapshot)
                    .where(StockSnapshot.symbol == code)
                    .values(pb=pb_val)
                )
                await db.commit()
            _PB_COMPUTED.add(code)
            updated += 1
        except Exception as exc:  # noqa: BLE001
            logger.info("PB enrich %s failed: %s", code, exc)
        finally:
            _IN_FLIGHT.discard(code)
        await asyncio.sleep(0.05)
    return updated


def kick_pb_enrich(symbols: list[str]) -> None:
    """Fire-and-forget enrichment on the running loop."""
    global _enrich_task
    codes = [_norm(s) for s in symbols if _norm(s)]
    if not codes:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _run() -> None:
        try:
            n = await enrich_pb_for_symbols(codes)
            if n:
                logger.info("PB enrich wrote %d rows", n)
        except Exception as exc:  # noqa: BLE001
            logger.info("PB enrich task failed: %s", exc)

    # Chain onto existing task if busy
    if _enrich_task is not None and not _enrich_task.done():
        prev = _enrich_task

        async def _chain() -> None:
            try:
                await prev
            except Exception:  # noqa: BLE001
                pass
            await _run()

        _enrich_task = loop.create_task(_chain())
    else:
        _enrich_task = loop.create_task(_run())


async def watchlist_symbols() -> list[str]:
    try:
        from server.memory import working

        wl = await working.list_watchlist()
        return [str(x.get("symbol") or "") for x in wl]
    except Exception:  # noqa: BLE001
        return []


async def coverage_stats() -> dict[str, float]:
    """Fraction of board rows with pb / industry filled."""
    from sqlalchemy import func, select

    from server.storage.db import get_session_factory
    from server.storage.models import StockSnapshot

    factory = get_session_factory()
    async with factory() as db:
        total = int(
            (await db.execute(select(func.count()).select_from(StockSnapshot))).scalar_one() or 0
        )
        if total <= 0:
            return {"pb": 0.0, "industry": 0.0}
        pb_n = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(StockSnapshot)
                    .where(StockSnapshot.pb.is_not(None))
                )
            ).scalar_one()
            or 0
        )
        ind_n = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(StockSnapshot)
                    .where(StockSnapshot.industry != "")
                )
            ).scalar_one()
            or 0
        )
    return {"pb": pb_n / total, "industry": ind_n / total}


def annotate_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach pb_note / industry_note for UI."""
    out = []
    for it in items:
        row = dict(it)
        sym = _norm(str(row.get("symbol") or ""))
        if sym in _PB_COMPUTED and row.get("pb") is not None:
            row["pb_note"] = "computed"
            row["pb_label"] = "PB(computed)"
        out.append(row)
    return out
