"""M1 acceptance helpers — run without binding the CLI HTTP server."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

# Demo tools required for agent_loop acceptance (query_quote / probe_echo)
os.environ["ALPHAFLOW_DEMO_TOOLS"] = "true"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.config import reload_settings  # noqa: E402
from server.core.agent_loop import LoopDetector, run_agent_loop  # noqa: E402
from server.core.stream import EventType  # noqa: E402


async def run_once(*, message: str, force_loop: bool) -> int:
    reload_settings()
    types: list[str] = []
    tokens = 0
    stage_reason = None

    def _out(s: str, end: str = "\n") -> None:
        try:
            print(s, end=end, flush=True)
        except UnicodeEncodeError:
            sys.stdout.buffer.write((s + end).encode("utf-8", errors="replace"))
            sys.stdout.buffer.flush()

    async for ev in run_agent_loop(message, force_loop=force_loop):
        types.append(ev.type.value)
        if ev.type == EventType.TOKEN:
            tokens += 1
            text = ev.payload.get("text", "")
            _out(text, end="")
        elif ev.type == EventType.PLAN:
            _out(f"\n[plan] {json.dumps(ev.payload, ensure_ascii=False)}")
        elif ev.type == EventType.TOOL_CALL:
            _out(f"\n[tool_call] {ev.payload.get('name')} {ev.payload.get('arguments')}")
        elif ev.type == EventType.TOOL_RESULT:
            _out(f"\n[tool_result] {ev.payload.get('summary')}")
        elif ev.type == EventType.STAGE_CONCLUSION:
            stage_reason = ev.payload.get("reason")
            _out(f"\n[stage_conclusion] reason={stage_reason}")
        elif ev.type == EventType.DONE:
            _out(f"\n[done] {ev.payload}")
        elif ev.type == EventType.ERROR:
            _out(f"\n[error] {ev.payload}")
            return 2

    _out("\n--- event sequence ---")
    _out(" -> ".join(types))
    _out(f"token_events={tokens}")

    if force_loop:
        if EventType.STAGE_CONCLUSION.value not in types:
            _out("FAIL: expected stage_conclusion")
            return 1
        if stage_reason != "loop_detected":
            _out(f"FAIL: expected loop_detected, got {stage_reason}")
            return 1
        _out("PASS: loop detection")
        return 0

    needed = {
        EventType.SESSION_START.value,
        EventType.PLAN.value,
        EventType.TOOL_CALL.value,
        EventType.TOOL_RESULT.value,
        EventType.TOKEN.value,
        EventType.DONE.value,
    }
    missing = needed - set(types)
    if missing:
        _out(f"FAIL: missing events {missing}")
        return 1
    try:
        i_plan = types.index(EventType.PLAN.value)
        i_tool = types.index(EventType.TOOL_CALL.value)
        i_done = types.index(EventType.DONE.value)
    except ValueError:
        _out("FAIL: event order broken")
        return 1
    if not (i_plan < i_tool < i_done):
        _out("FAIL: expected plan → tool → done order")
        return 1
    if types[-1] != EventType.DONE.value:
        _out("FAIL: last event should be done")
        return 1
    _out("PASS: plan → tool → summarize streaming cycle")
    return 0


def test_loop_detector_unit() -> int:
    d = LoopDetector(threshold=2)
    assert d.observe("probe_echo", {"payload": "x"}) is False
    assert d.observe("probe_echo", {"payload": "x"}) is True
    d2 = LoopDetector(threshold=2)
    assert d2.observe("a", {"i": 1}) is False
    assert d2.observe("a", {"i": 2}) is False
    assert d2.observe("a", {"i": 2}) is True
    print("PASS: LoopDetector unit")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode",
        choices=["cycle", "loop", "unit"],
        help="cycle=full plan-tool-summary; loop=force_loop; unit=detector only",
    )
    parser.add_argument(
        "--message",
        default="请查询 600519 的演示行情并给出简要研究摘要（非荐股）",
    )
    args = parser.parse_args()
    if args.mode == "unit":
        raise SystemExit(test_loop_detector_unit())
    force = args.mode == "loop"
    raise SystemExit(asyncio.run(run_once(message=args.message, force_loop=force)))


if __name__ == "__main__":
    main()
