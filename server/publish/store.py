"""DB helpers for publish_runs."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.publish.stages import STAGE_KEYS, default_stages, resolve_stages
from server.storage.db import get_session_factory
from server.storage.models import PublishRun

PIPELINE_STATUSES = (
    "pending",
    "written",
    "validated",
    "illustrated",
    "styled",
    "drafted",
    "published",
    "failed",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def get_run_by_date(pub_date: date) -> PublishRun | None:
    factory = get_session_factory()
    async with factory() as db:
        return (
            await db.execute(select(PublishRun).where(PublishRun.pub_date == pub_date))
        ).scalar_one_or_none()


async def get_run(run_id: str) -> PublishRun | None:
    factory = get_session_factory()
    async with factory() as db:
        return await db.get(PublishRun, run_id)


async def create_run(pub_date: date, *, overwrite: bool = False) -> PublishRun:
    factory = get_session_factory()
    async with factory() as db:
        existing = (
            await db.execute(select(PublishRun).where(PublishRun.pub_date == pub_date))
        ).scalar_one_or_none()
        if existing and not overwrite:
            return existing
        if existing and overwrite:
            await db.delete(existing)
            await db.flush()
        row = PublishRun(
            id=uuid4().hex,
            pub_date=pub_date,
            status="pending",
            stages=default_stages(),
            created_at=_now(),
            updated_at=_now(),
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row


async def update_run(run_id: str, **fields: Any) -> PublishRun | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(PublishRun, run_id)
        if row is None:
            return None
        for k, v in fields.items():
            if hasattr(row, k):
                setattr(row, k, v)
        row.updated_at = _now()
        await db.commit()
        await db.refresh(row)
        return row


async def set_stage(
    run_id: str,
    name: str,
    state: str,
    detail: str | None = None,
) -> PublishRun | None:
    if name not in STAGE_KEYS:
        return None
    row = await get_run(run_id)
    if row is None:
        return None
    stages = dict(resolve_stages(row))
    stages[name] = {"state": state, "detail": detail or ""}
    return await update_run(run_id, stages=stages)


async def list_runs(*, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    factory = get_session_factory()
    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    offset = (page - 1) * page_size
    async with factory() as db:
        total = len((await db.execute(select(PublishRun))).scalars().all())
        rows = (
            await db.execute(
                select(PublishRun)
                .order_by(PublishRun.pub_date.desc())
                .offset(offset)
                .limit(page_size)
            )
        ).scalars().all()
    return {
        "items": [_brief(r) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def _brief(row: PublishRun) -> dict[str, Any]:
    return {
        "id": row.id,
        "pub_date": row.pub_date.isoformat(),
        "status": row.status,
        "publish_mode": row.publish_mode,
        "title": row.title,
        "draft_id": row.draft_id,
        "publish_id": row.publish_id,
        "error": row.error,
        "stages": resolve_stages(row),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def run_detail(row: PublishRun, *, include_html: bool = False) -> dict[str, Any]:
    d = _brief(row)
    d["article_md"] = row.article_md
    if include_html:
        d["article_html"] = row.article_html
    return d
