"""OpenAI-compatible model provider — always streaming (plan §2.5 / M1)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from openai import APIConnectionError, APIStatusError, AsyncOpenAI, AuthenticationError

from server.config import Settings, get_settings
from server.core.llm_json_parse import decode_json_payload, supports_guided_json


class ModelProviderError(Exception):
    """Friendly model-layer failure (auth / connection / protocol)."""

    def __init__(self, message: str, *, env_hint: str | None = None) -> None:
        self.env_hint = env_hint
        super().__init__(message)


@dataclass
class ToolCallDelta:
    call_id: str
    name: str
    arguments_json: str


@dataclass
class ChatChunk:
    """One streaming unit from the model."""

    text: str | None = None
    tool_calls: list[ToolCallDelta] = field(default_factory=list)
    finish_reason: str | None = None
    reasoning: str | None = None


@dataclass
class AssembledToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class CompletionMetrics:
    text: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int | None
    estimated: bool
    latency_ms: int


class ModelProvider:
    """Thin AsyncOpenAI wrapper. All generations go through streaming APIs."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client = AsyncOpenAI(
            base_url=self.settings.llm_base_url,
            api_key=self.settings.llm_api_key or "EMPTY",
            timeout=120.0,
            max_retries=1,
        )

    @property
    def model(self) -> str:
        return self.settings.llm_model

    async def healthcheck(self) -> tuple[bool, str | None]:
        try:
            stream = await self._client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": "ping"}],
                max_tokens=4,
                stream=True,
            )
            async for _ in stream:
                break
            return True, None
        except Exception as exc:  # noqa: BLE001
            return False, self._friendly(exc)

    async def stream_chat(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AsyncIterator[ChatChunk]:
        """Yield token chunks; on tool_calls finish, yield one final chunk with full calls."""
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "stream": True,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        try:
            stream = await self._client.chat.completions.create(**kwargs)
            pending: dict[int, dict[str, str]] = {}
            finish: str | None = None
            async for raw in stream:
                if not raw.choices:
                    continue
                choice = raw.choices[0]
                delta = choice.delta
                text = getattr(delta, "content", None) or None
                reasoning = getattr(delta, "reasoning_content", None) or None
                if getattr(delta, "tool_calls", None):
                    for tc in delta.tool_calls:
                        idx = tc.index if tc.index is not None else 0
                        slot = pending.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            slot["name"] = tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["arguments"] += tc.function.arguments
                if choice.finish_reason:
                    finish = choice.finish_reason
                if text or reasoning:
                    yield ChatChunk(text=text, reasoning=reasoning)
            if pending:
                finals = [
                    ToolCallDelta(
                        call_id=slot["id"] or f"call-{idx}",
                        name=slot["name"],
                        arguments_json=slot["arguments"],
                    )
                    for idx, slot in sorted(pending.items())
                    if slot["name"]
                ]
                yield ChatChunk(tool_calls=finals, finish_reason=finish or "tool_calls")
            elif finish:
                yield ChatChunk(finish_reason=finish)
        except Exception as exc:  # noqa: BLE001
            raise ModelProviderError(self._friendly(exc), env_hint="ALPHAFLOW_LLM_BASE_URL") from exc

    async def complete_text(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        temperature: float = 0.2,
        max_tokens: int | None = 2048,
        prefer_content: bool = True,
    ) -> str:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        async for chunk in self.stream_chat(
            messages, temperature=temperature, max_tokens=max_tokens
        ):
            if chunk.text:
                content_parts.append(chunk.text)
            if chunk.reasoning:
                reasoning_parts.append(chunk.reasoning)
        content = "".join(content_parts).strip()
        reasoning = "".join(reasoning_parts).strip()
        if prefer_content and content:
            return content
        if content:
            return content
        return reasoning

    async def complete_structured_text(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = 4096,
    ) -> CompletionMetrics:
        """Completion with structured-output hints (guided JSON or json_object mode)."""
        import time

        from server.core.llm_cost import estimate_tokens

        t0 = time.perf_counter()
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "stream": True,
            "temperature": temperature,
            "stream_options": {"include_usage": True},
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if json_schema and supports_guided_json(self.settings):
            kwargs["extra_body"] = {"guided_json": json_schema}
        elif json_schema:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            stream = await self._client.chat.completions.create(**kwargs)
        except TypeError:
            kwargs.pop("stream_options", None)
            kwargs.pop("extra_body", None)
            if json_schema:
                kwargs["response_format"] = {"type": "json_object"}
            stream = await self._client.chat.completions.create(**kwargs)
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        input_tokens: int | None = None
        output_tokens: int | None = None
        cached_tokens: int | None = None
        async for raw in stream:
            usage = getattr(raw, "usage", None)
            if usage is not None:
                input_tokens = getattr(usage, "prompt_tokens", None) or input_tokens
                output_tokens = getattr(usage, "completion_tokens", None) or output_tokens
                details = getattr(usage, "prompt_tokens_details", None)
                if details is not None:
                    cached_tokens = getattr(details, "cached_tokens", None)
            if not raw.choices:
                continue
            delta = raw.choices[0].delta
            text = getattr(delta, "content", None) or None
            reasoning = getattr(delta, "reasoning_content", None) or None
            if text:
                content_parts.append(text)
            if reasoning:
                reasoning_parts.append(reasoning)
        content = "".join(content_parts).strip()
        reasoning = "".join(reasoning_parts).strip()
        text_out = content or reasoning
        latency_ms = int((time.perf_counter() - t0) * 1000)
        estimated = False
        if input_tokens is None or output_tokens is None:
            inp, out = estimate_tokens(list(messages), text_out)
            input_tokens = inp
            output_tokens = out
            estimated = True
        return CompletionMetrics(
            text=text_out,
            input_tokens=int(input_tokens or 0),
            output_tokens=int(output_tokens or 0),
            cached_tokens=cached_tokens,
            estimated=estimated,
            latency_ms=latency_ms,
        )

    async def complete_json(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = 4096,
    ) -> dict[str, Any]:
        """Deprecated: use server.core.llm_json.llm_json with a Pydantic schema."""
        import warnings

        warnings.warn(
            "ModelProvider.complete_json is deprecated; use llm_json() with Pydantic schema",
            DeprecationWarning,
            stacklevel=2,
        )
        text = await self.complete_text(
            messages, temperature=temperature, max_tokens=max_tokens, prefer_content=False
        )
        try:
            data = decode_json_payload(text)
        except ValueError as exc:
            raise ModelProviderError(str(exc)) from exc
        if not isinstance(data, dict):
            raise ModelProviderError("JSON root must be an object")
        return data

    def _friendly(self, exc: Exception) -> str:
        if isinstance(exc, AuthenticationError):
            return (
                "LLM authentication failed. Check ALPHAFLOW_LLM_API_KEY and "
                f"ALPHAFLOW_LLM_BASE_URL ({self.settings.llm_base_url})."
            )
        if isinstance(exc, APIConnectionError):
            return (
                "Cannot reach LLM endpoint. Check ALPHAFLOW_LLM_BASE_URL="
                f"{self.settings.llm_base_url} ({exc})"
            )
        if isinstance(exc, APIStatusError):
            return (
                f"LLM API error HTTP {exc.status_code}. "
                f"Model={self.settings.llm_model} via ALPHAFLOW_LLM_BASE_URL. {exc.message}"
            )
        return f"LLM call failed ({type(exc).__name__}): {exc}"


def assemble_tool_calls(chunks_tool_calls: list[ToolCallDelta]) -> list[AssembledToolCall]:
    by_id: dict[str, ToolCallDelta] = {}
    for tc in chunks_tool_calls:
        prev = by_id.get(tc.call_id)
        if prev is None or len(tc.arguments_json) >= len(prev.arguments_json):
            by_id[tc.call_id] = tc
    out: list[AssembledToolCall] = []
    for tc in by_id.values():
        if not tc.name:
            continue
        try:
            args = json.loads(tc.arguments_json or "{}")
            if not isinstance(args, dict):
                args = {"value": args}
        except json.JSONDecodeError:
            args = {"_raw": tc.arguments_json}
        out.append(AssembledToolCall(call_id=tc.call_id, name=tc.name, arguments=args))
    return out


def _parse_json_object(text: str) -> dict[str, Any]:
    """Deprecated legacy parser — do not use in new code; see llm_json.decode_json_payload."""
    import warnings

    warnings.warn(
        "_parse_json_object is deprecated; use server.core.llm_json.llm_json",
        DeprecationWarning,
        stacklevel=2,
    )
    try:
        data = decode_json_payload(text)
    except ValueError as exc:
        raise ModelProviderError(str(exc)) from exc
    if not isinstance(data, dict):
        raise ModelProviderError("JSON root must be an object")
    return data
