"""Log layout: 4 categories, UTF-8, hourly splits, daily zip archives."""

from __future__ import annotations

import logging
import re
import threading
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "data" / "logs"
ARCHIVE_DIR = LOG_DIR / "archive"

LOG_CATEGORIES = ("agent", "scheduler", "api", "web")

WHITELIST_LOG_FILES = frozenset(f"{cat}.log" for cat in LOG_CATEGORIES)

_HOURLY_NAME = re.compile(
    r"^(agent|scheduler|api|web)-(\d{4}-\d{2}-\d{2})-(\d{2})\.log$"
)
_ARCHIVE_NAME = re.compile(r"^archive-(\d{4}-\d{2}-\d{2}|legacy-\d{4}-\d{2}-\d{2})\.zip$")
_OLD_DAILY = re.compile(r"^(agent|scheduler|api|web|risk_gate)\.log\.\d{4}-\d{2}-\d{2}")
# CSI / OSC terminal colour and formatting (e.g. vite/npm stdout)
_ANSI_ESCAPE = re.compile(
    r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])"
)


def strip_ansi_escapes(text: str) -> str:
    """Remove ANSI colour/format codes so plain-text log viewers stay readable."""
    if not text:
        return text
    return _ANSI_ESCAPE.sub("", text)


def sanitize_process_log_line(line: str) -> str:
    """Normalize a subprocess log line for UTF-8 plain-text files."""
    return strip_ansi_escapes(line)


def hourly_log_name(category: str, moment: datetime) -> str:
    return f"{category}-{moment:%Y-%m-%d-%H}.log"


def active_log_path(category: str, *, log_dir: Path | None = None) -> Path:
    base = log_dir or LOG_DIR
    return base / f"{category}.log"


def is_hourly_log_name(name: str) -> bool:
    return _HOURLY_NAME.match(name) is not None


def is_archive_name(name: str) -> bool:
    return _ARCHIVE_NAME.match(name) is not None


def _truncate_hour(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0)


