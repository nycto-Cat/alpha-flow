"""Four-stage publish pipeline status (generate / connect / draft / publish)."""

from __future__ import annotations

import re
from typing import Any

STAGE_KEYS = ("generate", "connect", "draft", "publish")
STAGE_ORDER = STAGE_KEYS

GENERATE_STEPS = frozenset({"collect", "written", "validated", "illustrated", "styled", "pipeline"})
CONNECT_STEPS = frozenset({"connect"})
DRAFT_STEPS = frozenset(
    {
        "drafted",
        "find_editor",
        "paste_failed",
        "draft_not_saved",
        "save_draft_button",
        "session_expired",
        "playwright_missing",
        "exception",
    }
)
PUBLISH_STEPS = frozenset({"published", "publish_failed"})


def default_stages() -> dict[str, dict[str, str]]:
    return {key: {"state": "pending", "detail": ""} for key in STAGE_KEYS}


def _stage_entry(state: str, detail: str = "") -> dict[str, str]:
    return {"state": state, "detail": detail}


def error_step(error: str | None) -> str:
    if not error:
        return ""
    m = re.match(r"^\[([^\]]+)\]", error.strip())
    return m.group(1) if m else ""


def step_to_stage(step: str) -> str:
    if step in GENERATE_STEPS:
        return "generate"
    if step in CONNECT_STEPS:
        return "connect"
    if step in DRAFT_STEPS:
        return "draft"
    if step in PUBLISH_STEPS:
        return "publish"
    return "generate"


def strip_error_prefix(error: str | None) -> str:
    if not error:
        return ""
    return re.sub(r"^\[[^\]]+\]\s*", "", error.strip())


def derive_stages_from_run(
    *,
    status: str,
    error: str | None = None,
    draft_id: str | None = None,
) -> dict[str, dict[str, str]]:
    """Fallback mapping for historical runs without persisted stages JSON."""
    stages = default_stages()
    st = (status or "pending").strip()

    if st == "published":
        for key in STAGE_KEYS:
            stages[key] = _stage_entry("success")
        return stages

    if st == "drafted":
        for key in ("generate", "connect", "draft"):
            stages[key] = _stage_entry("success")
        draft_detail = f"draft_id={draft_id}" if draft_id else ""
        stages["draft"] = _stage_entry("success", draft_detail)
        stages["publish"] = _stage_entry("skipped", "自动发布已关闭，仅存草稿")
        return stages

    if st == "failed":
        failed_stage = step_to_stage(error_step(error))
        detail = strip_error_prefix(error)
        for key in STAGE_ORDER:
            if key == failed_stage:
                stages[key] = _stage_entry("failed", detail)
                break
            stages[key] = _stage_entry("success")
        return stages

    if st in ("pending", "written", "validated", "illustrated"):
        stages["generate"] = _stage_entry("running", st)
        return stages

    if st == "styled":
        stages["generate"] = _stage_entry("success")
        stages["connect"] = _stage_entry("running")
        return stages

    return stages


def resolve_stages(row: Any) -> dict[str, dict[str, str]]:
    raw = getattr(row, "stages", None)
    if isinstance(raw, dict) and raw:
        merged = default_stages()
        for key in STAGE_KEYS:
            entry = raw.get(key)
            if isinstance(entry, dict):
                merged[key] = {
                    "state": str(entry.get("state") or "pending"),
                    "detail": str(entry.get("detail") or ""),
                }
        return merged
    return derive_stages_from_run(
        status=str(getattr(row, "status", "") or ""),
        error=getattr(row, "error", None),
        draft_id=getattr(row, "draft_id", None),
    )
