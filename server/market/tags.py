"""Custom stock tags (用户/Agent 标签)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select

from server.storage.db import get_session_factory
from server.storage.models import StockTag, Tag

TAG_MAX_MEMBERS = 200
DEFAULT_COLORS = ("#5B8DEF", "#3D9A6A", "#C45C26", "#7B6BB0", "#B8860B", "#4A7C8C")


def _norm_symbol(symbol: str) -> str:
    m = re.search(r"(\d{6})", str(symbol or ""))
    return m.group(1) if m else str(symbol).strip()


def tag_to_dict(row: Tag, *, member_count: int | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "color": row.color,
        "description": row.description,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "member_count": member_count,
    }


async def list_tags() -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(Tag).order_by(Tag.created_at.desc()))).scalars().all()
        counts = dict(
            (await db.execute(select(StockTag.tag_id, func.count()).group_by(StockTag.tag_id))).all()
        )
        items = [tag_to_dict(r, member_count=int(counts.get(r.id, 0))) for r in rows]
        return {"items": items, "count": len(items)}


async def get_or_create_tag(
    name: str,
    *,
    created_by: str = "user",
    color: str | None = None,
    description: str | None = None,
) -> Tag:
    name = name.strip()
    if not name:
        raise ValueError("标签名不能为空")
    factory = get_session_factory()
    async with factory() as db:
        row = (await db.execute(select(Tag).where(Tag.name == name))).scalar_one_or_none()
        if row is not None:
            return row
        n_existing = (await db.execute(select(func.count()).select_from(Tag))).scalar() or 0
        row = Tag(
            id=uuid4().hex,
            name=name,
            color=color or DEFAULT_COLORS[int(n_existing) % len(DEFAULT_COLORS)],
            description=description,
            created_by=created_by or "user",
            created_at=datetime.now(timezone.utc),
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row


async def update_tag(
    tag_id: str,
    *,
    name: str | None = None,
    color: str | None = None,
    description: str | None = None,
) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Tag, tag_id)
        if row is None:
            return None
        if name is not None:
            row.name = name.strip()
        if color is not None:
            row.color = color
        if description is not None:
            row.description = description
        await db.commit()
        await db.refresh(row)
        return tag_to_dict(row)


async def delete_tag(tag_id: str) -> bool:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Tag, tag_id)
        if row is None:
            return False
        await db.delete(row)
        await db.commit()
        return True


async def assign_tag(
    symbols: list[str],
    tag: str,
    *,
    reason: str | None = None,
    created_by: str = "user",
) -> dict[str, Any]:
    codes = [_norm_symbol(s) for s in symbols]
    codes = [c for c in codes if c]
    if not codes:
        return {"ok": False, "error": "无有效股票代码"}
    row = await get_or_create_tag(tag, created_by=created_by)
    factory = get_session_factory()
    async with factory() as db:
        cur = (
            await db.execute(
                select(func.count()).select_from(StockTag).where(StockTag.tag_id == row.id)
            )
        ).scalar() or 0
        existing = set(
            (
                await db.execute(
                    select(StockTag.symbol).where(
                        StockTag.tag_id == row.id, StockTag.symbol.in_(codes)
                    )
                )
            ).scalars().all()
        )
        to_add = [c for c in codes if c not in existing]
        if int(cur) + len(to_add) > TAG_MAX_MEMBERS:
            return {
                "ok": False,
                "error": f"标签过泛无意义：单个标签下股票不可超过 {TAG_MAX_MEMBERS} 只"
                f"（当前 {cur}，本次拟新增 {len(to_add)}）",
                "tag": tag_to_dict(row, member_count=int(cur)),
                "limit": TAG_MAX_MEMBERS,
            }
        for c in to_add:
            db.add(
                StockTag(
                    symbol=c,
                    tag_id=row.id,
                    created_by=created_by or "user",
                    reason=reason,
                    created_at=datetime.now(timezone.utc),
                )
            )
        await db.commit()
        new_count = int(cur) + len(to_add)
    return {
        "ok": True,
        "tag": tag_to_dict(row, member_count=new_count),
        "assigned": to_add,
        "skipped_existing": sorted(existing),
        "count": new_count,
        "reason": reason,
    }


async def remove_tag(symbols: list[str], tag: str) -> dict[str, Any]:
    codes = [_norm_symbol(s) for s in symbols if _norm_symbol(s)]
    factory = get_session_factory()
    async with factory() as db:
        row = (await db.execute(select(Tag).where(Tag.name == tag.strip()))).scalar_one_or_none()
        if row is None:
            return {"ok": False, "error": f"标签不存在: {tag}", "removed": []}
        await db.execute(
            delete(StockTag).where(StockTag.tag_id == row.id, StockTag.symbol.in_(codes))
        )
        await db.commit()
    return {"ok": True, "tag": tag, "removed": codes}


async def query_by_tag(tag: str) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        row = (await db.execute(select(Tag).where(Tag.name == tag.strip()))).scalar_one_or_none()
        if row is None:
            return {"ok": False, "error": f"标签不存在: {tag}", "items": [], "symbols": []}
        members = (
            await db.execute(
                select(StockTag)
                .where(StockTag.tag_id == row.id)
                .order_by(StockTag.created_at.desc())
            )
        ).scalars().all()
        items = [
            {
                "symbol": m.symbol,
                "created_by": m.created_by,
                "reason": m.reason,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in members
        ]
        return {
            "ok": True,
            "tag": tag_to_dict(row, member_count=len(items)),
            "items": items,
            "symbols": [m.symbol for m in members],
            "count": len(items),
        }


async def tags_for_symbol(symbol: str) -> list[dict[str, Any]]:
    code = _norm_symbol(symbol)
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(Tag, StockTag)
                .join(StockTag, StockTag.tag_id == Tag.id)
                .where(StockTag.symbol == code)
                .order_by(Tag.name)
            )
        ).all()
        out = []
        for tag, st in rows:
            d = tag_to_dict(tag)
            d["reason"] = st.reason
            d["assigned_by"] = st.created_by
            d["assigned_at"] = st.created_at.isoformat() if st.created_at else None
            out.append(d)
        return out


async def tags_for_symbols(symbols: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Batch tags lookup — one query for a page of symbols."""
    codes = sorted({_norm_symbol(s) for s in symbols if _norm_symbol(s)})
    out: dict[str, list[dict[str, Any]]] = {c: [] for c in codes}
    if not codes:
        return out
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockTag.symbol, Tag, StockTag)
                .join(Tag, Tag.id == StockTag.tag_id)
                .where(StockTag.symbol.in_(codes))
                .order_by(Tag.name)
            )
        ).all()
    for sym, tag, st in rows:
        code = _norm_symbol(str(sym))
        if code not in out:
            continue
        d = tag_to_dict(tag)
        d["reason"] = st.reason
        d["assigned_by"] = st.created_by
        d["assigned_at"] = st.created_at.isoformat() if st.created_at else None
        out[code].append(d)
    return out


async def symbols_for_tags(tag_names: list[str]) -> set[str]:
    if not tag_names:
        return set()
    factory = get_session_factory()
    async with factory() as db:
        tags = (
            await db.execute(select(Tag).where(Tag.name.in_([t.strip() for t in tag_names])))
        ).scalars().all()
        ids = [t.id for t in tags]
        if not ids:
            return set()
        syms = (
            await db.execute(select(StockTag.symbol).where(StockTag.tag_id.in_(ids)))
        ).scalars().all()
        return set(syms)
