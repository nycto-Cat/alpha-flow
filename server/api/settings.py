"""App settings REST API (research group hot-updates)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.research import app_settings as settings_svc
from server.research.date_window import (
    DEFAULT_LOOKBACK_YEARS,
    default_research_window,
    resolve_research_window,
    window_to_iso,
)

router = APIRouter(prefix="/api", tags=["settings"])


class FactorEvalWindowBody(BaseModel):
    start: str | None = None
    end: str | None = None
    lookback_years: int = Field(default=DEFAULT_LOOKBACK_YEARS, ge=1, le=10)


class SettingUpsertBody(BaseModel):
    key: str
    value: dict[str, Any] = Field(default_factory=dict)
    group: str = "general"
    label: str = ""


@router.get("/settings")
async def api_list_settings(group: str | None = None) -> dict[str, Any]:
    return await settings_svc.list_settings(group=group)


@router.get("/settings/research/factor-eval-window")
async def api_get_factor_eval_window() -> dict[str, Any]:
    cfg = await settings_svc.get_factor_eval_window_config()
    start_iso, end_iso, resolved = await settings_svc.resolve_factor_eval_job_window()
    return {
        "key": settings_svc.KEY_FACTOR_EVAL_WINDOW,
        "group": settings_svc.GROUP_RESEARCH,
        "value": cfg,
        "resolved": {"start": start_iso, "end": end_iso, **{k: v for k, v in resolved.items() if k.startswith("resolved")}},
    }


@router.put("/settings/research/factor-eval-window")
async def api_put_factor_eval_window(body: FactorEvalWindowBody) -> dict[str, Any]:
    return await settings_svc.save_factor_eval_window(
        start=body.start,
        end=body.end,
        lookback_years=body.lookback_years,
    )


@router.put("/settings/{key}")
async def api_put_setting(key: str, body: SettingUpsertBody) -> dict[str, Any]:
    if body.key and body.key != key:
        raise HTTPException(400, "key mismatch")
    return await settings_svc.upsert_setting(
        key, body.value, group=body.group, label=body.label
    )


@router.get("/research/default-window")
async def api_default_research_window(
    start: str | None = None,
    end: str | None = None,
    lookback_years: int = DEFAULT_LOOKBACK_YEARS,
) -> dict[str, Any]:
    """Resolve call-level research window (no .env; trading calendar defaults)."""
    if start is None and end is None:
        s, e = default_research_window(lookback_years=lookback_years)
    else:
        s, e = resolve_research_window(start, end, lookback_years=lookback_years)
    start_iso, end_iso = window_to_iso(s, e)
    return {
        "start": start_iso,
        "end": end_iso,
        "lookback_years": lookback_years,
        "source": "trading_calendar" if start is None and end is None else "params",
    }
