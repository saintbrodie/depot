"""Supervised launcher for Depot that supports live LAN/localhost and port switching.

When an administrator updates "Expose to Network (LAN)" or "Server Port" in the
Depot UI, the API persists the settings to SQLite and exits with code 42. This
launcher detects that exit code, re-reads the configured host and port, waits
briefly for the previous port to release, and respawns uvicorn cleanly.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402

RESTART_EXIT_CODE = 42
_STOP_TIMEOUT_SECONDS = 22


def _stop_child(child: subprocess.Popen) -> None:
    if child.poll() is not None:
        return
    try:
        if os.name == "nt":
            child.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            child.terminate()
        child.wait(timeout=_STOP_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def _read_setting_from_db(db_file: Path, key: str):
    if not db_file.is_file():
        return None
    try:
        conn = sqlite3.connect(str(db_file), timeout=3.0)
        try:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                (key,),
            ).fetchone()
            if row and row[0] is not None:
                return json.loads(row[0])
        finally:
            conn.close()
    except (sqlite3.Error, ValueError, TypeError):
        return None
    return None


def _read_expose_lan_from_db(db_file: Path) -> bool | None:
    val = _read_setting_from_db(db_file, "expose_to_lan")
    return bool(val) if val is not None else None


def _read_port_from_db(db_file: Path) -> int | None:
    val = _read_setting_from_db(db_file, "server_port")
    if val is None:
        return None
    try:
        port = int(val)
        return port if 1 <= port <= 65535 else None
    except (ValueError, TypeError):
        return None


def _wait_for_port_free(port: int, timeout_sec: float = 8.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
                return
            except OSError:
                time.sleep(0.2)


def _resolve_bind_host(
    settings_host: str,
    settings_expose_lan: bool,
    db_file: Path,
    cli_host: str | None,
    cli_expose_lan: bool,
    first_boot: bool,
) -> str:
    if first_boot:
        if cli_host:
            return cli_host
        if cli_expose_lan:
            return "0.0.0.0"

    db_flag = _read_expose_lan_from_db(db_file)
    if db_flag is not None:
        return "0.0.0.0" if db_flag else "127.0.0.1"
    if settings_expose_lan:
        return "0.0.0.0"
    return settings_host or "127.0.0.1"


def _resolve_bind_port(
    settings_port: int,
    db_file: Path,
    cli_port: int | None,
    first_boot: bool,
) -> int:
    if first_boot and cli_port is not None:
        return cli_port
    db_port = _read_port_from_db(db_file)
    if db_port is not None:
        return db_port
    return settings_port or 8000


def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Run Depot server with live LAN/port bind reload")
    parser.add_argument("--host", default=None, help="Explicit initial bind host override")
    parser.add_argument("--port", type=int, default=None, help="Explicit initial TCP port override")
    parser.add_argument(
        "--expose-lan",
        action="store_true",
        help="Start initially bound to 0.0.0.0 for LAN access",
    )
    args = parser.parse_args()

    first_boot = True
    stopping = False

    def _handle_stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, _handle_stop)
    if os.name == "nt":
        signal.signal(signal.SIGBREAK, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    while not stopping:
        host = _resolve_bind_host(
            settings_host=settings.host,
            settings_expose_lan=settings.expose_lan,
            db_file=settings.db_file,
            cli_host=args.host,
            cli_expose_lan=args.expose_lan,
            first_boot=first_boot,
        )
        port = _resolve_bind_port(
            settings_port=settings.port,
            db_file=settings.db_file,
            cli_port=args.port,
            first_boot=first_boot,
        )
        first_boot = False

        env = os.environ.copy()
        env["DEPOT_EFFECTIVE_HOST"] = host
        env["DEPOT_EFFECTIVE_PORT"] = str(port)
        env["DEPOT_MANAGED_BY_LAUNCHER"] = "1"
        executable = sys.executable
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
            if sys.prefix != sys.base_prefix:
                # Address the real Python process while retaining the virtual environment.
                executable = sys._base_executable
                env["__PYVENV_LAUNCHER__"] = sys.executable

        cmd = [
            executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            host,
            "--port",
            str(port),
            "--timeout-graceful-shutdown",
            "15",
        ]
        print(f"[depot-launcher] Starting uvicorn on {host}:{port} ...", flush=True)
        child = subprocess.Popen(cmd, cwd=str(BACKEND_DIR), env=env, creationflags=creationflags)
        code = None
        while not stopping and code is None:
            try:
                code = child.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                continue
        if stopping:
            _stop_child(child)
            return 0

        if code == RESTART_EXIT_CODE:
            print(
                "[depot-launcher] Network bind setting updated; restarting uvicorn ...",
                flush=True,
            )
            _wait_for_port_free(port)
            continue

        print(f"[depot-launcher] uvicorn exited with code {code}", flush=True)
        return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
