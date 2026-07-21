"""WebSocket smoke for /ws/session (no storage lifespan)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.api.sessions import router
from server.config import reload_settings


def main() -> int:
    reload_settings()
    app = FastAPI()
    app.include_router(router)
    types: list[str] = []
    with TestClient(app) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json(
                {
                    "type": "chat",
                    "message": "查询 600519 演示行情并简要汇总（非荐股）",
                    "force_loop": True,
                }
            )
            while True:
                data = ws.receive_json()
                types.append(data.get("type", "?"))
                if data.get("type") == "done":
                    break
                if data.get("type") == "error":
                    print("FAIL", data)
                    return 1
    print(" -> ".join(types))
    if "stage_conclusion" not in types or types[-1] != "done":
        print("FAIL: expected stage_conclusion … done over WS")
        return 1
    print("PASS: WS session streaming")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
