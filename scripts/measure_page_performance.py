"""
Measure server-side render time of every page with Streamlit AppTest (in-process, no browser).

Safety: runs against a DISPOSABLE COPY of the source database (default data/odin.db) in a temp
directory; the original file is only read. Mock AI, kill switch engaged, auth enabled with a
throwaway in-process admin session.

Usage: python3 scripts/measure_page_performance.py [--inv 3] [--runs 2] [--json-out PATH]
Reports cold (first render, empty caches) and warm (subsequent render) wall-clock seconds and
process peak RSS. These are server-side script timings only — they exclude browser layout,
network transfer and Plotly client rendering.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PAGES = ["home", "workspace", "collection", "investigations", "evidence", "narratives", "networks",
         "propagation", "geospatial", "osint", "ai_analyst", "reports", "settings"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-db", default=str(ROOT / "data" / "odin.db"))
    ap.add_argument("--inv", type=int, default=None)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="odin_perf_"))
    db = tmp / "perf_copy.db"
    shutil.copy2(args.source_db, db)
    os.environ.update({
        "DATABASE_URL": f"sqlite:///{db}", "DATA_DIR": str(tmp), "ARCHIVES_DIR": str(tmp / "archives"),
        "CASES_DIR": str(tmp / "cases"), "EXPORTS_DIR": str(tmp / "exports"), "SAMPLE_DIR": str(tmp / "s"),
        "SYNTHETIC_DIR": str(tmp / "y"), "APP_ENV": "development", "AUTH_ENABLED": "true",
        "AUTH_SECRET_KEY": "perf-only-key-0000000000000000000000000000", "AI_PROVIDER": "mock",
        "AI_ROUTING_MODE": "specific", "AI_ACTIVE_PROVIDER": "mock", "COLLECTION_KILL_SWITCH": "true",
        "ODIN_ALLOW_EXTERNAL_CREDENTIAL_DISCOVERY": "false", "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "",
        "NVIDIA_API_KEY": "", "AUTH_USERS_JSON": "", "AUTH_ADMIN_PASSWORD_HASH": "",
        "AUTH_ANALYST1_PASSWORD_HASH": "", "AUTH_ANALYST2_PASSWORD_HASH": "", "AUTH_ANALYST3_PASSWORD_HASH": "",
    })
    sys.path.insert(0, str(ROOT))
    from streamlit.testing.v1 import AppTest

    from app.auth.models import Role, User
    from app.auth.streamlit_auth import get_auth_service
    from app.database.models import Document

    svc = get_auth_service()
    admin = User(username="perf_admin", role=Role.ADMIN, password_hash="x", is_active=True)
    svc.provider._users["perf_admin"] = admin
    token = svc.create_session(admin).token

    results = []
    try:
        for slug in PAGES:
            times, errors = [], []
            for _ in range(args.runs):
                at = AppTest.from_file(str(ROOT / "app" / "main.py"), default_timeout=300)
                at.query_params["nav"] = slug
                if args.inv:
                    at.query_params["inv"] = str(args.inv)
                at.session_state["auth_token"] = token
                t0 = time.perf_counter()
                at.run()
                times.append(round(time.perf_counter() - t0, 3))
                errors.extend(str(e.value)[:200] for e in at.exception)
                rendered = len(at.sidebar.radio) > 0
                if not rendered:
                    errors.append("login gate shown — page did not render (invalid session)")
            results.append({"page": slug, "cold_s": times[0], "warm_s": min(times[1:]) if len(times) > 1 else None,
                            "rendered": rendered, "exceptions": errors})
            print(f"{slug:<15} cold {times[0]:>6.2f}s  warm {results[-1]['warm_s'] if results[-1]['warm_s'] is not None else '-':>6}s  exceptions {len(errors)}")
        from app.database.session import SessionLocal

        s = SessionLocal()
        n_docs = s.query(Document).count()
        s.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
    report = {
        "dataset": {"source": Path(args.source_db).name + " (disposable copy)", "documents": n_docs, "investigation": args.inv},
        "environment": {"python": platform.python_version(), "machine": platform.machine(), "system": platform.system()},
        "method": "Streamlit AppTest in-process render; wall-clock per full script run; warm = best of subsequent runs.",
        "peak_rss_mb": round(rss_mb, 1),
        "pages": results,
    }
    print(f"documents={n_docs} peak_rss_mb={report['peak_rss_mb']}")
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
