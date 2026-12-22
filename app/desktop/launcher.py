"""
Desktop launcher: runs the platform as a self-contained macOS app (no Docker, no terminal, no separate server to start).

What it does, in order:
  1. Chooses a per-user data folder (``~/Library/Application Support/ODIN Operations``), creates it with owner-only permissions.
  2. First run only: creates the data folders (no account or password: the desktop edition opens straight to the dashboard).
  3. Points the platform at that folder (SQLite database, revocation list, exports...), applies database migrations.
  4. Starts Streamlit bound to 127.0.0.1 on a free port (never reachable from the network), waits until it is healthy.
  5. Opens it in a native window (WKWebView). Closing the window stops the server. Falls back to the default browser if the
     native window is unavailable.

Safety defaults (cannot be overridden from the window): collection kill switch ON, mock AI, external translation OFF, loopback only.
The server only listens on 127.0.0.1, so "open access" means open to the person using this Mac, never to the network.
The database is created in the user's folder; the app never touches the protected development databases.

``python -m app.desktop.launcher --self-test`` starts the server, checks health, and exits (used by the build verification).
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

APP_NAME = "ODIN Operations"
APP_SUPPORT = Path.home() / "Library" / "Application Support" / APP_NAME
SETTINGS_FILE = "settings.env"
HEALTH_PATH = "/_stcore/health"


def resource_root() -> Path:
    """Where the application code lives: the bundle's Resources folder when packaged, the repository otherwise."""
    env = os.environ.get("ODIN_APP_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent.parent


def data_root() -> Path:
    return Path(os.environ.get("ODIN_DATA_ROOT") or APP_SUPPORT).expanduser()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _read_settings(path: Path) -> dict:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def ensure_first_run(root: Path) -> bool:
    """Create the private data folder. Returns True the first time (nothing to show: there is no login)."""
    old_umask = os.umask(0o077)
    try:
        first = not root.exists()
        root.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        for sub in ("data", "backups", "exports", "logs"):
            (root / sub).mkdir(exist_ok=True)
        return first
    finally:
        os.umask(old_umask)


def build_environment(root: Path, port: int) -> dict:
    """Environment for the server process. Safety-critical values are set LAST so nothing inherited can weaken them."""
    env = dict(os.environ)
    cfg = _read_settings(root / SETTINGS_FILE)
    data = root / "data"
    env.update(cfg)
    env.update({
        "DATA_DIR": str(data),
        "SAMPLE_DIR": str(data / "sample"),
        "SYNTHETIC_DIR": str(data / "synthetic"),
        "CASES_DIR": str(data / "cases"),
        "EXPORTS_DIR": str(root / "exports"),
        "ARCHIVES_DIR": str(data / "archives"),
        "DATABASE_URL": f"sqlite:///{data / 'operational.db'}",
        "APP_ENV": "production",
        "AUTH_ENABLED": "false",
        "COLLECTION_KILL_SWITCH": "true",
        "AI_PROVIDER": "mock",
        "AI_ROUTING_MODE": "specific",
        "AI_ACTIVE_PROVIDER": "mock",
        "TRANSLATION_EXTERNAL_ENABLED": "false",
        "HOST": "127.0.0.1",
        "PORT": str(port),
        "ODIN_DESKTOP": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    for k in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "NV_API_KEY", "OLLAMA_CLOUD_API_KEY", "OPENAI_COMPAT_API_KEY"):
        env[k] = ""  # the desktop edition never uses live AI keys, even if one is present in the user's shell
    env["PYTHONPATH"] = str(resource_root()) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def migrate(root: Path, env: dict, python: str) -> None:
    subprocess.run(
        [python, "-m", "alembic", "-c", str(resource_root() / "alembic.ini"), "-x", f"db_url={env['DATABASE_URL']}", "upgrade", "head"],
        cwd=str(resource_root()), env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180,
    )


def start_server(root: Path, port: int, python: str) -> subprocess.Popen:
    env = build_environment(root, port)
    migrate(root, env, python)
    log = open(root / "logs" / "server.log", "ab", buffering=0)
    os.chmod(root / "logs" / "server.log", 0o600)
    return subprocess.Popen(
        [python, "-m", "app.desktop.serve", str(os.getpid()), "run", str(resource_root() / "app" / "main.py"),
         "--server.port", str(port), "--server.address", "127.0.0.1", "--server.headless", "true",
         "--browser.gatherUsageStats", "false", "--server.fileWatcherType", "none", "--global.developmentMode", "false"],
        cwd=str(resource_root()), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
    )


def _loopback_health_ok(port: int) -> bool:
    """Raw socket GET to 127.0.0.1 only: this launcher has no HTTP client and cannot be pointed at another host."""
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=2) as s:
            s.sendall(f"GET {HEALTH_PATH} HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n".encode())
            head = s.recv(64)
        return head.startswith(b"HTTP/") and b" 200 " in head.split(b"\r\n", 1)[0] + b" "
    except OSError:
        return False


def wait_healthy(port: int, proc: subprocess.Popen, timeout: float = 90.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return False
        if _loopback_health_ok(port):
            return True
        time.sleep(0.4)
    return False


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def install_shutdown_hooks(proc: subprocess.Popen) -> None:
    """
    Make sure the server dies with the app however the app ends: normal exit, Cmd+Q / Dock Quit (SIGTERM from macOS), Ctrl+C (SIGINT) or
    terminal hang-up. A server left behind would keep an authenticated session and a database open with nobody watching it.
    """
    atexit.register(stop_server, proc)

    def _handler(signum, _frame):
        stop_server(proc)
        sys.exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _handler)


def run_window(url: str, proc: subprocess.Popen) -> None:
    try:
        import webview  # pywebview: native WKWebView window, no browser chrome

        webview.create_window("ODIN Operations", url, width=1440, height=900, min_size=(1000, 700))
        webview.start()
    except Exception:
        import webbrowser

        webbrowser.open(url)
        while proc.poll() is None:  # keep the server alive until the user quits this process
            time.sleep(1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true", help="start, verify health, stop, and exit")
    ap.add_argument("--no-window", action="store_true", help="start the server and print the URL (for testing)")
    a = ap.parse_args(argv)

    root = data_root()
    first = ensure_first_run(root)
    port = free_port()
    python = os.environ.get("ODIN_PYTHON") or sys.executable
    proc = start_server(root, port, python)
    install_shutdown_hooks(proc)
    try:
        ok = wait_healthy(port, proc)
        if a.self_test:
            print(json.dumps({"healthy": ok, "port": port, "first_run": bool(first), "data_root": str(root)}))
            return 0 if ok else 1
        if not ok:
            print("The server did not start; see", root / "logs" / "server.log", file=sys.stderr)
            return 1
        url = f"http://127.0.0.1:{port}"
        if a.no_window:
            print(url, flush=True)
            while proc.poll() is None:
                time.sleep(1)
            return 0
        run_window(url, proc)
        return 0
    finally:
        stop_server(proc)


if __name__ == "__main__":
    sys.exit(main())
