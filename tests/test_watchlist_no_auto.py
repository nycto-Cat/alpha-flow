"""Watchlist must not be auto-filled from session summarization."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class TestEpisodicDoesNotAutoWatchlist(unittest.IsolatedAsyncioTestCase):
    async def test_summarize_session_skips_upsert_watchlist(self) -> None:
        from server.memory import episodic

        sess = MagicMock()
        sess.title = "分析 300750"
        sess.summary = None
        msg = MagicMock()
        msg.role = "user"
        msg.agent_role = None
        msg.content = "分析一下 300750，ICIR=72.375309"

        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session_cm)
        session_cm.__aexit__ = AsyncMock(return_value=None)
        session_cm.get = AsyncMock(return_value=sess)
        result = MagicMock()
        result.scalars.return_value.all.return_value = [msg]
        session_cm.execute = AsyncMock(return_value=result)
        session_cm.add = MagicMock()
        session_cm.commit = AsyncMock()

        factory = MagicMock(return_value=session_cm)
        upsert = AsyncMock()

        with (
            patch("server.memory.episodic.get_session_factory", return_value=factory),
            patch("server.memory.episodic.get_settings") as gs,
            patch("server.memory.episodic.ModelProvider") as mp,
            patch("server.memory.episodic.EmbeddingProvider") as emb,
            patch("server.memory.episodic.upsert_vectors"),
            patch("server.memory.episodic.kg") as kg,
            patch("server.memory.episodic.working.touch_entities", new=AsyncMock()),
            patch("server.memory.episodic.working.upsert_watchlist", new=upsert),
            patch("server.knowledge.ingest.ingest_document", new=AsyncMock()),
        ):
            gs.return_value.memory_episodic = True
            mp.return_value.complete_json = AsyncMock(
                return_value={
                    "summary": "谈了 300750",
                    "symbols": ["300750", "375309"],
                    "viewpoints": [],
                    "todos": [],
                }
            )
            emb.return_value.embed_one = AsyncMock(return_value=[0.0] * 8)
            kg.extract_and_write_from_text = MagicMock()

            out = await episodic.summarize_session("sess-1")

        self.assertIsNotNone(out)
        upsert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
