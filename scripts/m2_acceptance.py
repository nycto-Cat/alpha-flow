"""M2 acceptance: persist session, list, reload, continue."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.config import reload_settings
from server.core.stream import new_session_id
from server.services.sessions import (
    add_message,
    auto_title_for_session,
    ensure_session,
    get_session_detail,
    list_sessions,
)
from server.storage.db import get_engine, run_migrations


async def main() -> int:
    reload_settings()
    get_engine()
    await asyncio.to_thread(run_migrations)

    sid = new_session_id()
    await ensure_session(sid, title="新会话")
    msg = "请查询 600519 演示行情并给出研究摘要（非荐股）"
    await add_message(sid, role="user", content=msg)
    title = await auto_title_for_session(sid, msg)
    await add_message(
        sid,
        role="assistant",
        content="摘要：演示价位与均线接近，仅供研究参考。",
        agent_role="agent",
    )

    items = await list_sessions()
    found = next((x for x in items if x["id"] == sid), None)
    if not found:
        print("FAIL: session not in list")
        return 1
    detail = await get_session_detail(sid)
    assert detail is not None
    roles = [m["role"] for m in detail["messages"]]
    if "user" not in roles or "assistant" not in roles:
        print("FAIL: messages missing", roles)
        return 1

    # continue: append another user turn
    await add_message(sid, role="user", content="继续补充 MA 结论")
    detail2 = await get_session_detail(sid)
    assert detail2 is not None
    if len(detail2["messages"]) < 3:
        print("FAIL: continue did not append")
        return 1

    print(f"PASS: session={sid} title={title!r} messages={len(detail2['messages'])}")
    print(f"list_count={len(items)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
