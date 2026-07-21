"""Report / document upload parser → ingest."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from server.knowledge.ingest import enqueue_ingest, process_ingest_job


def parse_bytes(filename: str, data: bytes) -> str:
    name = filename.lower()
    if name.endswith((".md", ".txt", ".csv")):
        return data.decode("utf-8", errors="ignore")
    if name.endswith(".pdf"):
        try:
            from pypdf import PdfReader
            import io

            reader = PdfReader(io.BytesIO(data))
            parts = []
            for page in reader.pages[:40]:
                parts.append(page.extract_text() or "")
            text = "\n".join(parts).strip()
            if text:
                return text
        except Exception:  # noqa: BLE001
            pass
        return f"[PDF 解析受限] 文件 {filename}，请改用 md/txt 或检查 pypdf。"
    return data.decode("utf-8", errors="ignore")


async def ingest_upload(
    filename: str,
    data: bytes,
    *,
    symbols: list[str] | None = None,
) -> dict[str, Any]:
    body = parse_bytes(filename, data)
    title = Path(filename).name
    now = datetime.now(timezone.utc)
    source = f"report:upload:{title}:{now.isoformat()}"
    jid = await enqueue_ingest(
        "report",
        {
            "title": title,
            "body": body,
            "source": source,
            "data_asof": now.isoformat(),
            "symbols": symbols or [],
            "meta": {"filename": title, "bytes": len(data)},
        },
    )
    return await process_ingest_job(jid)
