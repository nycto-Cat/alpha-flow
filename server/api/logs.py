"""Log file listing + tail API (whitelist under data/logs)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from server.log_manage import (
    ARCHIVE_DIR,
    LOG_DIR,
    WHITELIST_LOG_FILES,
    is_archive_name,
    is_hourly_log_name,
    list_log_files,
    strip_ansi_escapes,
)
from server.logging_setup import setup_logging

router = APIRouter(prefix="/api/logs", tags=["logs"])


def _safe_log_path(filename: str) -> Path:
    name = Path(filename).as_posix()
    base_name = Path(name).name
    setup_logging()
    root = LOG_DIR.resolve()

    if name.startswith("archive/"):
        zip_name = base_name
        if not is_archive_name(zip_name):
            raise HTTPException(400, f"file not in whitelist: {name}")
        path = (ARCHIVE_DIR / zip_name).resolve()
        if not str(path).startswith(str(ARCHIVE_DIR.resolve())):
            raise HTTPException(400, "path traversal blocked")
        return path

    if base_name not in WHITELIST_LOG_FILES and not is_hourly_log_name(base_name):
        raise HTTPException(400, f"file not in whitelist: {base_name}")

    path = (LOG_DIR / base_name).resolve()
    if not str(path).startswith(str(root)):
        raise HTTPException(400, "path traversal blocked")
    return path


@router.get("/files")
async def api_log_files() -> dict[str, Any]:
    setup_logging()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return {"items": list_log_files(), "dir": str(LOG_DIR)}


@router.get("/tail")
async def api_log_tail(
    file: str = Query(..., description="Whitelisted log filename"),
    lines: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0, description="Byte offset to read from; 0 = from start for size calc"),
    from_end: bool = Query(True, description="If true, return last N lines (ignore offset for content)"),
) -> dict[str, Any]:
    if file.startswith("archive/"):
        raise HTTPException(400, "tail not supported for archive zip files")
    path = _safe_log_path(file)
    if not path.is_file():
        return {
            "file": path.name,
            "lines": [],
            "size": 0,
            "next_offset": 0,
            "truncated": False,
        }

    size = path.stat().st_size
    if from_end:
        text_lines = _tail_lines(path, lines)
        return {
            "file": path.name,
            "lines": text_lines,
            "size": size,
            "next_offset": size,
            "truncated": False,
        }

    with path.open("rb") as fh:
        fh.seek(min(offset, size))
        chunk = fh.read()
        next_off = fh.tell()
    text = chunk.decode("utf-8", errors="replace")
    out_lines = [strip_ansi_escapes(ln) for ln in text.splitlines()]
    if len(out_lines) > lines:
        out_lines = out_lines[-lines:]
        truncated = True
    else:
        truncated = False
    return {
        "file": path.name,
        "lines": out_lines,
        "size": size,
        "next_offset": next_off,
        "truncated": truncated,
    }


@router.get("/download")
async def api_log_download(file: str = Query(...)) -> FileResponse:
    path = _safe_log_path(file)
    if not path.is_file():
        raise HTTPException(404, "log file not found")
    media = (
        "application/zip"
        if path.suffix == ".zip"
        else "text/plain; charset=utf-8"
    )
    return FileResponse(path, filename=path.name, media_type=media)


def _tail_lines(path: Path, n: int) -> list[str]:
    """Read last n lines efficiently as UTF-8."""
    block = 8192
    data = b""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        pos = fh.tell()
        while pos > 0 and data.count(b"\n") <= n:
            read_size = min(block, pos)
            pos -= read_size
            fh.seek(pos)
            data = fh.read(read_size) + data
            if pos == 0:
                break
    text = data.decode("utf-8", errors="replace")
    lines = [strip_ansi_escapes(ln) for ln in text.splitlines()]
    return lines[-n:]
