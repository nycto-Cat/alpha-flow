"""M0 process-manager smoke test with mocked external dependencies."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import server.cli as cli  # noqa: E402
from server.storage.health import DependencyStatus  # noqa: E402

FAKE = [
    DependencyStatus("postgresql", ["ALPHAFLOW_DATABASE_URL"], True, 1.0, None),
    DependencyStatus("milvus", ["ALPHAFLOW_MILVUS_URI"], True, 1.0, None),
    DependencyStatus(
        "neo4j",
        ["ALPHAFLOW_NEO4J_URI", "ALPHAFLOW_NEO4J_USER", "ALPHAFLOW_NEO4J_PASSWORD"],
        True,
        1.0,
        None,
    ),
]


async def _async_check(_settings):
    return FAKE


async def _async_init(_settings):
    return None


async def _fake_check_all(_settings):
    return FAKE


def main() -> int:
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    (ROOT / ".env").write_text(
        example.replace("ALPHAFLOW_NEO4J_PASSWORD=", "ALPHAFLOW_NEO4J_PASSWORD=secret"),
        encoding="utf-8",
    )

    cli.cmd_stop(argparse.Namespace())

    original_spawn = cli._spawn_detached

    def spawn_wrapper(cmd, *, log_file, cwd=None):
        # Avoid real FastAPI lifespan (needs live PG/Milvus/Neo4j).
        if "uvicorn" in cmd:
            api_script = (
                "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
                "class H(BaseHTTPRequestHandler):\n"
                "  def do_GET(self):\n"
                "    self.send_response(200); self.end_headers(); self.wfile.write(b'ok')\n"
                "  def log_message(self, *a): pass\n"
                "HTTPServer(('127.0.0.1', 9100), H).serve_forever()\n"
            )
            cmd = [sys.executable, "-c", api_script]
            cwd = ROOT
        return original_spawn(cmd, log_file=log_file, cwd=cwd)

    import server.storage.health as health_mod

    with (
        patch.object(cli, "_check_deps_or_exit", _async_check),
        patch.object(cli, "_init_storage", _async_init),
        patch.object(cli, "_spawn_detached", spawn_wrapper),
        patch.object(health_mod, "check_all_dependencies", _fake_check_all),
    ):
        code = cli.cmd_start(argparse.Namespace())
        print(f"start_exit={code}")
        if code != 0:
            return code
        time.sleep(1.5)
        status_code = cli.cmd_status(argparse.Namespace())
        print(f"status_exit={status_code}")
        api = cli._service_state("api", cli.PID_API, cli.META_API)
        web = cli._service_state("web", cli.PID_WEB, cli.META_WEB)
        print(f"api_running={api['running']} pid={api['pid']} port={api['port']}")
        print(f"web_running={web['running']} pid={web['pid']} port={web['port']}")
        if not (api["running"] and web["running"]):
            cli.cmd_stop(argparse.Namespace())
            return 2
        stop_code = cli.cmd_stop(argparse.Namespace())
        print(f"stop_exit={stop_code}")
        time.sleep(0.8)
        api2 = cli._service_state("api", cli.PID_API, cli.META_API)
        web2 = cli._service_state("web", cli.PID_WEB, cli.META_WEB)
        print(f"after_stop api={api2['running']} web={web2['running']}")
        return 0 if not (api2["running"] or web2["running"]) else 3


if __name__ == "__main__":
    raise SystemExit(main())
