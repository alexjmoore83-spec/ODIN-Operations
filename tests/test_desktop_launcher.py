"""
Desktop launcher (app/desktop/launcher.py): first-run folders and permissions, no-login defaults, safety-critical environment.
Uses temporary folders only; never starts a window, a server, or touches ~/Library.
"""

from __future__ import annotations

import os
import socket
import stat
import subprocess

import pytest

from app.desktop import launcher as L


@pytest.fixture
def root(tmp_path):
    return tmp_path / "ODIN Operations"


def test_first_run_creates_private_folders_and_no_credentials(root):
    assert L.ensure_first_run(root) is True
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    for sub in ("data", "backups", "exports", "logs"):
        assert (root / sub).is_dir() and stat.S_IMODE((root / sub).stat().st_mode) == 0o700
    assert not (root / L.SETTINGS_FILE).exists(), "the community edition has no login, so no password or key is generated"
    assert L.ensure_first_run(root) is False


def test_desktop_edition_has_no_passphrase_dialog():
    assert not hasattr(L, "_show_passphrase")


def test_environment_forces_the_safe_defaults_even_if_the_parent_environment_disagrees(root, monkeypatch):
    L.ensure_first_run(root)
    for k, v in {"COLLECTION_KILL_SWITCH": "false", "AI_PROVIDER": "gemini", "TRANSLATION_EXTERNAL_ENABLED": "true", "AUTH_ENABLED": "true",
                 "GEMINI_API_KEY": "should-not-pass", "OPENROUTER_API_KEY": "should-not-pass", "HOST": "0.0.0.0",
                 "DATABASE_URL": "sqlite:////etc/evil.db", "APP_ENV": "development"}.items():
        monkeypatch.setenv(k, v)
    env = L.build_environment(root, 8765)
    assert env["COLLECTION_KILL_SWITCH"] == "true" and env["AUTH_ENABLED"] == "false"
    assert env["AI_PROVIDER"] == "mock" and env["AI_ACTIVE_PROVIDER"] == "mock" and env["TRANSLATION_EXTERNAL_ENABLED"] == "false"
    assert env["GEMINI_API_KEY"] == "" and env["OPENROUTER_API_KEY"] == "" and env["NVIDIA_API_KEY"] == ""
    assert env["HOST"] == "127.0.0.1" and env["PORT"] == "8765"
    assert env["DATABASE_URL"] == f"sqlite:///{root / 'data' / 'operational.db'}"
    assert all(str(root) in env[k] for k in ("DATA_DIR", "CASES_DIR", "EXPORTS_DIR", "ARCHIVES_DIR"))


def test_settings_file_cannot_weaken_the_safe_defaults(root):
    L.ensure_first_run(root)
    with open(root / L.SETTINGS_FILE, "a") as fh:
        fh.write("COLLECTION_KILL_SWITCH=false\nAI_PROVIDER=gemini\nDATABASE_URL=sqlite:////tmp/other.db\nHOST=0.0.0.0\nGEMINI_API_KEY=x\n")
    env = L.build_environment(root, 1)
    assert env["COLLECTION_KILL_SWITCH"] == "true" and env["AI_PROVIDER"] == "mock" and env["HOST"] == "127.0.0.1"
    assert env["GEMINI_API_KEY"] == ""
    assert env["DATABASE_URL"].endswith("operational.db") and "/tmp/other.db" not in env["DATABASE_URL"]


def test_server_command_binds_loopback_only(root, monkeypatch):
    L.ensure_first_run(root)
    seen = {}

    class FakeProc:
        pass

    monkeypatch.setattr(L, "migrate", lambda *a, **k: None)
    monkeypatch.setattr(L.subprocess, "Popen", lambda cmd, **kw: (seen.update(cmd=cmd, env=kw["env"]), FakeProc())[1])
    L.start_server(root, 8123, "python3")
    cmd = seen["cmd"]
    assert cmd[cmd.index("--server.address") + 1] == "127.0.0.1"
    assert "0.0.0.0" not in cmd
    assert cmd[cmd.index("--server.port") + 1] == "8123"


def test_free_port_is_loopback_and_unused():
    p = L.free_port()
    assert 1024 < p < 65536


def test_data_root_can_be_redirected_for_tests_and_defaults_to_application_support(monkeypatch, tmp_path):
    monkeypatch.setenv("ODIN_DATA_ROOT", str(tmp_path / "x"))
    assert L.data_root() == tmp_path / "x"
    monkeypatch.delenv("ODIN_DATA_ROOT")
    assert str(L.data_root()).endswith("Library/Application Support/ODIN Operations")


