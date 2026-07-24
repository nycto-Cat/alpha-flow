"""PG-backed app settings (hot-read on each use; no process restart)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from server.research.date_window import (
    DEFAULT_LOOKBACK_YEARS,
    resolve_research_window,
    window_to_iso,
)
from server.storage.db import get_session_factory
from server.storage.models import AppSetting

# Scheduled daily factor-eval window (Settings UI「研究」)
KEY_FACTOR_EVAL_WINDOW = "research.factor_eval_window"
GROUP_RESEARCH = "research"

_DEFAULT_FACTOR_EVAL_WINDOW: dict[str, Any] = {
    "start": None,  # YYYY-MM-DD or null → auto
    "end": None,  # YYYY-MM-DD or null → latest trading day
    "lookback_years": DEFAULT_LOOKBACK_YEARS,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def get_setting(key: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(AppSetting, key)
        if row is None:
            return None
        return {
            "key": row.key,
            "value": dict(row.value or {}),
            "group": row.group,
            "label": row.label,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


async def upsert_setting(
    key: str,
    value: dict[str, Any],
    *,
    group: str = "general",
    label: str = "",
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(AppSetting, key)
        if row is None:
            row = AppSetting(key=key, value=dict(value), group=group, label=label or key)
            db.add(row)
        else:
            row.value = dict(value)
            if group:
                row.group = group
            if label:
                row.label = label
            row.updated_at = _now()
        await db.commit()
        await db.refresh(row)
        return {
            "key": row.key,
            "value": dict(row.value or {}),
            "group": row.group,
            "label": row.label,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


async def list_settings(*, group: str | None = None) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        q = select(AppSetting).order_by(AppSetting.group, AppSetting.key)
        if group:
            q = q.where(AppSetting.group == group)
        rows = (await db.execute(q)).scalars().all()
        items = [
            {
                "key": r.key,
                "value": dict(r.value or {}),
                "group": r.group,
                "label": r.label,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ]
    # Ensure research defaults appear even before first save
    if group in (None, GROUP_RESEARCH) and not any(i["key"] == KEY_FACTOR_EVAL_WINDOW for i in items):
        items.insert(
            0,
            {
                "key": KEY_FACTOR_EVAL_WINDOW,
                "value": dict(_DEFAULT_FACTOR_EVAL_WINDOW),
                "group": GROUP_RESEARCH,
                "label": "每日因子评估窗口",
                "updated_at": None,
            },
        )
    return {"items": items, "count": len(items)}


async def get_factor_eval_window_config() -> dict[str, Any]:
    row = await get_setting(KEY_FACTOR_EVAL_WINDOW)
    raw = dict(_DEFAULT_FACTOR_EVAL_WINDOW)
    if row and isinstance(row.get("value"), dict):
        raw.update(row["value"])
    return raw


async def resolve_factor_eval_job_window() -> tuple[str, str, dict[str, Any]]:
    """Resolve start/end ISO for the daily factor-eval job from PG settings."""
    cfg = await get_factor_eval_window_config()
    years = int(cfg.get("lookback_years") or DEFAULT_LOOKBACK_YEARS)
    start = cfg.get("start") or None
    end = cfg.get("end") or None
    # Empty strings → auto
    if isinstance(start, str) and not start.strip():
        start = None
    if isinstance(end, str) and not end.strip():
        end = None
    s, e = resolve_research_window(start, end, lookback_years=years)
    start_iso, end_iso = window_to_iso(s, e)
    return start_iso, end_iso, {**cfg, "resolved_start": start_iso, "resolved_end": end_iso}


async def save_factor_eval_window(
    *,
    start: str | None = None,
    end: str | None = None,
    lookback_years: int = DEFAULT_LOOKBACK_YEARS,
) -> dict[str, Any]:
    value = {
        "start": (start or "").strip() or None,
        "end": (end or "").strip() or None,
        "lookback_years": max(1, min(int(lookback_years), 10)),
    }
    saved = await upsert_setting(
        KEY_FACTOR_EVAL_WINDOW,
        value,
        group=GROUP_RESEARCH,
        label="每日因子评估窗口",
    )
    # Preview resolved window immediately
    s, e = resolve_research_window(value["start"], value["end"], lookback_years=value["lookback_years"])
    start_iso, end_iso = window_to_iso(s, e)
    saved["resolved"] = {"start": start_iso, "end": end_iso}
    return saved
