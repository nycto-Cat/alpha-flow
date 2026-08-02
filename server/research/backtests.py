"""Backtest center — import + query (plan §7.3)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.research.cases import cases_for_backtest
from server.storage.db import get_session_factory
from server.storage.models import Backtest, BacktestEquity, BacktestResult, BacktestTrade, Factor

CATEGORY_ENGINE_ACCEPTANCE = "engine_acceptance"
CATEGORY_SAMPLE = "sample"
CATEGORY_RESEARCH = "research"


def infer_backtest_category(row: Backtest) -> str:
    meta = dict(row.meta or {})
    cat = meta.get("category")
    if cat:
        return str(cat)
    name = str(row.name or "")
    desc = str(row.description or "")
    if name.startswith("acc-"):
        return CATEGORY_ENGINE_ACCEPTANCE
    if meta.get("sample") or "样例" in name or "样例" in desc or name.lower().startswith("demo"):
        return CATEGORY_SAMPLE
    return CATEGORY_RESEARCH


def is_soft_deleted(row: Backtest) -> bool:
    return bool((row.meta or {}).get("deleted_at"))


def backtest_brief(row: Backtest, result: BacktestResult | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "params": dict(row.params or {}),
        "start_date": row.start_date,
        "end_date": row.end_date,
        "universe": row.universe,
        "factor_ids": list(row.factor_ids or []),
        "meta": dict(row.meta or {}),
        "category": infer_backtest_category(row),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if result:
        rmeta = dict(result.meta or {})
        d["metrics"] = {
            "annual_return": float(result.annual_return),
            "sharpe": float(result.sharpe),
            "max_drawdown": float(result.max_drawdown),
            "win_rate": float(result.win_rate),
            "profit_loss_ratio": float(result.profit_loss_ratio),
            "turnover": float(result.turnover),
            "excess_annual_return": rmeta.get("excess_annual_return"),
            "volatility": rmeta.get("volatility"),
        }
    else:
        d["metrics"] = None
    return d


async def import_backtest_package(payload: dict[str, Any]) -> dict[str, Any]:
    """Import external backtest: backtest + result + equity + trades."""
    factory = get_session_factory()
    async with factory() as db:
        bt_id, row, result = _build_backtest_rows(payload)
        db.add(row)
        db.add(result)
        for eq in _build_equity_rows(bt_id, payload, row):
            db.add(eq)
        for tr in _build_trade_rows(bt_id, payload, row):
            db.add(tr)
        await db.commit()
        return await get_backtest(bt_id) or backtest_brief(row, result)


def import_backtest_package_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """Sync persist for ToolHandlers (avoids nested asyncio.run poisoning asyncpg pool)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from server.config import get_settings

    settings = get_settings()
    raw = settings.database_url or ""
    # Prefer psycopg3 sync driver (project dep); strip asyncpg
    if "+asyncpg" in raw:
        url = raw.replace("+asyncpg", "+psycopg")
    elif raw.startswith("postgresql://"):
        url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        url = raw
    if not url:
        raise RuntimeError("ALPHAFLOW_DATABASE_URL is not configured")
    engine = create_engine(url, pool_pre_ping=True)
    Session = sessionmaker(engine, expire_on_commit=False)
    try:
        with Session() as db:
            bt_id, row, result = _build_backtest_rows(payload)
            db.add(row)
            db.add(result)
            for eq in _build_equity_rows(bt_id, payload, row):
                db.add(eq)
            for tr in _build_trade_rows(bt_id, payload, row):
                db.add(tr)
            db.commit()
            brief = backtest_brief(row, result)
            equity_raw = list(payload.get("equity") or [])
            brief["equity_count"] = len(equity_raw)
            brief["id"] = bt_id
            return brief
    finally:
        engine.dispose()


def _build_backtest_rows(payload: dict[str, Any]) -> tuple[str, Backtest, BacktestResult]:
    from server.research.date_window import resolve_research_window_iso

    bt_id = str(payload.get("id") or uuid4().hex)
    name = str(payload.get("name") or "未命名回测")
    start_raw = payload.get("start_date")
    end_raw = payload.get("end_date")
    if start_raw and end_raw:
        start_date, end_date = str(start_raw)[:10], str(end_raw)[:10]
    else:
        start_date, end_date = resolve_research_window_iso(start_raw, end_raw)
    row = Backtest(
        id=bt_id,
        name=name,
        description=str(payload.get("description") or ""),
        params=dict(payload.get("params") or {}),
        start_date=start_date,
        end_date=end_date,
        universe=str(payload.get("universe") or "CSI300"),
        factor_ids=list(payload.get("factor_ids") or []),
        meta=dict(payload.get("meta") or {}),
    )
    if name.startswith("acc-") and not row.meta.get("category"):
        row.meta = {**dict(row.meta or {}), "category": CATEGORY_ENGINE_ACCEPTANCE}
    metrics = dict(payload.get("result") or payload.get("metrics") or {})
    result = BacktestResult(
        id=uuid4().hex,
        backtest_id=bt_id,
        annual_return=float(metrics.get("annual_return") or 0),
        sharpe=float(metrics.get("sharpe") or 0),
        max_drawdown=float(metrics.get("max_drawdown") or 0),
        win_rate=float(metrics.get("win_rate") or 0),
        profit_loss_ratio=float(metrics.get("profit_loss_ratio") or 0),
        turnover=float(metrics.get("turnover") or 0),
        monthly_returns=dict(metrics.get("monthly_returns") or payload.get("monthly_returns") or {}),
        meta=dict(metrics.get("meta") or {}),
    )
    # Do not fabricate monthly/equity/trades — empty is honest for incomplete imports
    return bt_id, row, result