class HourlyLogWriter:
    """Append UTF-8 text to ``{category}.log``; roll to ``{category}-YYYY-MM-DD-HH.log`` hourly."""

    def __init__(self, category: str, *, log_dir: Path | None = None) -> None:
        if category not in LOG_CATEGORIES:
            raise ValueError(f"unknown log category: {category}")
        self.category = category
        self.log_dir = log_dir or LOG_DIR
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._hour: datetime | None = None
        self._fh = None

    def write(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            self._ensure_hour(datetime.now())
            assert self._fh is not None
            self._fh.write(text)
            self._fh.flush()

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None

    def _ensure_hour(self, now: datetime) -> None:
        hour = _truncate_hour(now)
        if self._hour == hour and self._fh is not None:
            return
        if self._fh is not None:
            self._fh.close()
            self._fh = None
        self._roll_active(self._hour)
        self._hour = hour
        path = active_log_path(self.category, log_dir=self.log_dir)
        self._fh = path.open("a", encoding="utf-8")

    def _roll_active(self, previous_hour: datetime | None) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        active = active_log_path(self.category, log_dir=self.log_dir)
        if not active.is_file() or active.stat().st_size == 0:
            return
        roll_hour = previous_hour
        if roll_hour is None:
            roll_hour = _truncate_hour(datetime.fromtimestamp(active.stat().st_mtime))
        dest = self.log_dir / hourly_log_name(self.category, roll_hour)
        if dest.exists():
            with dest.open("a", encoding="utf-8") as out, active.open(
                "r", encoding="utf-8", errors="replace"
            ) as src:
                out.write(src.read())
            active.unlink()
        else:
            active.rename(dest)


class HourlyCategoryHandler(logging.Handler):
    """Logging handler backed by :class:`HourlyLogWriter`."""

    def __init__(self, category: str, *, log_dir: Path | None = None) -> None:
        super().__init__()
        self._writer = HourlyLogWriter(category, log_dir=log_dir)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._writer.write(self.format(record) + "\n")
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def close(self) -> None:
        self._writer.close()
        super().close()


_WRITERS: dict[str, HourlyLogWriter] = {}
_HANDLERS: dict[str, logging.Handler] = {}


def get_hourly_writer(category: str) -> HourlyLogWriter:
    writer = _WRITERS.get(category)
    if writer is None:
        writer = HourlyLogWriter(category)
        _WRITERS[category] = writer
    return writer


def archive_day(day: date | None = None, *, log_dir: Path | None = None) -> Path | None:
    """Zip hourly logs for *day* (default yesterday) into ``archive/archive-YYYY-MM-DD.zip``."""
    base = log_dir or LOG_DIR
    archive_root = base / "archive"
    archive_root.mkdir(parents=True, exist_ok=True)
    target = day or (date.today() - timedelta(days=1))
    zip_path = archive_root / f"archive-{target:%Y-%m-%d}.zip"
    if zip_path.is_file():
        return zip_path

    day_str = target.isoformat()
    for cat in LOG_CATEGORIES:
        active = active_log_path(cat, log_dir=base)
        if not active.is_file() or active.stat().st_size == 0:
            continue
        mod = datetime.fromtimestamp(active.stat().st_mtime)
        if mod.date() <= target:
            writer = HourlyLogWriter(cat, log_dir=base)
            writer._roll_active(_truncate_hour(mod))  # noqa: SLF001
            writer.close()

    members: list[Path] = []
    for cat in LOG_CATEGORIES:
        members.extend(sorted(base.glob(f"{cat}-{day_str}-*.log")))

    if not members:
        return None

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in members:
            zf.write(path, arcname=path.name)

    for path in members:
        try:
            path.unlink()
        except OSError:
            pass
    return zip_path


def cleanup_legacy_logs(*, log_dir: Path | None = None) -> list[str]:
    """Zip then remove retired log files (risk_gate, old daily suffixes, misc *.log)."""
    base = log_dir or LOG_DIR
    if not base.is_dir():
        return []
    keep = set(WHITELIST_LOG_FILES)
    legacy: list[Path] = []
    for path in base.iterdir():
        if not path.is_file():
            continue
        name = path.name
        if name in keep or is_hourly_log_name(name):
            continue
        if name.startswith("risk_gate") or _OLD_DAILY.match(name):
            legacy.append(path)
        elif name.endswith(".log"):
            legacy.append(path)

    if legacy:
        archive_root = base / "archive"
        archive_root.mkdir(parents=True, exist_ok=True)
        stamp = date.today().isoformat()
        zip_path = archive_root / f"archive-legacy-{stamp}.zip"
        if not zip_path.exists():
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for path in sorted(legacy):
                    zf.write(path, arcname=path.name)

    removed: list[str] = []
    for path in legacy:
        try:
            path.unlink()
            removed.append(path.name)
        except OSError:
            pass
    return removed


def list_log_files(*, log_dir: Path | None = None) -> list[dict]:
    """Return active, hourly, and archive entries for the logs API."""
    base = log_dir or LOG_DIR
    archive_root = base / "archive"
    items: list[dict] = []
    seen: set[str] = set()

    for name in sorted(WHITELIST_LOG_FILES):
        path = base / name
        exists = path.is_file()
        items.append(
            {
                "name": name,
                "exists": exists,
                "size": path.stat().st_size if exists else 0,
                "mtime": path.stat().st_mtime if exists else None,
                "archived": False,
                "kind": "active",
            }
        )
        seen.add(name)

    if base.is_dir():
        for path in sorted(base.iterdir()):
            if not path.is_file():
                continue
            name = path.name
            if name in seen or not is_hourly_log_name(name):
                continue
            st = path.stat()
            items.append(
                {
                    "name": name,
                    "exists": True,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "archived": True,
                    "kind": "hourly",
                }
            )
            seen.add(name)

    if archive_root.is_dir():
        for path in sorted(archive_root.iterdir()):
            if not path.is_file() or not is_archive_name(path.name):
                continue
            st = path.stat()
            items.append(
                {
                    "name": f"archive/{path.name}",
                    "exists": True,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "archived": True,
                    "kind": "zip",
                }
            )
    return items
