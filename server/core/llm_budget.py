"""LLM monthly budget — soft/hard thresholds and pause control."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from server.config import Settings, get_settings
from server.core.llm_cost import month_cost_total_yuan
from server.research.app_settings import get_setting, upsert_setting

logger = logging.getLogger(__name__)

KEY_BUDGET_STATE = "llm.budget.state"
PAUSE_REASON_HARD = "hard_limit"
PAUSE_REASON_MANUAL = "manual_resume_cleared"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _month_key(dt: datetime | None = None) -> tuple[int, int]:
    dt = dt or _now()
    return dt.year, dt.month


async def _load_state() -> dict[str, Any]:
    row = await get_setting(KEY_BUDGET_STATE)
    if not row:
        return {}
    return dict(row.get("value") or {})


async def _save_state(state: dict[str, Any]) -> None:
    await upsert_setting(
        KEY_BUDGET_STATE,
        state,
        group="system",
        label="LLM budget pause/resume state",
    )


async def on_cost_event_recorded(cost_yuan: float) -> None:
    settings = get_settings()
    year, month = _month_key()
    total = await month_cost_total_yuan(year=year, month=month)
    soft = float(settings.llm_monthly_budget_yuan)
    hard = float(settings.llm_monthly_hard_limit_yuan)
    alert_pct = int(settings.llm_budget_alert_pct)

    state = await _load_state()
    state_month = state.get("month")
    if state_month != f"{year}-{month:02d}":
        state = {"month": f"{year}-{month:02d}"}

    if total >= soft * (alert_pct / 100.0) and not state.get("soft_warn_logged"):
        logger.warning(
            "llm budget soft threshold reached total=%.4f soft=%.2f alert_pct=%s",
            total,
            soft,
            alert_pct,
        )
        state["soft_warn_logged"] = True

    if total >= soft and not state.get("soft_logged"):
        logger.warning("llm budget soft limit reached total=%.4f budget=%.2f", total, soft)
        state["soft_logged"] = True

    if total >= hard and not state.get("paused"):
        state["paused"] = True
        state["pause_reason"] = PAUSE_REASON_HARD
        state["paused_at"] = _now().isoformat()
        logger.warning("llm budget HARD limit reached total=%.4f hard=%.2f — LLM tasks paused", total, hard)

    state["last_total_yuan"] = total
    await _save_state(state)


async def is_llm_paused() -> bool:
    year, month = _month_key()
    state = await _load_state()
    if state.get("month") != f"{year}-{month:02d}":
        return False
    if state.get("manual_override"):
        return False
    return bool(state.get("paused"))


async def clear_manual_override_for_new_month() -> None:
    year, month = _month_key()
    state = await _load_state()
    if state.get("month") != f"{year}-{month:02d}":
        await _save_state({"month": f"{year}-{month:02d}"})


async def resume_llm_budget(*, operator: str = "ui") -> dict[str, Any]:
    year, month = _month_key()
    state = await _load_state()
    state["month"] = f"{year}-{month:02d}"
    state["paused"] = False
    state["manual_override"] = True
    state["resumed_at"] = _now().isoformat()
    state["resumed_by"] = operator
    await _save_state(state)
    logger.info("llm budget manual resume by %s", operator)
    return state


async def budget_snapshot(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    year, month = _month_key()
    total = await month_cost_total_yuan(year=year, month=month)
    soft = float(settings.llm_monthly_budget_yuan)
    hard = float(settings.llm_monthly_hard_limit_yuan)
    state = await _load_state()
    paused = await is_llm_paused()
    from server.core.llm_cost import cost_breakdown_month

    breakdown = await cost_breakdown_month(year=year, month=month)
    return {
        "month": f"{year}-{month:02d}",
        "total_yuan": round(total, 4),
        "soft_limit_yuan": soft,
        "hard_limit_yuan": hard,
        "alert_pct": int(settings.llm_budget_alert_pct),
        "paused": paused,
        "pause_reason": state.get("pause_reason"),
        "manual_override": bool(state.get("manual_override")),
        "pricing_note": "API 模型按 LLM_PRICE_<MODEL>=input:output（元/百万 token）；本地 vLLM 记 0",
        **breakdown,
    }


async def llm_budget_gate(context: str = "") -> bool:
    """Return True when LLM call is allowed."""
    if await is_llm_paused():
        logger.warning("llm budget paused — skip call context=%s", context)
        return False
    return True


async def llm_task_budget_skip(context: str = "") -> dict[str, Any] | None:
    """Return skip payload when LLM-scheduled work must not run (hard budget)."""
    if await is_llm_paused():
        logger.warning("llm task skipped paused_by_budget context=%s", context)
        return {
            "ok": True,
            "skipped": True,
            "reason": "paused_by_budget",
            "paused_by_budget": True,
        }
    return None
