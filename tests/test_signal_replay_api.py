"""Signal replay API date validation."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient


class TestSignalReplayApiDates(unittest.IsolatedAsyncioTestCase):
    async def _client(self) -> AsyncClient:
        from server.main import app

        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    async def test_end_before_start_returns_readable_422(self) -> None:
        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            with patch(
                                "server.api.research._latest_stock_trade_date",
                                new=AsyncMock(return_value=date(2026, 7, 29)),
                            ):
                                resp = await client.post(
                                    "/api/research/signal-replay",
                                    json={
                                        "start": "2026-07-29",
                                        "end": "2026-07-01",
                                    },
                                )
        self.assertEqual(resp.status_code, 422)
        self.assertIn("结束日期不能早于起始日期", resp.json()["detail"])

    async def test_bad_date_format_returns_422(self) -> None:
        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            resp = await client.post(
                                "/api/research/signal-replay",
                                json={"start": "not-a-date", "end": "2026-07-01"},
                            )
        self.assertEqual(resp.status_code, 422)
        self.assertIn("start 格式错误", resp.json()["detail"])

    async def test_end_after_latest_trade_day_returns_422(self) -> None:
        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            with patch(
                                "server.api.research._latest_stock_trade_date",
                                new=AsyncMock(return_value=date(2026, 7, 24)),
                            ):
                                resp = await client.post(
                                    "/api/research/signal-replay",
                                    json={
                                        "start": "2026-04-01",
                                        "end": "2026-07-29",
                                    },
                                )
        self.assertEqual(resp.status_code, 422)
        self.assertIn("不能晚于最近交易日", resp.json()["detail"])

    async def test_valid_range_starts_run(self) -> None:
        async with await self._client() as client:
            with patch("server.main.verify_dependencies_or_raise", new=AsyncMock()):
                with patch("server.main.init_all_storage", new=AsyncMock()):
                    with patch("server.main.start_scheduler", new=AsyncMock()):
                        with patch(
                            "server.trading.replay_process.mark_interrupted_runs",
                            new=AsyncMock(return_value=0),
                        ):
                            with patch(
                                "server.api.research._latest_stock_trade_date",
                                new=AsyncMock(return_value=date(2026, 7, 29)),
                            ):
                                with patch(
                                    "server.trading.replay_process.can_start_replay",
                                    new=AsyncMock(return_value=True),
                                ):
                                    with patch(
                                        "server.trading.replay_process.spawn_replay",
                                    ) as spawn:
                                        with patch(
                                            "server.trading.signal_replay.create_run_record",
                                            new=AsyncMock(),
                                        ):
                                            resp = await client.post(
                                                "/api/research/signal-replay",
                                                json={
                                                    "start": "2026-04-01",
                                                    "end": "2026-07-29",
                                                },
                                            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get("run_id"))
        spawn.assert_called_once()


if __name__ == "__main__":
    unittest.main()
