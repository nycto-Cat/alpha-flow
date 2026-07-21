"""HTTP API smoke for session list/detail after a persisted run."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from httpx import ASGITransport, AsyncClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.config import reload_settings
from server.main import app
from server.storage.db import get_engine
from server.storage.health import init_all_storage


async def main() -> int:
    settings = reload_settings()
    get_engine(settings)
    await init_all_storage(settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/api/sessions")
        if r.status_code != 200:
            print("FAIL list", r.status_code, r.text)
            return 1
        print("list_count", r.json().get("count"))

        c = await client.post("/api/sessions", json={"title": "新会话"})
        assert c.status_code == 200, c.text
        sid = c.json()["id"]

        run = await client.post(
            "/api/sessions/run",
            json={
                "message": "查询 600519 演示行情",
                "session_id": sid,
                "force_loop": True,
            },
            timeout=120.0,
        )
        if run.status_code != 200:
            print("FAIL run", run.status_code, run.text[:800])
            return 1

        detail = await client.get(f"/api/sessions/{sid}")
        assert detail.status_code == 200
        body = detail.json()
        msgs = body.get("messages") or []
        snap = await client.get(f"/api/sessions/{sid}/snapshot")
        assert snap.status_code == 200
        user_msgs = [m for m in msgs if m["role"] == "user"]
        if not user_msgs:
            print("FAIL: no user message persisted", body)
            return 1
        # reload list — history retained
        again = await client.get("/api/sessions")
        ids = {x["id"] for x in again.json()["items"]}
        if sid not in ids:
            print("FAIL: session missing after reload")
            return 1
        print(
            f"PASS: api session={sid} title={body.get('title')!r} "
            f"messages={len(msgs)} snapshot_ok"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
