"""Unified structured LLM JSON helper — sole approved path for schema-bound LLM outputs."""

from __future__ import annotations

import json
import logging
from typing import Any, TypeVar

from pydantic import BaseModel, RootModel, ValidationError

from server.config import Settings, get_settings
from server.core.llm_cost import (
    CostEventInput,
    compute_cost_yuan,
    parse_context_labels,
    provider_label,
    record_cost_event,
)
from server.core.llm_json_parse import decode_json_payload, supports_guided_json
from server.core.model_provider import CompletionMetrics, ModelProvider, ModelProviderError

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


async def _emit_cost_event(
    *,
    metrics: CompletionMetrics,
    status: str,
    context: str,
    settings: Settings,
    agent: str | None,
    task_type: str | None,
    run_id: str | None,
    attempt: int,
) -> None:
    agent_label, task_label = parse_context_labels(context, agent=agent, task_type=task_type)
    prov = provider_label(settings)
    cost = compute_cost_yuan(
        model=settings.llm_model,
        provider=prov,
        input_tokens=metrics.input_tokens,
        output_tokens=metrics.output_tokens,
        settings=settings,
    )
    meta: dict[str, Any] = {"context": context, "attempt": attempt + 1}
    if metrics.estimated:
        meta["token_estimate"] = "chars/4"
    await record_cost_event(
        CostEventInput(
            agent=agent_label,
            task_type=task_label,
            run_id=run_id,
            model=settings.llm_model,
            provider=prov,
            input_tokens=metrics.input_tokens,
            output_tokens=metrics.output_tokens,
            cached_tokens=metrics.cached_tokens,
            estimated=metrics.estimated,
            cost_yuan=cost,
            latency_ms=metrics.latency_ms,
            status=status,
            meta=meta,
        )
    )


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
    run_id: str | None = None,
    agent: str | None = None,
    task_type: str | None = None,
) -> T | None:
    """
    Structured LLM call with Pydantic validation.

    - Prefers guided JSON (local vLLM) or response_format=json_object (API models)
    - Falls back to strict prompt + decode_json_payload + Pydantic
    - On failure retries up to ``retries`` times, then returns None + WARNING log
    - Every attempt (incl. retries) writes one llm_cost_events row (fail-open)
    """
    from server.core.llm_budget import llm_budget_gate

    settings = settings or get_settings()
    if not await llm_budget_gate(context):
        return None

    mp = provider or ModelProvider(settings)
    schema = _schema_type(schema)
    messages = _messages_from_prompt(prompt, schema)
    attempts = max(0, int(retries)) + 1
    last_raw = ""
    last_reason = ""

    for attempt in range(attempts):
        metrics: CompletionMetrics | None = None
        try:
            metrics = await mp.complete_structured_text(
                messages,
                json_schema=_schema_json_schema(schema),
                temperature=temperature,
                max_tokens=max_tokens,
            )
            last_raw = metrics.text
            payload = decode_json_payload(metrics.text)
            validated = _validate_payload(payload, schema)
            if metrics is not None:
                await _emit_cost_event(
                    metrics=metrics,
                    status="ok",
                    context=context,
                    settings=settings,
                    agent=agent,
                    task_type=task_type,
                    run_id=run_id,
                    attempt=attempt,
                )
            return validated  # type: ignore[return-value]
        except ModelProviderError as exc:
            last_reason = REASON_LLM_UNAVAILABLE
            if metrics is not None:
                await _emit_cost_event(
                    metrics=metrics,
                    status=REASON_LLM_UNAVAILABLE,
                    context=context,
                    settings=settings,
                    agent=agent,
                    task_type=task_type,
                    run_id=run_id,
                    attempt=attempt,
                )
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
            if metrics is not None:
                await _emit_cost_event(
                    metrics=metrics,
                    status=REASON_PARSE_ERROR,
                    context=context,
                    settings=settings,
                    agent=agent,
                    task_type=task_type,
                    run_id=run_id,
                    attempt=attempt,
                )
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
