"""Plan-then-execute agent loop with loop detection and iteration caps (plan §2.3)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal

from server.config import Settings, get_settings
from server.core import stream as se
from server.core.model_provider import (
    ModelProvider,
    ModelProviderError,
    assemble_tool_calls,
)
from server.core.stream import StreamEvent
from server.core.tools import (
    OPENAI_TOOL_SCHEMAS,
    canonical_tool_key,
    run_tool,
    summarize_for_llm,
)

MAX_PLAN_STEPS = 6
DEFAULT_ROLE = "agent"
DEFAULT_ROLE_NAME = "研究助手"

PLAN_SYSTEM = """你是 AlphaFlow 规划器。根据用户任务输出【仅 JSON】执行计划，不要输出其它文字。
格式：
{"steps":[{"id":1,"title":"简短标题","tool":"query_quote","arguments":{"symbol":"<用户问题中的股票代码>"}}]}
约束：
- 最多 6 步
- tool 只能是：query_quote | calc_simple_ma | probe_echo | null
- 金融研究辅助，禁止荐股/承诺收益措辞
- 若任务涉及股票，优先 query_quote，必要时再 calc_simple_ma
- 示例中的代码仅为格式演示，arguments.symbol 必须取用户问题中的实际标的；无明确标的时禁止虚构代码填充。
"""

SUMMARIZE_SYSTEM = """你是 AlphaFlow 研究助手。根据已执行工具的摘要汇总结论。
要求：
- 只依据工具摘要中的数字与事实，不要编造
- 标注来源与数据时间（若摘要中有）
- 定位为研究辅助，禁止荐股/稳赚等违规措辞
- 输出简洁中文
"""


@dataclass
class PlanStep:
    id: int
    title: str
    tool: str | None = None
    arguments: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "tool": self.tool,
            "arguments": self.arguments,
        }


@dataclass
class AgentPlan:
    steps: list[PlanStep]

    def to_dicts(self) -> list[dict[str, Any]]:
        return [s.to_dict() for s in self.steps]


class LoopDetector:
    """Same tool + same args twice in a row → trip (plan §2.3)."""

    def __init__(self, threshold: int = 2) -> None:
        self.threshold = threshold
        self._last_key: str | None = None
        self._streak = 0

    def observe(self, name: str, arguments: dict[str, Any]) -> bool:
        key = canonical_tool_key(name, arguments)
        if key == self._last_key:
            self._streak += 1
        else:
            self._last_key = key
            self._streak = 1
        return self._streak >= self.threshold


def _parse_plan(data: dict[str, Any], task: str = "") -> AgentPlan:
    raw_steps = data.get("steps") or []
    if not isinstance(raw_steps, list):
        raw_steps = []
    steps: list[PlanStep] = []
    for i, item in enumerate(raw_steps[:MAX_PLAN_STEPS], start=1):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("action") or f"步骤{i}")
        tool = item.get("tool")
        tool_name = str(tool).strip() if tool is not None else None
        if tool_name in ("", "null", "None", "none", "nil"):
            tool_name = None
        args = item.get("arguments") or item.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        steps.append(PlanStep(id=i, title=title, tool=tool_name, arguments=args))
    if not steps:
        try:
            from server.core.orchestrator import _extract_symbols

            syms = _extract_symbols(task)
        except Exception:  # noqa: BLE001
            syms = []
        if syms:
            steps = [
                PlanStep(
                    id=1,
                    title="查询相关行情并汇总",
                    tool="query_quote",
                    arguments={"symbol": syms[0]},
                )
            ]
        else:
            steps = [
                PlanStep(
                    id=1,
                    title="澄清分析标的",
                    tool=None,
                    arguments={},
                )
            ]
    return AgentPlan(steps=steps)


async def build_plan(provider: ModelProvider, task: str) -> AgentPlan:
    data = await provider.complete_json(
        [
            {"role": "system", "content": PLAN_SYSTEM},
            {"role": "user", "content": task},
        ],
        temperature=0.0,
        max_tokens=4096,
    )
    return _parse_plan(data, task)


async def run_agent_loop(
    task: str,
    *,
    session_id: str | None = None,
    role: str = DEFAULT_ROLE,
    role_name: str = DEFAULT_ROLE_NAME,
    settings: Settings | None = None,
    provider: ModelProvider | None = None,
    abort_event: asyncio.Event | None = None,
    force_loop: bool = False,
) -> AsyncIterator[StreamEvent]:
    """Yield stream events for one plan → tools → summarize cycle."""
    settings = settings or get_settings()
    provider = provider or ModelProvider(settings)
    sid = session_id or se.new_session_id()
    abort_event = abort_event or asyncio.Event()
    detector = LoopDetector(threshold=2)
    tool_trace: list[dict[str, Any]] = []
    completed_steps: list[dict[str, Any]] = []
    tool_summaries: list[str] = []
    iterations = 0

    yield se.session_start(sid, task=task, role=role)
    yield se.role_start(sid, role, role_name=role_name)

    try:
        yield se.token_event(sid, role, "正在生成执行计划…\n", phase="plan")
        if abort_event.is_set():
            async for ev in _conclude(
                sid, role, "aborted", iterations, tool_trace, completed_steps, tool_summaries
            ):
                yield ev
            return

        plan = await build_plan(provider, task)
        yield se.plan_event(sid, plan.to_dicts())

        steps_to_run = list(plan.steps)
        if force_loop:
            # Always append two identical trailing calls so the detector trips
            # regardless of whether the plan already contained duplicates.
            steps_to_run.append(
                PlanStep(
                    id=998,
                    title="环检探针",
                    tool="probe_echo",
                    arguments={"payload": "force-loop"},
                )
            )
            steps_to_run.append(
                PlanStep(
                    id=999,
                    title="环检探针（重复）",
                    tool="probe_echo",
                    arguments={"payload": "force-loop"},
                )
            )

        for step in steps_to_run:
            if abort_event.is_set():
                async for ev in _conclude(
                    sid, role, "aborted", iterations, tool_trace, completed_steps, tool_summaries
                ):
                    yield ev
                return

            iterations += 1
            if iterations > settings.max_iterations:
                async for ev in _conclude(
                    sid,
                    role,
                    "max_iterations",
                    iterations - 1,
                    tool_trace,
                    completed_steps,
                    tool_summaries,
                ):
                    yield ev
                return

            if not step.tool:
                completed_steps.append(step.to_dict())
                continue

            if detector.observe(step.tool, step.arguments):
                async for ev in _conclude(
                    sid,
                    role,
                    "loop_detected",
                    iterations,
                    tool_trace,
                    completed_steps,
                    tool_summaries,
                    extra=(
                        f"检测到循环：工具 `{step.tool}` 以相同参数连续调用 "
                        f"{detector.threshold} 次，已中止并返回阶段性结论。"
                    ),
                ):
                    yield ev
                return

            call_id = f"plan-{step.id}-{iterations}"
            yield se.tool_call_event(
                sid,
                role=role,
                call_id=call_id,
                name=step.tool,
                arguments=step.arguments,
            )
            result = await asyncio.to_thread(run_tool, step.tool, step.arguments, role_id=role)
            llm_summary = summarize_for_llm(result)
            tool_summaries.append(llm_summary)
            tool_trace.append(
                {
                    "call_id": call_id,
                    "name": step.tool,
                    "arguments": step.arguments,
                    "summary": result.summary,
                    "source": result.source,
                    "data_asof": result.data_asof.isoformat(),
                }
            )
            yield se.tool_result_event(
                sid,
                role=role,
                call_id=call_id,
                name=step.tool,
                summary=result.summary,
                source=result.source,
                data_asof=result.data_asof.isoformat(),
            )
            completed_steps.append(step.to_dict())

        # ---- Summarize (streaming); optional extra tool rounds ----
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SUMMARIZE_SYSTEM},
            {
                "role": "user",
                "content": (
                    f"用户任务：{task}\n\n"
                    f"执行计划：{json.dumps(plan.to_dicts(), ensure_ascii=False)}\n\n"
                    f"工具摘要：\n"
                    + "\n---\n".join(tool_summaries or ["（无工具结果）"])
                    + "\n\n请直接汇总结论。不要重复调用已执行过的相同工具与相同参数。"
                ),
            },
        ]

        hit_max = False
        while iterations < settings.max_iterations:
            if abort_event.is_set():
                async for ev in _conclude(
                    sid, role, "aborted", iterations, tool_trace, completed_steps, tool_summaries
                ):
                    yield ev
                return

            iterations += 1
            pending_fragments: list = []
            try:
                stream = provider.stream_chat(
                    messages,
                    tools=OPENAI_TOOL_SCHEMAS,
                    temperature=0.2,
                    max_tokens=1024,
                )
                async for chunk in stream:
                    if abort_event.is_set():
                        async for ev in _conclude(
                            sid,
                            role,
                            "aborted",
                            iterations,
                            tool_trace,
                            completed_steps,
                            tool_summaries,
                        ):
                            yield ev
                        return
                    if chunk.text:
                        yield se.token_event(sid, role, chunk.text, phase="answer")
                    if chunk.tool_calls:
                        pending_fragments.extend(chunk.tool_calls)
            except ModelProviderError:
                # Some OpenAI-compatible backends reject tools — fall back to text summary.
                pending_fragments = []
                async for chunk in provider.stream_chat(
                    messages,
                    tools=None,
                    temperature=0.2,
                    max_tokens=1024,
                ):
                    if abort_event.is_set():
                        async for ev in _conclude(
                            sid,
                            role,
                            "aborted",
                            iterations,
                            tool_trace,
                            completed_steps,
                            tool_summaries,
                        ):
                            yield ev
                        return
                    if chunk.text:
                        yield se.token_event(sid, role, chunk.text, phase="answer")

            tool_calls = assemble_tool_calls(pending_fragments)
            if not tool_calls:
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": tc.call_id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                            },
                        }
                        for tc in tool_calls
                    ],
                }
            )

            for tc in tool_calls:
                if detector.observe(tc.name, tc.arguments):
                    async for ev in _conclude(
                        sid,
                        role,
                        "loop_detected",
                        iterations,
                        tool_trace,
                        completed_steps,
                        tool_summaries,
                        extra=(
                            f"检测到循环：工具 `{tc.name}` 以相同参数连续调用 "
                            f"{detector.threshold} 次，已中止并返回阶段性结论。"
                        ),
                    ):
                        yield ev
                    return

                yield se.tool_call_event(
                    sid,
                    role=role,
                    call_id=tc.call_id,
                    name=tc.name,
                    arguments=tc.arguments,
                )
                result = await asyncio.to_thread(run_tool, tc.name, tc.arguments, role_id=role)
                llm_summary = summarize_for_llm(result)
                tool_summaries.append(llm_summary)
                tool_trace.append(
                    {
                        "call_id": tc.call_id,
                        "name": tc.name,
                        "arguments": tc.arguments,
                        "summary": result.summary,
                        "source": result.source,
                        "data_asof": result.data_asof.isoformat(),
                    }
                )
                yield se.tool_result_event(
                    sid,
                    role=role,
                    call_id=tc.call_id,
                    name=tc.name,
                    summary=result.summary,
                    source=result.source,
                    data_asof=result.data_asof.isoformat(),
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.call_id,
                        "content": llm_summary,
                    }
                )
        else:
            hit_max = True

        if hit_max:
            async for ev in _conclude(
                sid,
                role,
                "max_iterations",
                iterations,
                tool_trace,
                completed_steps,
                tool_summaries,
            ):
                yield ev
            return

        yield se.risk_gate_event(sid, decision="pass", reason="M1 stub — full gate in M3")
        yield se.role_end(sid, role)
        demo_data = bool(tool_trace) and all(
            str(t.get("source") or "").startswith("alphaflow.demo.") for t in tool_trace
        )
        yield se.done_event(sid, status="ok", meta={"demo_data": demo_data})

    except ModelProviderError as exc:
        yield se.error_event(sid, str(exc), code="llm_error")
        yield se.role_end(sid, role)
        yield se.done_event(sid, status="error")
    except Exception as exc:  # noqa: BLE001
        yield se.error_event(sid, f"Agent loop failed: {exc}", code="agent_error")
        yield se.role_end(sid, role)
        yield se.done_event(sid, status="error")


async def _conclude(
    sid: str,
    role: str,
    reason: Literal["loop_detected", "max_iterations", "aborted"],
    iterations: int,
    tool_trace: list[dict[str, Any]],
    completed_steps: list[dict[str, Any]],
    tool_summaries: list[str],
    extra: str = "",
) -> AsyncIterator[StreamEvent]:
    defaults = {
        "loop_detected": "循环调用已拦截，以下为已完成步骤的阶段性结论。",
        "max_iterations": "已达迭代上限（ALPHAFLOW_MAX_ITERATIONS），返回阶段性结论。",
        "aborted": "用户中断生成，保留已产出内容。",
    }
    partial = extra or defaults[reason]
    if tool_summaries:
        partial = f"{partial}\n\n已收集摘要：\n" + "\n".join(f"- {s}" for s in tool_summaries[-5:])

    for piece in _chunk_text(partial, size=12):
        yield se.token_event(sid, role, piece, phase="stage_conclusion")

    yield se.stage_conclusion(
        sid,
        reason=reason,
        iterations=iterations,
        partial_summary=partial,
        tool_trace=tool_trace,
        completed_steps=completed_steps,
    )
    yield se.risk_gate_event(sid, decision="pass", reason="stage stop — gate skipped")
    yield se.role_end(sid, role)
    yield se.done_event(sid, status=reason)


def _chunk_text(text: str, size: int = 16) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [text]
