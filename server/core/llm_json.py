"""Unified structured LLM JSON helper — sole approved path for schema-bound LLM outputs."""

from __future__ import annotations

import json
import logging
from typing import Any, TypeVar

from pydantic import BaseModel, RootModel, ValidationError

from server.config import Settings, get_settings
from server.core.llm_json_parse import decode_json_payload, supports_guided_json
from server.core.model_provider import ModelProvider, ModelProviderError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Unified reason codes (M5)
REASON_PARSE_ERROR = "parse_error"
REASON_LLM_UNAVAILABLE = "llm_unavailable"
REASON_ACTION_RATIONALE_MISMATCH = "action_rationale_mismatch"

_RAW_TRUNC = 500


def _schema_type(schema: type[BaseModel] | type[RootModel]) -> type:
    return schema


def _validate_payload(payload: Any, schema: type[BaseModel] | type[RootModel]) -> BaseModel:
    if issubclass(schema, RootModel):
        return schema.model_validate(payload)
    if isinstance(payload, dict):
        return schema.model_validate(payload)
    raise ValueError(f"expected object for {schema.__name__}, got {type(payload).__name__}")


def _schema_json_schema(schema: type[BaseModel] | type[RootModel]) -> dict[str, Any]:
    return schema.model_json_schema()


def _strict_schema_prompt(schema: type[BaseModel] | type[RootModel]) -> str:
    schema_doc = json.dumps(_schema_json_schema(schema), ensure_ascii=False, indent=0)[:4000]
    return (
        "你必须只输出一个合法 JSON 值（不要 markdown、不要解释、不要前后缀文字）。"
        f"输出必须符合以下 JSON Schema：\n{schema_doc}"
    )


def _messages_from_prompt(
    prompt: str | list[dict[str, str]],
    schema: type[BaseModel] | type[RootModel],
) -> list[dict[str, str]]:
    strict = _strict_schema_prompt(schema)
    if isinstance(prompt, str):
        return [
            {"role": "system", "content": strict},
            {"role": "user", "content": prompt},
        ]
    msgs = list(prompt)
    if msgs and msgs[0].get("role") == "system":
        msgs[0] = {
            "role": "system",
            "content": str(msgs[0].get("content") or "") + "\n\n" + strict,
        }
    else:
        msgs.insert(0, {"role": "system", "content": strict})
    return msgs


async def llm_json(
    prompt: str | list[dict[str, str]],
    schema: type[T],
    *,
    retries: int = 1,
    context: str = "",
    temperature: float = 0.0,
    max_tokens: int = 4096,
    provider: ModelProvider | None = None,
    settings: Settings | None = None,
) -> T | None:
    """
    Structured LLM call with Pydantic validation.

    - Prefers guided JSON (local vLLM) or response_format=json_object (API models)
    - Falls back to strict prompt + decode_json_payload + Pydantic
    - On failure retries up to ``retries`` times, then returns None + WARNING log
    """
    settings = settings or get_settings()
    mp = provider or ModelProvider(settings)
    schema = _schema_type(schema)
    messages = _messages_from_prompt(prompt, schema)
    attempts = max(0, int(retries)) + 1
    last_raw = ""
    last_reason = ""

    for attempt in range(attempts):
        try:
            text = await mp.complete_structured_text(
                messages,
                json_schema=_schema_json_schema(schema),
                temperature=temperature,
                max_tokens=max_tokens,
            )
            last_raw = text
            payload = decode_json_payload(text)
            validated = _validate_payload(payload, schema)
            return validated  # type: ignore[return-value]
        except ModelProviderError as exc:
            last_reason = REASON_LLM_UNAVAILABLE
            logger.warning(
                "llm_json %s llm_unavailable attempt=%s/%s: %s",
                context or schema.__name__,
                attempt + 1,
                attempts,
                exc,
            )
            messages = messages + [
                {
                    "role": "user",
                    "content": f"调用失败（{exc}）。请重试，只输出符合 schema 的 JSON。",
                }
            ]
        except (ValidationError, ValueError, TypeError) as exc:
            last_reason = REASON_PARSE_ERROR
            logger.warning(
                "llm_json %s parse_error attempt=%s/%s: %s raw=%s",
                context or schema.__name__,
                attempt + 1,
                attempts,
                exc,
                (last_raw or "")[:_RAW_TRUNC],
            )
            messages = messages + [
                {
                    "role": "user",
                    "content": (
                        "上一次输出未通过 schema 校验。请只输出合法 JSON，"
                        f"错误：{exc}"
                    ),
                }
            ]

    logger.warning(
        "llm_json %s failed after %s attempts reason=%s raw=%s",
        context or schema.__name__,
        attempts,
        last_reason or REASON_PARSE_ERROR,
        (last_raw or "")[:_RAW_TRUNC],
    )
    return None


def root_model_items(model: RootModel) -> list[Any]:
    """Return list items from a RootModel list wrapper."""
    root = model.root
    return list(root) if isinstance(root, list) else [root]
