"""Lazy field enrichment when snapshot source is TX / Sina."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# Symbols whose PB was filled via price÷BPS (cleared on EM restore)
_PB_COMPUTED: set[str] = set()
_TX_FILLED: set[str] = set()  # turnover/pe/mcap filled from Tencent quote
_BPS_CACHE: dict[str, float] = {}
_EPS_CACHE: dict[str, float] = {}
_IN_FLIGHT: set[str] = set()
_enrich_task: asyncio.Task[None] | None = None
_MAX_BATCH = 80


def clear_computed_pb() -> None:
    _PB_COMPUTED.clear()
    _TX_FILLED.clear()


def is_pb_computed(symbol: str) -> bool:
    code = _norm(symbol)
    return code in _PB_COMPUTED


def _norm(symbol: str) -> str:
    m = re.search(r"(\d{6})", str(symbol or ""))
    return m.group(1) if m else ""


def _fetch_bps_sync(code: str) -> float | None:
    if code in _BPS_CACHE:
        return _BPS_CACHE[code]
    from server.market import symbol_sources as ss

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


def _fetch_eps_sync(code: str) -> float | None:
    if code in _EPS_CACHE:
        return _EPS_CACHE[code]
    from server.market import symbol_sources as ss

    for fn in (ss.fetch_financials_ths, ss.fetch_financials_sina, ss.fetch_financials_em):
        try:
            data = fn(code)
            eps = data.get("eps_ttm") or data.get("eps")
            if eps is None:
                continue
            x = float(eps)
            if x == x and abs(x) > 1e-9:
                _EPS_CACHE[code] = x
                return x
        except Exception:  # noqa: BLE001
            continue
    return None


def _tx_batch_quotes(codes: list[str]) -> dict[str, dict[str, float | None]]:
    """Pull turnover/PE/caps from qt.gtimg.cn for a small code list."""
    from server.market.spot_tencent import _fetch_batch, _to_pref

    prefs = [_to_pref(c) for c in codes]
    rows = _fetch_batch(prefs)
    out: dict[str, dict[str, float | None]] = {}
    for r in rows:
        code = _norm(str(r.get("代码") or ""))
        if not code:
            continue
        out[code] = {
            "latest": r.get("最新价"),
            "turnover_rate": r.get("换手率"),
            "pe": r.get("市盈率-动态"),
            "total_market_cap": r.get("总市值"),
            "circ_market_cap": r.get("流通市值"),
        }
    return out


async def enrich_pb_for_symbols(symbols: list[str]) -> int:
    """Compute PB = latest/BPS (and PE=latest/EPS when missing)."""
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
                select(
                    StockSnapshot.symbol,
                    StockSnapshot.latest,
                    StockSnapshot.pb,
                    StockSnapshot.pe,
                ).where(StockSnapshot.symbol.in_(codes))
            )
        ).all()

    need_pb: list[tuple[str, float]] = []
    need_pe: list[tuple[str, float]] = []
    for sym, latest, pb, pe in rows:
        if latest is None or float(latest) <= 0:
            continue
        if pb is None:
            need_pb.append((str(sym), float(latest)))
        if pe is None:
            need_pe.append((str(sym), float(latest)))

    updated = 0
    for code, latest in need_pb[:_MAX_BATCH]:
        _IN_FLIGHT.add(code)
        try:
            bps = await asyncio.to_thread(_fetch_bps_sync, code)
            if bps is None:
                continue
            pb_val = round(latest / bps, 2)
            async with factory() as db:
                await db.execute(
                    update(StockSnapshot).where(StockSnapshot.symbol == code).values(pb=pb_val)
                )
                await db.commit()
            _PB_COMPUTED.add(code)
            updated += 1
        except Exception as exc:  # noqa: BLE001
            logger.info("PB enrich %s failed: %s", code, exc)
        finally:
            _IN_FLIGHT.discard(code)
        await asyncio.sleep(0.02)

    for code, latest in need_pe[: min(20, _MAX_BATCH)]:
        if code in _IN_FLIGHT:
            continue
        _IN_FLIGHT.add(code)
        try:
            eps = await asyncio.to_thread(_fetch_eps_sync, code)
            if eps is None:
                continue
            pe_val = round(latest / eps, 2)
            async with factory() as db:
                await db.execute(
                    update(StockSnapshot).where(StockSnapshot.symbol == code).values(pe=pe_val)
                )
                await db.commit()
            updated += 1
        except Exception as exc:  # noqa: BLE001
            logger.info("PE enrich %s failed: %s", code, exc)
        finally:
            _IN_FLIGHT.discard(code)
        await asyncio.sleep(0.02)
    return updated


async def enrich_tx_fields_for_symbols(symbols: list[str]) -> int:
    """Fill turnover_rate / PE / market caps from Tencent for Sina-degraded boards."""
    codes = []
    seen: set[str] = set()
    for s in symbols:
        c = _norm(s)
        if c and c not in seen:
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
                select(
                    StockSnapshot.symbol,
                    StockSnapshot.turnover_rate,
                    StockSnapshot.pe,
                    StockSnapshot.total_market_cap,
                ).where(StockSnapshot.symbol.in_(codes))
            )
        ).all()

    need = [
        str(sym)
        for sym, turn, pe, mcap in rows
        if turn is None or pe is None or mcap is None
    ]
    if not need:
        return 0

    batch = need[:_MAX_BATCH]
    try:
        quotes = await asyncio.to_thread(_tx_batch_quotes, batch)
    except Exception as exc:  # noqa: BLE001
        logger.info("TX field enrich failed: %s", exc)
        return 0

    updated = 0
    async with factory() as db:
        for code, q in quotes.items():
            values: dict[str, Any] = {}
            if q.get("turnover_rate") is not None:
                values["turnover_rate"] = float(q["turnover_rate"])
            if q.get("pe") is not None:
                values["pe"] = float(q["pe"])
            if q.get("total_market_cap") is not None:
                values["total_market_cap"] = float(q["total_market_cap"])
            if q.get("circ_market_cap") is not None:
                values["circ_market_cap"] = float(q["circ_market_cap"])
            if q.get("latest") is not None:
                values["latest"] = float(q["latest"])
            if not values:
                continue
            await db.execute(
                update(StockSnapshot).where(StockSnapshot.symbol == code).values(**values)
            )
            _TX_FILLED.add(code)
            updated += 1
        await db.commit()
    return updated


def kick_limited_source_enrich(symbols: list[str], *, source: str | None = None) -> None:
    """Fire-and-forget: TX quote fields (Sina) + PB/PE from financials."""
    global _enrich_task
    codes = [_norm(s) for s in symbols if _norm(s)]
    if not codes:
        return
    # Same-loop create_task only (safe with shared asyncpg). Never asyncio.run
    # in a worker thread against get_session_factory().
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    src = (source or "").lower()
    want_tx = "sina" in src

    async def _run() -> None:
        try:
            n_tx = 0
            if want_tx:
                n_tx = await enrich_tx_fields_for_symbols(codes)
            n_pb = await enrich_pb_for_symbols(codes)
            if n_tx or n_pb:
                logger.info("snapshot enrich tx=%d pb/pe=%d", n_tx, n_pb)
            # Enrich may finish after close archive — copy newly filled PE into stock_daily
            if n_tx or n_pb:
                try:
                    from server.market.snapshots import backfill_daily_valuation_from_snapshot

                    val = await backfill_daily_valuation_from_snapshot()
                    if int(val.get("updated") or 0) > 0:
                        logger.info(
                            "post-enrich valuation copy updated=%s trade_date=%s",
                            val.get("updated"),
                            val.get("trade_date"),
                        )
                except Exception as val_exc:  # noqa: BLE001
                    logger.info("post-enrich valuation copy soft-fail: %s", val_exc)
        except Exception as exc:  # noqa: BLE001
            logger.info("snapshot enrich task failed: %s", exc)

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


# Backward-compatible alias
def kick_pb_enrich(symbols: list[str]) -> None:
    kick_limited_source_enrich(symbols)


async def watchlist_symbols() -> list[str]:
    try:
        from server.memory import working

        wl = await working.list_watchlist()
        return [str(x.get("symbol") or "") for x in wl]
    except Exception:  # noqa: BLE001
        return []


async def coverage_stats() -> dict[str, float]:
    """Fraction of board rows with key fields filled."""
    from sqlalchemy import func, select

    from server.storage.db import get_session_factory
    from server.storage.models import StockSnapshot

    factory = get_session_factory()
    async with factory() as db:
        total = int(
            (await db.execute(select(func.count()).select_from(StockSnapshot))).scalar_one() or 0
        )
        if total <= 0:
            return {
                "pb": 0.0,
                "industry": 0.0,
                "pe": 0.0,
                "turnover_rate": 0.0,
                "total_market_cap": 0.0,
            }

        async def _frac(col) -> float:  # noqa: ANN001
            n = int(
                (
                    await db.execute(
                        select(func.count()).select_from(StockSnapshot).where(col.is_not(None))
                    )
                ).scalar_one()
                or 0
            )
            return n / total

        pb = await _frac(StockSnapshot.pb)
        pe = await _frac(StockSnapshot.pe)
        turn = await _frac(StockSnapshot.turnover_rate)
        mcap = await _frac(StockSnapshot.total_market_cap)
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
    return {
        "pb": pb,
        "pe": pe,
        "turnover_rate": turn,
        "total_market_cap": mcap,
        "industry": ind_n / total,
    }


def annotate_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach pb_note / field notes for UI."""
    out = []
    for it in items:
        row = dict(it)
        sym = _norm(str(row.get("symbol") or ""))
        if sym in _PB_COMPUTED and row.get("pb") is not None:
            row["pb_note"] = "computed"
            row["pb_label"] = "PB(computed)"
        if sym in _TX_FILLED:
            row["quote_note"] = "tx_enrich"
        out.append(row)
    return out
