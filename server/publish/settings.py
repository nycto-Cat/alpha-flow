"""WeChat publish settings: web app_settings > .env > default (off)."""

from __future__ import annotations

import os
from typing import Any

from server.config import get_settings
from server.research.app_settings import get_setting, upsert_setting

KEY_PUBLISH_AUTO = "publish.auto_publish"
GROUP_PUBLISH = "publish"
LABEL_PUBLISH_AUTO = "自动发布股评"


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_auto_publish_set() -> bool | None:
    raw = os.environ.get("WECHAT_AUTO_PUBLISH")
    if raw is None:
        return None
    return _parse_bool(str(raw))


async def resolve_auto_publish(*, override: bool | None = None) -> tuple[bool, str]:
    """Return effective auto_publish and source tag (web|env|default)."""
    if override is not None:
        return bool(override), "override"

    row = await get_setting(KEY_PUBLISH_AUTO)
    if row and isinstance(row.get("value"), dict) and "auto_publish" in row["value"]:
        return bool(row["value"]["auto_publish"]), "web"

    env_val = _env_auto_publish_set()
    if env_val is not None:
        return env_val, "env"

    return False, "default"


async def get_publish_config() -> dict[str, Any]:
    auto, source = await resolve_auto_publish()
    env_val = _env_auto_publish_set()
    return {
        "auto_publish": auto,
        "auto_publish_source": source,
        "env_auto_publish": env_val,
        "web_configured": source == "web",
    }


async def save_auto_publish(enabled: bool) -> dict[str, Any]:
    saved = await upsert_setting(
        KEY_PUBLISH_AUTO,
        {"auto_publish": bool(enabled)},
        group=GROUP_PUBLISH,
        label=LABEL_PUBLISH_AUTO,
    )
    auto, source = await resolve_auto_publish()
    return {
        **saved,
        "auto_publish": auto,
        "auto_publish_source": source,
    }