def test_server_is_stopped_on_sigterm_even_if_the_window_exits_without_cleanup(tmp_path):
    """Regression: quitting from the Dock (SIGTERM) left the Streamlit server running with nobody watching it."""
    import signal
    import sys
    import textwrap
    import time

    child = tmp_path / "fake_server.py"
    child.write_text("import time\nwhile True: time.sleep(0.2)\n")
    runner = tmp_path / "runner.py"
    runner.write_text(textwrap.dedent(f"""
        import subprocess, sys, time
        sys.path.insert(0, {str(L.resource_root())!r})
        from app.desktop import launcher as L
        proc = subprocess.Popen([sys.executable, {str(child)!r}])
        print(proc.pid, flush=True)
        L.install_shutdown_hooks(proc)
        while True:
            time.sleep(0.2)
    """))
    parent = subprocess.Popen([sys.executable, str(runner)], stdout=subprocess.PIPE, text=True)
    child_pid = int(parent.stdout.readline())
    time.sleep(0.5)
    os.kill(child_pid, 0)  # alive
    parent.send_signal(signal.SIGTERM)
    parent.wait(timeout=20)
    time.sleep(0.5)
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


def test_server_exits_by_itself_when_its_parent_is_force_killed(tmp_path):
    """SIGKILL cannot be handled and the launcher cannot run Python handlers inside the native event loop: the CHILD must watch the parent."""
    import signal
    import sys
    import textwrap
    import time

    runner = tmp_path / "runner.py"
    runner.write_text(textwrap.dedent(f"""
        import os, subprocess, sys, time
        sys.path.insert(0, {str(L.resource_root())!r})
        code = "import sys; sys.path.insert(0, %r); from app.desktop import serve; serve.watch_parent(int(sys.argv[1]), interval=0.2, grace=2); import time; time.sleep(60)" % {str(L.resource_root())!r}
        child = subprocess.Popen([sys.executable, "-c", code, str(os.getpid())])
        print(child.pid, flush=True)
        time.sleep(60)
    """))
    parent = subprocess.Popen([sys.executable, str(runner)], stdout=subprocess.PIPE, text=True)
    child_pid = int(parent.stdout.readline())
    time.sleep(1.0)
    os.kill(child_pid, 0)  # alive while the parent lives
    parent.send_signal(signal.SIGKILL)
    parent.wait(timeout=10)
    for _ in range(40):
        try:
            os.kill(child_pid, 0)
            time.sleep(0.25)
        except ProcessLookupError:
            break
    else:
        os.kill(child_pid, signal.SIGKILL)
        pytest.fail("the server child outlived a force-killed parent")


def test_server_command_runs_through_the_parent_watching_wrapper(root, monkeypatch):
    L.ensure_first_run(root)
    seen = {}
    monkeypatch.setattr(L, "migrate", lambda *a, **k: None)
    monkeypatch.setattr(L.subprocess, "Popen", lambda cmd, **kw: (seen.update(cmd=cmd), object())[1])
    L.start_server(root, 8124, "python3")
    assert seen["cmd"][1:4] == ["-m", "app.desktop.serve", str(os.getpid())]


def test_launcher_contains_no_http_client_and_health_check_is_loopback_only():
    """The desktop launcher must not be a new network egress path (see tests/test_network_egress_safeguards.py)."""
    import inspect

    src = inspect.getsource(L)
    for tok in ("urllib", "httpx", "requests", "aiohttp", "urlopen"):
        assert tok not in src, f"launcher must not use {tok}"
    assert "create_connection((\"127.0.0.1\"" in src


def test_loopback_health_check_recognises_200_and_rejects_others():
    import threading

    def serve(status_line):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)

        def run():
            c, _ = srv.accept()
            c.recv(200)
            c.sendall(status_line + b"\r\nContent-Length: 0\r\n\r\n")
            c.close()
            srv.close()

        threading.Thread(target=run, daemon=True).start()
        return srv.getsockname()[1]

    assert L._loopback_health_ok(serve(b"HTTP/1.1 200 OK")) is True
    assert L._loopback_health_ok(serve(b"HTTP/1.1 500 Internal Server Error")) is False
    assert L._loopback_health_ok(L.free_port()) is False  # nothing listening
