"""OpenAI-compatible model provider — always streaming (plan §2.5 / M1)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from openai import APIConnectionError, APIStatusError, AsyncOpenAI, AuthenticationError

from server.config import Settings, get_settings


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

    async def complete_json(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = 4096,
    ) -> dict[str, Any]:
        text = await self.complete_text(
            messages, temperature=temperature, max_tokens=max_tokens, prefer_content=False
        )
        try:
            return _parse_json_object(text)
        except ModelProviderError:
            nudge = list(messages) + [
                {
                    "role": "user",
                    "content": (
                        "上一次没有得到可用 JSON。请只输出一个 JSON 对象："
                        '{"steps":[{"id":1,"title":"...","role":"data_analyst","tool":"query_quote","arguments":{"symbol":"<用户问题中的股票代码>"}}]}'
                        " — 不要 markdown，不要解释。"
                        "示例中的代码仅为格式演示，arguments.symbol 必须取用户问题中的实际标的；"
                        "无明确标的时禁止虚构代码填充。"
                        "资金流/选股（无明确个股代码）禁止先查单只默认股票："
                        "首选 capital_flow_rank / rank_by_composite / screen_stocks；"
                        "资金流入+因子上涨：capital_flow_rank(scope=stock,top_n=50) → "
                        "rank_by_composite(top_n=50,同日) → intersect_rankings；"
                        "禁止文本臆断交集；日期须对齐。"
                        "资金流向类问题禁止仅用 query_quote：行业/板块流入流出用 capital_flow_rank；"
                        "轮动/离场用 market_capital_trend + capital_rotation；"
                        "个股资金用 query_capital_flow；背离用 query_flow_divergence；须保留口径标注。"
                    ),
                }
            ]
            text = await self.complete_text(
                nudge, temperature=0.0, max_tokens=max_tokens, prefer_content=False
            )
            return _parse_json_object(text)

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
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < 0 or end <= start:
        raise ModelProviderError(f"Model did not return JSON object: {text[:200]}")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ModelProviderError(f"Invalid JSON from model: {exc}") from exc
    if not isinstance(data, dict):
        raise ModelProviderError("JSON root must be an object")
    return data
