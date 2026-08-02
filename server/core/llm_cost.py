"""LLM cost metering — pricing, token estimation, event persistence."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select

from server.config import Settings, get_settings
from server.core.llm_json_parse import supports_guided_json
from server.storage.db import get_session_factory
from server.storage.models import LlmCostEvent

logger = logging.getLogger(__name__)

_PRICE_KEY_RE = re.compile(r"^LLM_PRICE_(.+)$", re.IGNORECASE)


@dataclass
class CostEventInput:
    agent: str
    task_type: str
    model: str
    provider: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int | None
    estimated: bool
    cost_yuan: float
    latency_ms: int
    status: str
    run_id: str | None = None
    meta: dict[str, Any] | None = None


def provider_label(settings: Settings) -> str:
    return "local_vllm" if supports_guided_json(settings) else "api"


def parse_context_labels(
    context: str,
    *,
    agent: str | None = None,
    task_type: str | None = None,
) -> tuple[str, str]:
    if agent and task_type:
        return agent, task_type
    ctx = (context or "").strip()
    if ctx.startswith("factor_mining"):
        return "factor_mining", "mining"
    if ctx.startswith("auto_consult.expert."):
        role = ctx.split(".")[-1]
        return f"consult_{role}", "consult"
    if ctx == "auto_consult.risk_officer":
        return "risk_officer", "consult"
    if ctx.startswith("auto_trade"):
        return "strategy_manager", "consult"
    if ctx.startswith("replay"):
        if "exit" in ctx:
            return "replay_llm", "replay_exit"
        return "replay_llm", "replay_decision"
    return agent or ctx or "unknown", task_type or "other"


def estimate_tokens(messages: list[dict[str, Any]], output_text: str) -> tuple[int, int]:
    """Chars/4 heuristic when provider usage is unavailable."""
    prompt_chars = sum(len(str(m.get("content") or "")) for m in messages)
    out_chars = len(output_text or "")
    total = max(1, (prompt_chars + out_chars) // 4)
    out = max(0, out_chars // 4)
    inp = max(0, total - out)
    return inp, out


def _normalize_model_key(model: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", (model or "").strip())


def load_price_per_million(model: str) -> tuple[float, float] | None:
    """Return (input_yuan_per_m1, output_yuan_per_m1) from LLM_PRICE_<MODEL>=in:out."""
    key_tail = _normalize_model_key(model)
    for env_key, raw in os.environ.items():
        m = _PRICE_KEY_RE.match(env_key)
        if not m:
            continue
        if m.group(1).replace("-", "_").lower() != key_tail.replace("-", "_").lower():
            continue
        parts = str(raw or "").split(":")
        if len(parts) != 2:
            continue
        try:
            return float(parts[0]), float(parts[1])
        except ValueError:
            continue
    return None


def compute_cost_yuan(
    *,
    model: str,
    provider: str,
    input_tokens: int,
    output_tokens: int,
    settings: Settings | None = None,
) -> float:
    settings = settings or get_settings()
    if provider == "local_vllm":
        return 0.0
    prices = load_price_per_million(settings.llm_model if model == settings.llm_model else model)
    if not prices:
        prices = load_price_per_million(model)
    if not prices:
        return 0.0
    in_p, out_p = prices
    return round((input_tokens * in_p + output_tokens * out_p) / 1_000_000.0, 6)


async def record_cost_event(event: CostEventInput) -> None:
    """Persist one cost row; fail-open on DB errors."""
    try:
        factory = get_session_factory()
        async with factory() as db:
            db.add(
                LlmCostEvent(
                    id=uuid4().hex,
                    agent=event.agent,
                    task_type=event.task_type,
                    run_id=event.run_id,
                    model=event.model,
                    provider=event.provider,
                    input_tokens=int(event.input_tokens),
                    output_tokens=int(event.output_tokens),
                    cached_tokens=event.cached_tokens,
                    estimated=bool(event.estimated),
                    cost_yuan=float(event.cost_yuan),
                    latency_ms=int(event.latency_ms),
                    status=event.status,
                    meta=dict(event.meta or {}),
                )
            )
            await db.commit()
        from server.core.llm_budget import on_cost_event_recorded

        await on_cost_event_recorded(event.cost_yuan)
    except Exception as exc:  # noqa: BLE001
        logger.warning("llm cost event write failed (fail-open): %s", exc)


async def month_cost_total_yuan(*, year: int, month: int) -> float:
    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(
                select(func.coalesce(func.sum(LlmCostEvent.cost_yuan), 0.0)).where(
                    func.extract("year", LlmCostEvent.created_at) == year,
                    func.extract("month", LlmCostEvent.created_at) == month,
                )
            )
        ).scalar_one()
    return float(row or 0.0)


async def cost_breakdown_month(*, year: int, month: int) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        by_agent = (
            await db.execute(
                select(
                    LlmCostEvent.agent,
                    func.coalesce(func.sum(LlmCostEvent.cost_yuan), 0.0),
                    func.count(),
                )
                .where(
                    func.extract("year", LlmCostEvent.created_at) == year,
                    func.extract("month", LlmCostEvent.created_at) == month,
                )
                .group_by(LlmCostEvent.agent)
                .order_by(func.sum(LlmCostEvent.cost_yuan).desc())
            )
        ).all()
        by_task = (
            await db.execute(
                select(
                    LlmCostEvent.task_type,
                    func.coalesce(func.sum(LlmCostEvent.cost_yuan), 0.0),
                    func.count(),
                )
                .where(
                    func.extract("year", LlmCostEvent.created_at) == year,
                    func.extract("month", LlmCostEvent.created_at) == month,
                )
                .group_by(LlmCostEvent.task_type)
                .order_by(func.sum(LlmCostEvent.cost_yuan).desc())
            )
        ).all()
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        daily = (
            await db.execute(
                select(
                    func.date_trunc("day", LlmCostEvent.created_at).label("day"),
                    func.coalesce(func.sum(LlmCostEvent.cost_yuan), 0.0),
                )
                .where(LlmCostEvent.created_at >= cutoff)
                .group_by("day")
                .order_by("day")
            )
        ).all()
    return {
        "by_agent": [
            {"agent": a, "cost_yuan": float(c or 0), "calls": int(n or 0)} for a, c, n in by_agent
        ],
        "by_task_type": [
            {"task_type": t, "cost_yuan": float(c or 0), "calls": int(n or 0)} for t, c, n in by_task
        ],
        "daily_30d": [
            {"date": d.date().isoformat() if hasattr(d, "date") else str(d)[:10], "cost_yuan": float(c or 0)}
            for d, c in daily
        ],
    }
