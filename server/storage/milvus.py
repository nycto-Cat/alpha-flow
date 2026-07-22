"""Milvus client and collection bootstrap."""

from __future__ import annotations

import time
from typing import Any

from pymilvus import DataType, MilvusClient

from server.config import Settings

_client: MilvusClient | None = None

# Default embedding dim for bge-m3; overridable via ALPHAFLOW_MILVUS_DIM
DEFAULT_DIM = 1024


def get_milvus_client(settings: Settings | None = None) -> MilvusClient:
    global _client
    if _client is None:
        if settings is None:
            from server.config import get_settings

            settings = get_settings()
        if not settings.milvus_uri:
            raise RuntimeError("ALPHAFLOW_MILVUS_URI is not configured")
        kwargs: dict[str, Any] = {"uri": settings.milvus_uri, "timeout": 5}
        if settings.milvus_token:
            kwargs["token"] = settings.milvus_token
        _client = MilvusClient(**kwargs)
    return _client


def check_milvus(settings: Settings) -> tuple[bool, float | None, str | None]:
    """List collections as connectivity probe. Returns (ok, latency_ms, error)."""
    if not settings.milvus_uri:
        return False, None, "ALPHAFLOW_MILVUS_URI is empty or not set"
    started = time.perf_counter()
    try:
        kwargs: dict[str, Any] = {"uri": settings.milvus_uri, "timeout": 5}
        if settings.milvus_token:
            kwargs["token"] = settings.milvus_token
        client = MilvusClient(**kwargs)
        client.list_collections()
        latency_ms = (time.perf_counter() - started) * 1000
        return True, latency_ms, None
    except Exception as exc:  # noqa: BLE001
        hint = "ALPHAFLOW_MILVUS_URI"
        if settings.milvus_token:
            hint += " / ALPHAFLOW_MILVUS_TOKEN"
        return False, None, f"Milvus unreachable via {hint}: {exc}"


def ensure_collection(settings: Settings) -> None:
    """Create knowledge collection if missing (idempotent)."""
    client = get_milvus_client(settings)
    name = settings.milvus_collection
    if client.has_collection(collection_name=name):
        return

    dim = settings.milvus_dim or DEFAULT_DIM
    # Prefer explicit schema when available; fall back to dimension shortcut.
    try:
        schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=True)
        schema.add_field(field_name="id", datatype=DataType.VARCHAR, is_primary=True, max_length=64)
        schema.add_field(field_name="embedding", datatype=DataType.FLOAT_VECTOR, dim=dim)
        schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=65535)
        schema.add_field(field_name="source", datatype=DataType.VARCHAR, max_length=512)
        schema.add_field(field_name="data_asof", datatype=DataType.VARCHAR, max_length=64)
        schema.add_field(field_name="symbols", datatype=DataType.VARCHAR, max_length=1024)
        schema.add_field(field_name="meta_json", datatype=DataType.VARCHAR, max_length=65535)
        index_params = client.prepare_index_params()
        index_params.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")
        client.create_collection(
            collection_name=name,
            schema=schema,
            index_params=index_params,
        )
    except Exception:
        client.create_collection(
            collection_name=name,
            dimension=dim,
            metric_type="COSINE",
            primary_field_name="id",
            id_type="string",
            max_length=64,
            auto_id=False,
        )


def recreate_collection(settings: Settings) -> None:
    """Drop current collection and recreate empty schema (dev clean)."""
    client = get_milvus_client(settings)
    name = settings.milvus_collection
    if client.has_collection(collection_name=name):
        client.drop_collection(collection_name=name)
    ensure_collection(settings)


def init_milvus(settings: Settings) -> None:
    ensure_collection(settings)


def upsert_vectors(
    rows: list[dict[str, Any]],
    *,
    settings: Settings | None = None,
) -> None:
    """Upsert knowledge vectors. Each row needs id, embedding, text, source, data_asof, symbols, meta_json."""
    if not rows:
        return
    if settings is None:
        from server.config import get_settings

        settings = get_settings()
    client = get_milvus_client(settings)
    client.upsert(collection_name=settings.milvus_collection, data=rows)


def search_vectors(
    embedding: list[float],
    *,
    top_k: int = 8,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    if settings is None:
        from server.config import get_settings

        settings = get_settings()
    client = get_milvus_client(settings)
    results = client.search(
        collection_name=settings.milvus_collection,
        data=[embedding],
        limit=top_k,
        output_fields=["text", "source", "data_asof", "symbols", "meta_json", "id"],
    )
    hits: list[dict[str, Any]] = []
    if not results:
        return hits
    for hit in results[0]:
        entity = hit.get("entity") or hit
        hits.append(
            {
                "id": entity.get("id") or hit.get("id"),
                "score": float(hit.get("distance") if hit.get("distance") is not None else hit.get("score") or 0),
                "text": entity.get("text") or "",
                "source": entity.get("source") or "",
                "data_asof": entity.get("data_asof") or "",
                "symbols": entity.get("symbols") or "",
                "meta_json": entity.get("meta_json") or "{}",
            }
        )
    return hits


def delete_vectors(
    ids: list[str],
    *,
    settings: Settings | None = None,
) -> int:
    """Delete vectors by primary key id. Returns number requested (best-effort)."""
    if not ids:
        return 0
    if settings is None:
        from server.config import get_settings

        settings = get_settings()
    if not settings.milvus_uri:
        return 0
    try:
        client = get_milvus_client(settings)
        client.delete(collection_name=settings.milvus_collection, ids=list(ids))
        return len(ids)
    except Exception:  # noqa: BLE001
        return 0


def reset_milvus_client() -> None:
    global _client
    _client = None
