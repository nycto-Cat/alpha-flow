"""OpenAI-compatible embeddings with deterministic local fallback."""

from __future__ import annotations

import hashlib
import logging
import math
import struct
from typing import Sequence

import httpx

from server.config import Settings, get_settings

logger = logging.getLogger(__name__)


def _local_embed(text: str, dim: int) -> list[float]:
    """Deterministic bag-of-hashes embedding (dev/fallback when embed API unavailable)."""
    vec = [0.0] * dim
    tokens = (text or "").lower().split()
    if not tokens:
        tokens = ["_empty_"]
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        for i in range(0, min(len(digest), 32), 4):
            idx = struct.unpack_from(">I", digest, i)[0] % dim
            sign = 1.0 if digest[i] % 2 == 0 else -1.0
            vec[idx] += sign
    # L2 normalize
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class EmbeddingProvider:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def dim(self) -> int:
        return self.settings.milvus_dim or 1024

    @property
    def base_url(self) -> str:
        return (self.settings.embed_base_url or self.settings.llm_base_url or "").rstrip("/")

    @property
    def api_key(self) -> str:
        return self.settings.embed_api_key or self.settings.llm_api_key or "EMPTY"

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            return await self._embed_api(list(texts))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Embed API unavailable (%s); using local deterministic vectors", exc)
            return [_local_embed(t, self.dim) for t in texts]

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]

    async def _embed_api(self, texts: list[str]) -> list[list[float]]:
        url = f"{self.base_url}/embeddings"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        payload = {"model": self.settings.embed_model, "input": texts}
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        items = data.get("data") or []
        # OpenAI returns sorted by index
        items = sorted(items, key=lambda x: int(x.get("index", 0)))
        vectors = [list(map(float, it["embedding"])) for it in items]
        if len(vectors) != len(texts):
            raise RuntimeError(f"embed count mismatch: got {len(vectors)} want {len(texts)}")
        # pad/truncate to configured dim
        dim = self.dim
        out: list[list[float]] = []
        for v in vectors:
            if len(v) == dim:
                out.append(v)
            elif len(v) > dim:
                out.append(v[:dim])
            else:
                out.append(v + [0.0] * (dim - len(v)))
        return out
