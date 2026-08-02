"""JSON payload decoding for LLM structured outputs (no substring slice loads)."""

from __future__ import annotations

import json
from json import JSONDecoder
from typing import Any

from server.config import Settings


def _strip_markdown_fences(text: str) -> str:
    raw = (text or "").strip()
    if not raw.startswith("```"):
        return raw
    lines = raw.splitlines()
    if lines:
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    raw = "\n".join(lines).strip()
    if raw.lower().startswith("json"):
        raw = raw[4:].strip()
    return raw


def decode_json_payload(text: str) -> Any:
    """
    Parse JSON from model text without substring slice loads (raw[a:b]).

    Uses full-string json.loads first, then JSONDecoder.raw_decode at each
    object/array start — never find('{') + find('}') slicing.
    """
    cleaned = _strip_markdown_fences(text)
    if not cleaned:
        raise ValueError("empty response")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    decoder = JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch not in "{[":
            continue
        try:
            value, _end = decoder.raw_decode(cleaned, idx)
            return value
        except json.JSONDecodeError:
            continue
    raise ValueError("no valid JSON value in response")


def supports_guided_json(settings: Settings) -> bool:
    url = (settings.llm_base_url or "").lower()
    return any(x in url for x in ("127.0.0.1", "localhost", ":8000", ":8080"))
