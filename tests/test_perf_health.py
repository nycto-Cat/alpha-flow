"""Performance governance: health probes and replay process helpers."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch


class TestHealthEndpoints(unittest.IsolatedAsyncioTestCase):
    async def test_health_liveness_no_db(self) -> None:
        from httpx import ASGITransport, AsyncClient

        from server.main import app

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            resp = await client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("time", body)

    async def test_health_db_select_one(self) -> None:
        from unittest.mock import MagicMock

        from httpx import ASGITransport, AsyncClient

        from server.main import app

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            with patch("server.storage.db.get_engine") as mock_engine:
                                conn = AsyncMock()
                                conn.execute = AsyncMock()
                                cm = MagicMock()
                                cm.__aenter__ = AsyncMock(return_value=conn)
                                cm.__aexit__ = AsyncMock(return_value=None)
                                engine = MagicMock()
                                engine.connect = MagicMock(return_value=cm)
                                mock_engine.return_value = engine
                                resp = await client.get("/api/health/db")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("latency_ms", body)


class TestReplayProcess(unittest.IsolatedAsyncioTestCase):
    async def test_can_start_replay_respects_max_workers(self) -> None:
        from server.trading import replay_process as rp

        with (
            patch.object(rp, "_active", {"a": object()}),
            patch.object(rp, "_reap_finished"),
            patch.object(rp, "count_db_running_replays", new=AsyncMock(return_value=0)),
            patch("server.config.get_settings") as gs,
        ):
            gs.return_value.replay_max_workers = 1
            self.assertFalse(await rp.can_start_replay())


if __name__ == "__main__":
    unittest.main()
