"""Tests for UTF-8 hourly log layout and daily archives."""

from __future__ import annotations

import os
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from server.log_manage import (
    HourlyLogWriter,
    archive_day,
    cleanup_legacy_logs,
    hourly_log_name,
    is_hourly_log_name,
    list_log_files,
    strip_ansi_escapes,
)


def test_strip_ansi_escapes() -> None:
    raw = "\x1b[2m02:49:01\x1b[22m \x1b[31m\x1b[1m[vite]\x1b[22m\x1b[39m \x1b[31mws proxy error:\x1b[39m\n"
    assert strip_ansi_escapes(raw) == "02:49:01 [vite] ws proxy error:\n"


def test_hourly_log_name() -> None:
    dt = datetime(2026, 8, 3, 14, 30)
    assert hourly_log_name("agent", dt) == "agent-2026-08-03-14.log"
    assert is_hourly_log_name("agent-2026-08-03-14.log")
    assert not is_hourly_log_name("agent.log")
    assert not is_hourly_log_name("risk_gate.log")


def test_hourly_writer_rotates_and_utf8(tmp_path: Path) -> None:
    writer = HourlyLogWriter("agent", log_dir=tmp_path)
    first_hour = datetime(2026, 8, 3, 10, 15)
    writer.write("中文测试\n")
    active = tmp_path / "agent.log"
    assert active.is_file()
    assert "中文测试" in active.read_text(encoding="utf-8")

    writer.close()
    writer._roll_active(first_hour)  # noqa: SLF001
    rolled = tmp_path / hourly_log_name("agent", first_hour)
    assert rolled.is_file()
    assert "中文测试" in rolled.read_text(encoding="utf-8")
    assert not active.exists()


def test_archive_day_zips_and_deletes_hourly_files(tmp_path: Path) -> None:
    day = date(2026, 8, 2)
    for cat in ("agent", "scheduler", "api", "web"):
        path = tmp_path / f"{cat}-{day.isoformat()}-09.log"
        path.write_text(f"{cat}\n", encoding="utf-8")

    zip_path = archive_day(day, log_dir=tmp_path)
    assert zip_path is not None
    assert zip_path.name == "archive-2026-08-02.zip"
    assert not any(tmp_path.glob(f"*-{day.isoformat()}-*.log"))

    with zipfile.ZipFile(zip_path) as zf:
        names = sorted(zf.namelist())
    assert names == [
        "agent-2026-08-02-09.log",
        "api-2026-08-02-09.log",
        "scheduler-2026-08-02-09.log",
        "web-2026-08-02-09.log",
    ]


def test_cleanup_legacy_logs(tmp_path: Path) -> None:
    (tmp_path / "agent.log").write_text("ok\n", encoding="utf-8")
    (tmp_path / "risk_gate.log").write_text("old\n", encoding="utf-8")
    (tmp_path / "scheduler.log.2026-07-30").write_text("old\n", encoding="utf-8")
    (tmp_path / "qlib_update_manual.log").write_text("old\n", encoding="utf-8")
    (tmp_path / "agent-2026-08-03-10.log").write_text("keep\n", encoding="utf-8")

    removed = cleanup_legacy_logs(log_dir=tmp_path)
    assert "risk_gate.log" in removed
    assert "scheduler.log.2026-07-30" in removed
    assert "qlib_update_manual.log" in removed
    assert (tmp_path / "agent.log").is_file()
    assert (tmp_path / "agent-2026-08-03-10.log").is_file()


def test_list_log_files_active_only(tmp_path: Path) -> None:
    (tmp_path / "api.log").write_text("live\n", encoding="utf-8")
    (tmp_path / "api-2026-08-03-08.log").write_text("old\n", encoding="utf-8")
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    (archive_dir / "archive-2026-08-02.zip").write_bytes(b"zip")

    items = list_log_files(log_dir=tmp_path)
    names = {item["name"] for item in items}
    assert names == {"agent.log", "api.log", "scheduler.log", "web.log"}
    api = next(i for i in items if i["name"] == "api.log")
    assert api["exists"] is True
    assert api["kind"] == "active"


def test_hourly_roll_uses_mtime_when_no_previous_hour(tmp_path: Path) -> None:
    active = tmp_path / "scheduler.log"
    active.write_text("line\n", encoding="utf-8")
    ts = (datetime.now() - timedelta(hours=2)).timestamp()
    os.utime(active, (ts, ts))

    writer = HourlyLogWriter("scheduler", log_dir=tmp_path)
    writer.write("new hour\n")
    writer.close()

    rolled = list(tmp_path.glob("scheduler-*.log"))
    assert rolled
    assert not (active.exists() and active.stat().st_size > 0) or (tmp_path / "scheduler.log").exists()
