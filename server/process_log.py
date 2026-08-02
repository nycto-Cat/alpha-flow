"""Wrap a subprocess: capture stdout/stderr as UTF-8 hourly logs."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from server.log_manage import HourlyLogWriter, sanitize_process_log_line

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a command and write UTF-8 hourly logs")
    parser.add_argument(
        "--category",
        required=True,
        choices=["api", "web"],
        help="Log category (api or web)",
    )
    parser.add_argument(
        "--cwd",
        default=str(ROOT),
        help="Working directory for the wrapped command",
    )
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="Command after --")
    args = parser.parse_args(argv)

    cmd = args.cmd
    if cmd[:1] == ["--"]:
        cmd = cmd[1:]
    if not cmd:
        print("process_log: missing command after --", file=sys.stderr)
        return 2

    writer = HourlyLogWriter(args.category)
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("NO_COLOR", "1")
    env.setdefault("FORCE_COLOR", "0")
    env.setdefault("CI", "true")

    writer.write(f"\n===== start {datetime.now(timezone.utc).isoformat()} =====\n")

    proc = subprocess.Popen(
        cmd,
        cwd=args.cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        env=env,
        bufsize=0,
    )
    assert proc.stdout is not None
    try:
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", errors="replace")
            line = sanitize_process_log_line(line)
            if not line.endswith("\n"):
                line += "\n"
            writer.write(line)
    finally:
        writer.close()
        proc.stdout.close()

    return int(proc.wait())


if __name__ == "__main__":
    raise SystemExit(main())
