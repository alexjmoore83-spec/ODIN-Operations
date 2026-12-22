"""
Server entry point for the desktop app: runs Streamlit and EXITS BY ITSELF when the launcher that started it is gone.

Why: the launcher spends its life inside the native window's event loop, where Python cannot run signal handlers, and a force-quit
(SIGKILL) cannot be handled at all. Relying on the launcher to clean up therefore leaves a server running, still holding an
authenticated session and an open database, with nobody watching it. The child watches its parent instead.

    python -m app.desktop.serve <parent_pid> <streamlit arguments...>
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time


def _parent_alive(parent_pid: int) -> bool:
    if os.getppid() != parent_pid:  # re-parented (to launchd, pid 1) as soon as the parent dies
        return False
    try:
        os.kill(parent_pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def watch_parent(parent_pid: int, interval: float = 1.0, grace: float = 5.0) -> threading.Thread:
    def _run() -> None:
        while _parent_alive(parent_pid):
            time.sleep(interval)
        try:
            os.kill(os.getpid(), signal.SIGTERM)  # let Streamlit shut down cleanly
        except Exception:
            pass
        time.sleep(grace)
        os._exit(0)  # clean shutdown did not finish in time: do not linger

    t = threading.Thread(target=_run, name="parent-watch", daemon=True)
    t.start()
    return t


def main(argv: list[str]) -> int:
    if len(argv) < 2 or not argv[0].isdigit():
        print("usage: python -m app.desktop.serve <parent_pid> <streamlit args...>", file=sys.stderr)
        return 2
    watch_parent(int(argv[0]))
    from streamlit.web import cli

    sys.argv = ["streamlit", *argv[1:]]
    return int(cli.main() or 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
