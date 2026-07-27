"""Working memory — watchlist / positions / session entities → PostgreSQL."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.storage.db import get_session_factory
from server.storage.models import WorkingEntity, WorkingPosition, WorkingWatchlist


async def list_watchlist() -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(WorkingWatchlist).order_by(WorkingWatchlist.symbol))).scalars().all()
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "name": r.name,
                "notes": r.notes,
                "meta": r.meta,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ]


async def upsert_watchlist(
    symbol: str,
    *,
    name: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    symbol = symbol.strip().upper()
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(select(WorkingWatchlist).where(WorkingWatchlist.symbol == symbol))
        ).scalar_one_or_none()
        if row is None:
            row = WorkingWatchlist(id=uuid4().hex, symbol=symbol, name=name, notes=notes)
            db.add(row)
        else:
            if name is not None:
                row.name = name
            if notes is not None:
                row.notes = notes
        await db.commit()
        await db.refresh(row)
        return {
            "id": row.id,
            "symbol": row.symbol,
            "name": row.name,
            "notes": row.notes,
            "meta": row.meta,
        }


async def delete_watchlist(symbol: str) -> bool:
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(
                select(WorkingWatchlist).where(WorkingWatchlist.symbol == symbol.strip().upper())
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        await db.delete(row)
        await db.commit()
        return True


async def list_positions() -> list[dict[str, Any]]:
    from server.trading.fees import enrich_position_row

    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(WorkingPosition).order_by(WorkingPosition.symbol))).scalars().all()
        out: list[dict[str, Any]] = []
        for r in rows:
            base = {
                "id": r.id,
                "symbol": r.symbol,
                "quantity": r.quantity,
                "cost": r.cost,  # 买入价
                "notes": r.notes,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            out.append(enrich_position_row(base))
        return out


async def upsert_position(
    symbol: str,
    *,
    quantity: float,
    cost: float = 0.0,
    notes: str | None = None,
) -> dict[str, Any]:
    from server.trading.fees import enrich_position_row

    symbol = symbol.strip().upper()
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(select(WorkingPosition).where(WorkingPosition.symbol == symbol))
        ).scalar_one_or_none()
        if row is None:
            row = WorkingPosition(
                id=uuid4().hex, symbol=symbol, quantity=quantity, cost=cost, notes=notes
            )
            db.add(row)
        else:
            row.quantity = quantity
            row.cost = cost
            if notes is not None:
                row.notes = notes
        await db.commit()
        await db.refresh(row)
        return enrich_position_row(
            {
                "id": row.id,
                "symbol": row.symbol,
                "quantity": row.quantity,
                "cost": row.cost,
                "notes": row.notes,
            }
        )


async def delete_position(symbol: str) -> bool:
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(
                select(WorkingPosition).where(WorkingPosition.symbol == symbol.strip().upper())
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        await db.delete(row)
        await db.commit()
        return True


async def touch_entities(
    entities: list[tuple[str, str]],
    *,
    session_id: str | None = None,
) -> None:
    """Upsert (name, label) pairs into working entities."""
    if not entities:
        return
    factory = get_session_factory()
    async with factory() as db:
        for name, label in entities:
            name = name.strip()
            label = (label or "Concept").strip()
            if not name:
                continue
            existing = (
                await db.execute(
                    select(WorkingEntity).where(
                        WorkingEntity.name == name, WorkingEntity.label == label
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    WorkingEntity(
                        id=uuid4().hex,
                        name=name,
                        label=label,
                        session_id=session_id,
                    )
                )
            else:
                existing.session_id = session_id or existing.session_id
        await db.commit()


async def snapshot() -> dict[str, Any]:
    return {
        "watchlist": await list_watchlist(),
        "positions": await list_positions(),
    }
