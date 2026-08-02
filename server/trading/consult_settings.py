"""Expert consult config: .env defaults merged with trading.auto app_settings."""

from __future__ import annotations

from typing import Any

from server.config import get_settings


def clamp_consult_top_n(n: int) -> int:
    return max(3, min(10, int(n)))


async def resolve_consult_config(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge env (CONSULT_*) with trading.auto; env disable is a hard override."""
    from server.trading.auto_config import get_auto_config

    merged = dict(cfg if cfg is not None else await get_auto_config())
    settings = get_settings()
    env_enabled = bool(settings.consult_enabled)
    env_top_n = clamp_consult_top_n(settings.consult_top_n)

    ui_enabled = bool(merged.get("consult_enabled", True))
    top_n = clamp_consult_top_n(int(merged.get("consult_top_n", env_top_n)))

    enabled = env_enabled and ui_enabled
    skipped_reason: str | None = None
    if not env_enabled:
        skipped_reason = "env_disabled"
    elif not ui_enabled:
        skipped_reason = "ui_disabled"

    return {
        "consult_enabled": enabled,
        "consult_top_n": top_n,
        "env_consult_enabled": env_enabled,
        "env_consult_top_n": env_top_n,
        "ui_consult_enabled": ui_enabled,
        "ui_consult_top_n": top_n,
        "skipped": not enabled,
        "skipped_reason": skipped_reason,
    }


def disabled_consult_payload(*, top_n: int, skipped_reason: str | None) -> dict[str, Any]:
    return {
        "disabled": True,
        "skipped": True,
        "skipped_reason": skipped_reason,
        "experts": [],
        "by_symbol": {},
        "summaries": {},
        "top_n": top_n,
    }
