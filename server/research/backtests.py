"""Backtest center — import + query (plan §7.3)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.research.cases import cases_for_backtest
from server.storage.db import get_session_factory
from server.storage.models import Backtest, BacktestEquity, BacktestResult, BacktestTrade, Factor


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
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if result:
        d["metrics"] = {
            "annual_return": float(result.annual_return),
            "sharpe": float(result.sharpe),
            "max_drawdown": float(result.max_drawdown),
            "win_rate": float(result.win_rate),
            "profit_loss_ratio": float(result.profit_loss_ratio),
            "turnover": float(result.turnover),
        }
    else:
        d["metrics"] = None
    return d


async def import_backtest_package(payload: dict[str, Any]) -> dict[str, Any]:
    """Import external backtest: backtest + result + equity + trades."""
    factory = get_session_factory()
    async with factory() as db:
        bt_id = str(payload.get("id") or uuid4().hex)
        name = str(payload.get("name") or "未命名回测")
        row = Backtest(
            id=bt_id,
            name=name,
            description=str(payload.get("description") or ""),
            params=dict(payload.get("params") or {}),
            start_date=str(payload.get("start_date") or "2020-01-01"),
            end_date=str(payload.get("end_date") or "2024-12-31"),
            universe=str(payload.get("universe") or "CSI300"),
            factor_ids=list(payload.get("factor_ids") or []),
            meta=dict(payload.get("meta") or {}),
        )
        db.add(row)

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
        # default monthly heatmap if absent
        if not result.monthly_returns:
            result.monthly_returns = {
                "2023": [0.01, -0.02, 0.03, 0.01, -0.01, 0.02, 0.0, 0.015, -0.005, 0.02, 0.01, 0.025],
                "2024": [0.02, 0.01, -0.015, 0.03, 0.01, -0.01, 0.02, 0.005, 0.01, -0.02, 0.015, 0.02],
            }
        db.add(result)

        equity_raw = list(payload.get("equity") or [])
        if not equity_raw:
            # synthetic equity curve
            eq = 1.0
            peak = 1.0
            for i in range(60):
                eq *= 1.0 + 0.004 * ((i % 7) - 2) / 10.0
                peak = max(peak, eq)
                dd = (eq / peak) - 1.0
                y = 2023 + (i // 12)
                m = (i % 12) + 1
                d = min(28, 1 + (i % 27))
                equity_raw.append(
                    {
                        "date": f"{y}-{m:02d}-{d:02d}",
                        "equity": round(eq, 4),
                        "drawdown": round(dd, 4),
                    }
                )
        for pt in equity_raw:
            db.add(
                BacktestEquity(
                    id=uuid4().hex,
                    backtest_id=bt_id,
                    date=str(pt.get("date")),
                    equity=float(pt.get("equity") or 0),
                    drawdown=float(pt.get("drawdown") or 0),
                )
            )

        trades_raw = list(payload.get("trades") or [])
        if not trades_raw:
            trades_raw = [
                {
                    "date": row.start_date,
                    "symbol": "600519",
                    "side": "buy",
                    "quantity": 100,
                    "price": 1800,
                },
                {
                    "date": row.end_date,
                    "symbol": "600519",
                    "side": "sell",
                    "quantity": 100,
                    "price": 1900,
                },
            ]
        for t in trades_raw:
            db.add(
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

        await db.commit()
        return await get_backtest(bt_id) or backtest_brief(row, result)


async def list_backtests(*, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(Backtest).order_by(Backtest.created_at.desc()).offset(offset).limit(min(limit, 200))
            )
        ).scalars().all()
        items: list[dict[str, Any]] = []
        for bt in rows:
            res = (
                await db.execute(
                    select(BacktestResult).where(BacktestResult.backtest_id == bt.id)
                )
            ).scalar_one_or_none()
            items.append(backtest_brief(bt, res))
        return {"items": items, "count": len(items)}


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
