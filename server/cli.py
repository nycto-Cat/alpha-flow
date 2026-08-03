"""AlphaFlow unified CLI — start/stop/restart/status/logs/dev for API + web."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from server.log_manage import archive_day

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
LOG_DIR = DATA_DIR / "logs"
PID_API = DATA_DIR / "alphaflow-api.pid"
PID_WEB = DATA_DIR / "alphaflow-web.pid"
META_API = DATA_DIR / "alphaflow-api.meta"
META_WEB = DATA_DIR / "alphaflow-web.meta"

IS_WIN = sys.platform == "win32"


def _ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def _read_pid(path: Path) -> int | None:
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
        return int(text) if text else None
    except (OSError, ValueError):
        return None


def _write_pid(path: Path, pid: int) -> None:
    path.write_text(str(pid), encoding="utf-8")


def _write_meta(path: Path, *, port: int, started_at: float) -> None:
    path.write_text(f"port={port}\nstarted_at={started_at}\n", encoding="utf-8")


def _read_meta(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WIN:
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return exit_code.value == STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _kill_pid(pid: int, *, force: bool = False) -> None:
    if not _pid_alive(pid):
        return
    if IS_WIN:
        # /T kills the process tree (uvicorn workers / vite children)
        flags = ["/F", "/T", "/PID", str(pid)] if force else ["/T", "/PID", str(pid)]
        subprocess.run(
            ["taskkill", *flags],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    try:
        os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
    except OSError:
        pass


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def _pids_listening_on_port(port: int) -> list[int]:
    """Return PIDs that are LISTENING on ``port`` (best-effort; Windows netstat)."""
    import re

    pids: set[int] = set()
    if IS_WIN:
        try:
            out = subprocess.check_output(
                ["netstat", "-ano", "-p", "tcp"],
                text=True,
                errors="ignore",
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        needle = f":{port}"
        for line in out.splitlines():
            if "LISTENING" not in line.upper() and "LISTEN" not in line.upper():
                continue
            if needle not in line:
                continue
            parts = line.split()
            if not parts:
                continue
            try:
                pid = int(parts[-1])
            except ValueError:
                continue
            if pid > 0:
                pids.add(pid)
        return sorted(pids)
    # Linux: ss or lsof
    try:
        out = subprocess.check_output(
            ["ss", "-lptn", f"sport = :{port}"],
            text=True,
            errors="ignore",
            timeout=10,
        )
        for m in re.finditer(r"pid=(\d+)", out):
            pids.add(int(m.group(1)))
    except (OSError, subprocess.SubprocessError):
        pass
    return sorted(pids)


def _free_port(host: str, port: int, *, label: str) -> bool:
    """Kill listeners on port when pid files are missing/stale. Returns True if freed."""
    if not _port_in_use(host, port):
        return True
    listeners = _pids_listening_on_port(port)
    if not listeners:
        print(
            f"  {label}: port {port} busy but no LISTEN pid found; wait and retry",
            file=sys.stderr,
        )
        time.sleep(1.0)
        return not _port_in_use(host, port)
    for pid in listeners:
        print(f"  {label}: freeing port {port} (orphan pid={pid})...")
        _kill_pid(pid, force=True)
    for _ in range(20):
        if not _port_in_use(host, port):
            return True
        time.sleep(0.25)
    return not _port_in_use(host, port)


def _wait_port_or_dead(pid: int, host: str, port: int, timeout_s: float) -> bool:
    """Poll until port accepts connections, process dies, or timeout.

    Returns True if the port becomes reachable; False if the process exits
    early or ``timeout_s`` elapses without a successful connect.
    On Windows, DETACHED_PROCESS can make the tracked pid exit while a child
    still binds the port — keep polling until timeout instead of failing early.
    """
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while True:
        if _port_in_use(host, port):
            return True
        alive = _pid_alive(pid)
        if not alive and not IS_WIN:
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def _uptime_str(started_at: float | None) -> str:
    if not started_at:
        return "-"
    secs = max(0, int(time.time() - started_at))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m}m{s}s"
    if m:
        return f"{m}m{s}s"
    return f"{s}s"


def _service_state(name: str, pid_path: Path, meta_path: Path) -> dict:
    pid = _read_pid(pid_path)
    meta = _read_meta(meta_path)
    alive = bool(pid and _pid_alive(pid))
    if pid and not alive:
        # orphaned pid file
        pid_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        pid = None
        alive = False
    started = float(meta["started_at"]) if meta.get("started_at") else None
    return {
        "name": name,
        "running": alive,
        "pid": pid if alive else None,
        "port": int(meta["port"]) if meta.get("port") else None,
        "uptime": _uptime_str(started) if alive else "-",
    }


def _spawn_detached(
    cmd: list[str],
    *,
    category: str,
    cwd: Path | None = None,
) -> int:
    _ensure_dirs()
    workdir = cwd or ROOT
    wrapper = [
        sys.executable,
        "-m",
        "server.process_log",
        "--category",
        category,
        "--cwd",
        str(workdir),
        "--",
        *cmd,
    ]
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")

    popen_kwargs: dict = {
        "cwd": str(ROOT),
        "stdin": subprocess.DEVNULL,
        "close_fds": not IS_WIN,
        "env": env,
    }
    if IS_WIN:
        popen_kwargs["creationflags"] = 0x00000008 | 0x00000200
        popen_kwargs["start_new_session"] = True
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(wrapper, **popen_kwargs)
    return proc.pid


def _load_settings_or_exit():
    # Ensure project root is on path when invoked as installed script
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from server.config import ConfigError, get_settings, reload_settings

    try:
        settings = reload_settings()
        settings.validate_storage_config()
        return settings
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)


async def _check_deps_or_exit(settings) -> list:
    from server.config import ConfigError
    from server.storage.health import verify_dependencies_or_raise

    try:
        return await verify_dependencies_or_raise(settings)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)


async def _init_storage(settings) -> None:
    from server.storage.health import init_all_storage

    await init_all_storage(settings)


def cmd_start(args: argparse.Namespace) -> int:
    _ensure_dirs()
    settings = _load_settings_or_exit()

    api_state = _service_state("api", PID_API, META_API)
    web_state = _service_state("web", PID_WEB, META_WEB)
    if api_state["running"] or web_state["running"]:
        print("AlphaFlow already running (or partial). Use `alphaflow status` / `restart`.", file=sys.stderr)
        if api_state["running"]:
            print(f"  api pid={api_state['pid']} port={api_state['port']}", file=sys.stderr)
        if web_state["running"]:
            print(f"  web pid={web_state['pid']} port={web_state['port']}", file=sys.stderr)
        return 1

    if _port_in_use(settings.host, settings.port):
        print(f"Port {settings.port} in use — attempting orphan cleanup...", flush=True)
        if not _free_port(settings.host, settings.port, label="api"):
            print(
                f"Port {settings.port} already in use (ALPHAFLOW_PORT). "
                "Stop the conflicting process or change ALPHAFLOW_PORT in .env.",
                file=sys.stderr,
            )
            return 1
    if _port_in_use(settings.host, settings.web_port):
        print(f"Port {settings.web_port} in use — attempting orphan cleanup...", flush=True)
        if not _free_port(settings.host, settings.web_port, label="web"):
            print(
                f"Port {settings.web_port} already in use (ALPHAFLOW_WEB_PORT). "
                "Stop the conflicting process or change ALPHAFLOW_WEB_PORT in .env.",
                file=sys.stderr,
            )
            return 1

    print("Checking external dependencies (PostgreSQL / Milvus / Neo4j)...", flush=True)
    statuses = asyncio.run(_check_deps_or_exit(settings))
    for s in statuses:
        ms = f"{s.latency_ms:.0f}ms" if s.latency_ms is not None else "-"
        print(f"  {s.name}: ok ({ms})", flush=True)

    print("Initializing storage structures (idempotent)...", flush=True)
    try:
        asyncio.run(_init_storage(settings))
    except Exception as exc:  # noqa: BLE001
        print(f"Storage initialization failed: {exc}", file=sys.stderr)
        return 1
    print("  alembic / milvus collection / neo4j constraints ready")

    # Ensure web dist is present and not older than web/src (preview serves dist only)
    web_dir = ROOT / "web"
    dist_dir = web_dir / "dist"
    dist_index = dist_dir / "index.html"
    src_dir = web_dir / "src"

    def _web_dist_stale() -> bool:
        if not dist_index.is_file():
            return True
        try:
            dist_mtime = dist_index.stat().st_mtime
        except OSError:
            return True
        if not src_dir.is_dir():
            return False
        for path in src_dir.rglob("*"):
            if path.is_file() and path.stat().st_mtime > dist_mtime:
                return True
        return False

    if _web_dist_stale():
        print("Building web frontend (vite build; dist missing or older than web/src)...")
        npm = "npm.cmd" if IS_WIN else "npm"
        build = subprocess.run(
            [npm, "run", "build"],
            cwd=str(web_dir),
        )
        if build.returncode != 0:
            print("web build failed", file=sys.stderr)
            return 1

    # Start API
    api_cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "server.main:app",
        "--host",
        settings.host,
        "--port",
        str(settings.port),
        "--log-level",
        "info",
    ]
    # Skip lifespan re-init race: uvicorn will also init; that's fine (idempotent)
    api_pid = _spawn_detached(api_cmd, category="api", cwd=ROOT)
    _write_pid(PID_API, api_pid)
    _write_meta(META_API, port=settings.port, started_at=time.time())
    print(f"  api started pid={api_pid} http://{settings.host}:{settings.port}")

    # Start web: vite preview on WEB_PORT (independent process for status/PID)
    npm = "npm.cmd" if IS_WIN else "npm"
    web_cmd = [
        npm,
        "run",
        "preview",
        "--",
        "--host",
        settings.host,
        "--port",
        str(settings.web_port),
        "--strictPort",
    ]
    web_pid = _spawn_detached(web_cmd, category="web", cwd=web_dir)
    _write_pid(PID_WEB, web_pid)
    _write_meta(META_WEB, port=settings.web_port, started_at=time.time())
    print(f"  web started pid={web_pid} http://{settings.host}:{settings.web_port}")

    # Wait for ports (API lifespan can take many seconds: Alembic / Milvus / Neo4j / scheduler)
    api_timeout = float(settings.start_timeout_s)
    web_timeout = min(30.0, api_timeout)
    print(
        f"Waiting for ports (api≤{api_timeout:.0f}s, web≤{web_timeout:.0f}s)...",
        flush=True,
    )
    api_ok = _wait_port_or_dead(api_pid, settings.host, settings.port, timeout_s=api_timeout)
    web_ok = _wait_port_or_dead(web_pid, settings.host, settings.web_port, timeout_s=web_timeout)

    if not api_ok or not web_ok:
        print("One or more services failed to start; see data/logs/. Rolling back...", file=sys.stderr)
        if not api_ok:
            print(f"  api not ready (pid={api_pid} port={settings.port})", file=sys.stderr)
        if not web_ok:
            print(f"  web not ready (pid={web_pid} port={settings.web_port})", file=sys.stderr)
        cmd_stop(argparse.Namespace())
        return 1

    print("AlphaFlow started. Use `uv run alphaflow status` / `stop`.")
    return 0


def cmd_stop(_args: argparse.Namespace) -> int:
    _ensure_dirs()
    host, api_port, web_port = "127.0.0.1", 9100, 9101
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from server.config import reload_settings

        settings = reload_settings()
        host, api_port, web_port = settings.host, settings.port, settings.web_port
    except Exception:  # noqa: BLE001
        pass
    stopped = False
    for name, pid_path, meta_path in (
        ("api", PID_API, META_API),
        ("web", PID_WEB, META_WEB),
    ):
        pid = _read_pid(pid_path)
        if pid and _pid_alive(pid):
            print(f"Stopping {name} pid={pid}...")
            _kill_pid(pid, force=False)
            # wait up to 5s then force
            for _ in range(10):
                if not _pid_alive(pid):
                    break
                time.sleep(0.5)
            if _pid_alive(pid):
                _kill_pid(pid, force=True)
                time.sleep(0.5)
            if _pid_alive(pid):
                print(f"  warning: {name} pid={pid} still alive", file=sys.stderr)
            else:
                print(f"  {name} stopped")
                stopped = True
        elif pid:
            print(f"  {name}: stale pid file (process gone), cleaning")
            stopped = True
        else:
            print(f"  {name}: not running")
        pid_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)

    # Free ports held by orphans (pid file lost / DETACHED_PROCESS drift)
    for label, port in (("api", api_port), ("web", web_port)):
        if _port_in_use(host, port):
            if _free_port(host, port, label=label):
                stopped = True
            else:
                print(f"  warning: {label} port {port} still busy", file=sys.stderr)

    if not stopped:
        print("No AlphaFlow processes were running.")
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    cmd_stop(args)
    # Ensure ports free after kill
    time.sleep(1.0)
    return cmd_start(args)


def cmd_status(_args: argparse.Namespace) -> int:
    _ensure_dirs()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    print("=== AlphaFlow status ===")
    for name, pid_path, meta_path in (
        ("api", PID_API, META_API),
        ("web", PID_WEB, META_WEB),
    ):
        st = _service_state(name, pid_path, meta_path)
        if st["running"]:
            print(
                f"  {name}: running  pid={st['pid']}  port={st['port']}  uptime={st['uptime']}"
            )
        else:
            print(f"  {name}: stopped")

    # Dependencies
    from server.config import ConfigError, reload_settings
    from server.storage.health import check_all_dependencies

    print("=== External dependencies ===")
    try:
        settings = reload_settings()
        settings.validate_storage_config()
    except ConfigError as exc:
        print(str(exc))
        return 1

    statuses = asyncio.run(check_all_dependencies(settings))
    for s in statuses:
        if s.ok:
            ms = f"{s.latency_ms:.0f}ms" if s.latency_ms is not None else "-"
            print(f"  {s.name}: connected  latency={ms}  keys={','.join(s.env_keys)}")
        else:
            print(f"  {s.name}: DOWN")
            print(f"    keys: {', '.join(s.env_keys)}")
            print(f"    error: {s.error}")
    return 0 if all(s.ok for s in statuses) else 1


def cmd_archive_logs(args: argparse.Namespace) -> int:
    """Zip hourly logs for a given day (default yesterday) into archive/archive-YYYY-MM-DD.zip."""
    _ensure_dirs()
    day = date.fromisoformat(args.date) if args.date else None
    path = archive_day(day)
    if path is None:
        label = (day or (date.today() - timedelta(days=1))).isoformat()
        print(f"no hourly logs to archive for {label}")
        return 0
    print(f"archived → {path}")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    _ensure_dirs()
    mapping = {
        "api": LOG_DIR / "api.log",
        "web": LOG_DIR / "web.log",
        "agent": LOG_DIR / "agent.log",
        "scheduler": LOG_DIR / "scheduler.log",
    }
    targets = [args.service] if args.service else ["api", "web"]
    paths = [mapping[t] for t in targets if t in mapping]

    if args.follow:
        # Simple multi-file follow
        for p in paths:
            p.touch(exist_ok=True)
        print(f"Following {[str(p) for p in paths]} (Ctrl+C to stop)...")
        positions = {p: p.stat().st_size for p in paths}
        try:
            while True:
                for p in paths:
                    size = p.stat().st_size
                    if size < positions[p]:
                        positions[p] = 0
                    if size > positions[p]:
                        with p.open("r", encoding="utf-8", errors="replace") as fh:
                            fh.seek(positions[p])
                            chunk = fh.read()
                            if chunk:
                                prefix = f"[{p.stem}] " if len(paths) > 1 else ""
                                for line in chunk.splitlines():
                                    print(f"{prefix}{line}")
                            positions[p] = fh.tell()
                time.sleep(0.4)
        except KeyboardInterrupt:
            print()
            return 0

    for p in paths:
        print(f"----- {p.name} -----")
        if not p.exists():
            print("(empty)")
            continue
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines[-80:]:
            print(line)
    return 0


def cmd_dev(_args: argparse.Namespace) -> int:
    """Foreground API + Vite (occupies terminal — only allowed mode)."""
    _ensure_dirs()
    settings = _load_settings_or_exit()
    print("Checking external dependencies...")
    asyncio.run(_check_deps_or_exit(settings))
    print("Initializing storage...")
    asyncio.run(_init_storage(settings))

    web_dir = ROOT / "web"
    npm = "npm.cmd" if IS_WIN else "npm"
    api_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "server.main:app",
            "--host",
            settings.host,
            "--port",
            str(settings.port),
            "--reload",
            "--reload-dir",
            "server",
            "--reload-exclude",
            "data/*",
        ],
        cwd=str(ROOT),
    )
    web_proc = subprocess.Popen(
        [
            npm,
            "run",
            "dev",
            "--",
            "--host",
            settings.host,
            "--port",
            str(settings.web_port),
            "--strictPort",
        ],
        cwd=str(web_dir),
    )
    print(f"dev api → http://{settings.host}:{settings.port}")
    print(f"dev web → http://{settings.host}:{settings.web_port}")
    try:
        while True:
            if api_proc.poll() is not None or web_proc.poll() is not None:
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nShutting down dev processes...")
    finally:
        for p in (api_proc, web_proc):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="alphaflow",
        description="AlphaFlow process manager (API + web)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("start", help="Background-start API + web")
    sub.add_parser("stop", help="Stop API + web")
    sub.add_parser("restart", help="Restart API + web")
    sub.add_parser("status", help="Show process + dependency status")

    logs_p = sub.add_parser("logs", help="Show or follow service logs")
    logs_p.add_argument("-f", "--follow", action="store_true")
    logs_p.add_argument(
        "service",
        nargs="?",
        choices=["api", "web", "agent", "scheduler"],
        default=None,
    )

    archive_p = sub.add_parser(
        "archive-logs",
        help="Zip hourly logs for a day into archive/archive-YYYY-MM-DD.zip",
    )
    archive_p.add_argument(
        "--date",
        metavar="YYYY-MM-DD",
        default=None,
        help="Day to archive (default: yesterday)",
    )

    sub.add_parser("dev", help="Foreground API + Vite (dev only)")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "start": cmd_start,
        "stop": cmd_stop,
        "restart": cmd_restart,
        "status": cmd_status,
        "logs": cmd_logs,
        "archive-logs": cmd_archive_logs,
        "dev": cmd_dev,
    }
    code = handlers[args.command](args)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