def _build_equity_rows(bt_id: str, payload: dict[str, Any], row: Backtest) -> list[BacktestEquity]:
    equity_raw = list(payload.get("equity") or [])
    out: list[BacktestEquity] = []
    for pt in equity_raw:
        out.append(
            BacktestEquity(
                id=uuid4().hex,
                backtest_id=bt_id,
                date=str(pt.get("date")),
                equity=float(pt.get("equity") or 0),
                drawdown=float(pt.get("drawdown") or 0),
            )
        )
    return out


def _build_trade_rows(bt_id: str, payload: dict[str, Any], row: Backtest) -> list[BacktestTrade]:
    _ = row
    trades_raw = list(payload.get("trades") or [])
    out: list[BacktestTrade] = []
    for t in trades_raw:
        out.append(
            BacktestTrade(
                id=uuid4().hex,
                backtest_id=bt_id,
                date=str(t.get("date")),
                symbol=str(t.get("symbol") or ""),
                side=str(t.get("side") or "buy"),
                quantity=float(t.get("quantity") or 0),
                price=float(t.get("price") or 0),
                meta=dict(t.get("meta") or {}),
            )
        )
    return out


async def list_backtests(*, limit: int = 50, offset: int = 0, include_deleted: bool = False) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(Backtest).order_by(Backtest.created_at.desc()).offset(offset).limit(min(limit, 200))
            )
        ).scalars().all()
        items: list[dict[str, Any]] = []
        for bt in rows:
            if not include_deleted and is_soft_deleted(bt):
                continue
            res = (
                await db.execute(
                    select(BacktestResult).where(BacktestResult.backtest_id == bt.id)
                )
            ).scalar_one_or_none()
            items.append(backtest_brief(bt, res))
        return {"items": items, "count": len(items)}


async def soft_delete_backtest(backtest_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Backtest, backtest_id)
        if row is None:
            return None
        meta = dict(row.meta or {})
        meta["deleted_at"] = datetime.now(timezone.utc).isoformat()
        row.meta = meta
        await db.commit()
        await db.refresh(row)
        res = (
            await db.execute(select(BacktestResult).where(BacktestResult.backtest_id == backtest_id))
        ).scalar_one_or_none()
        return backtest_brief(row, res)


async def soft_delete_sample_backtests() -> dict[str, Any]:
    factory = get_session_factory()
    deleted: list[str] = []
    async with factory() as db:
        rows = (await db.execute(select(Backtest).order_by(Backtest.created_at.desc()))).scalars().all()
        for bt in rows:
            if is_soft_deleted(bt):
                continue
            if infer_backtest_category(bt) != CATEGORY_SAMPLE:
                continue
            meta = dict(bt.meta or {})
            meta["deleted_at"] = datetime.now(timezone.utc).isoformat()
            bt.meta = meta
            deleted.append(bt.id)
        if deleted:
            await db.commit()
    return {"deleted_ids": deleted, "count": len(deleted)}


async def get_backtest(backtest_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Backtest, backtest_id)
        if row is None:
            return None
        res = (
            await db.execute(select(BacktestResult).where(BacktestResult.backtest_id == backtest_id))
        ).scalar_one_or_none()
        equity = (
            await db.execute(
                select(BacktestEquity)
                .where(BacktestEquity.backtest_id == backtest_id)
                .order_by(BacktestEquity.date)
            )
        ).scalars().all()
        trades = (
            await db.execute(
                select(BacktestTrade)
                .where(BacktestTrade.backtest_id == backtest_id)
                .order_by(BacktestTrade.date)
            )
        ).scalars().all()
        factors: list[dict[str, Any]] = []
        for fid in row.factor_ids or []:
            f = await db.get(Factor, fid)
            if f:
                factors.append({"id": f.id, "name": f.name, "category": f.category, "status": f.status})
            else:
                factors.append({"id": fid, "missing": True})
        linked_cases = await cases_for_backtest(db, backtest_id)
        d = backtest_brief(row, res)
        d["monthly_returns"] = dict(res.monthly_returns or {}) if res else {}
        d["equity"] = [
            {"date": e.date, "equity": float(e.equity), "drawdown": float(e.drawdown)} for e in equity
        ]
        meta = dict(row.meta or {})
        d["benchmark_equity"] = list(meta.get("benchmark_equity") or [])
        d["cost_assumptions"] = (
            meta.get("cost_assumptions")
            or (dict(res.meta or {}).get("cost_assumptions") if res else None)
            or dict(row.params or {}).get("cost_assumptions")
        )
        d["trades"] = [
            {
                "id": t.id,
                "date": t.date,
                "symbol": t.symbol,
                "side": t.side,
                "quantity": float(t.quantity),
                "price": float(t.price),
            }
            for t in trades
        ]
        d["factors"] = factors
        d["selection_cases"] = linked_cases
        return d
