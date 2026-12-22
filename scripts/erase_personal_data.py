#!/usr/bin/env python3
"""
Erase personal data by tombstoning (see app/core/erasure.py for exactly what changes and what does not).

    python3 scripts/erase_personal_data.py --author somehandle                 # DRY RUN (default): counts + residual references
    python3 scripts/erase_personal_data.py --doc-id 12 --doc-id 15             # select by document id
    python3 scripts/erase_personal_data.py --author somehandle --apply --reason "<ticket>" --confirm operational.db

Safety:
  * DRY RUN unless --apply. The dry run executes the real statements and rolls back, so it reports what apply would do.
  * --apply also needs --reason and --confirm <database file name>, so it cannot be triggered by accident or by pasted example text.
  * Refuses the protected reference databases, and any database another process has open (stop the portal first).
  * --apply takes a verified backup first (the backup still contains the data: see the closing report).
  * Uses SQLite secure_delete, checkpoints the WAL and VACUUMs so erased text is not left in free pages.
  * Writes one `data.erase` audit event: the reason, counts and a short hash of the handle, never the handle.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.core import audit  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.erasure import ErasureRefused, erase, handle_fingerprint  # noqa: E402
from app.core.startup_check import PROTECTED_NAMES  # noqa: E402

BACKUP_ROOT = Path.home() / "ODIN_Backups"


def resolve_db(arg):
    if arg:
        p = Path(arg).expanduser().resolve()
    else:
        url = settings.resolved_database_url
        if not url.startswith("sqlite:///") or ":memory:" in url:
            raise SystemExit("REFUSED: the configured database is not a file-based SQLite database")
        p = Path(url[len("sqlite:///"):]).expanduser().resolve()
    if p in {(ROOT / "data" / n).resolve() for n in PROTECTED_NAMES}:
        raise SystemExit(f"REFUSED: {p.name} is a protected reference database")
    if not p.exists():
        raise SystemExit(f"REFUSED: {p} does not exist")
    return p


def other_processes_using(path: Path):
    """PIDs (other than this one) that have the database or its WAL open. None = cannot tell."""
    if not shutil.which("lsof"):
        return None
    me = str(__import__("os").getpid())
    pids = set()
    for f in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        if not f.exists():
            continue
        r = subprocess.run(["lsof", "-t", str(f)], capture_output=True, text=True)
        pids |= {p for p in r.stdout.split() if p and p != me}
    return sorted(pids)


def backups_older_than_now():
    if not BACKUP_ROOT.exists():
        return []
    return sorted(p.name for p in BACKUP_ROOT.iterdir() if p.is_dir() and p.name.startswith("ops-backup-"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=None, help="explicit database file (tests); default: the configured operational DB")
    ap.add_argument("--author", default=None)
    ap.add_argument("--doc-id", type=int, action="append", default=[])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--reason", default="", help="reference for the audit record (ticket / request id); required with --apply")
    ap.add_argument("--confirm", default="", help="type the database FILE NAME (e.g. operational.db) to confirm --apply; guards against an accidental run")
    ap.add_argument("--backup-dir", default=str(BACKUP_ROOT), help=argparse.SUPPRESS)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    a = ap.parse_args(argv)

    path = resolve_db(a.db)
    if a.apply and not a.reason.strip():
        raise SystemExit("REFUSED: --apply requires --reason (a request or ticket reference for the audit record)")

    if a.apply and a.confirm != path.name:
        raise SystemExit(f"REFUSED: --apply must be confirmed by passing --confirm {path.name} (the exact database file name). Nothing was changed.")

    users = other_processes_using(path)
    if users is None:
        raise SystemExit("REFUSED: cannot check whether the database is in use (lsof missing). Stop the portal and API, then retry on a host with lsof.")
    if users:
        raise SystemExit(f"REFUSED: the database is open in process(es) {', '.join(users)}. Stop the portal first: sh scripts/portal.sh stop")

    if a.apply:
        import backup_operational_db as bk
        dst = bk.backup(path, Path(a.backup_dir), keep=0)
        print(f"verified backup taken first (it still contains the data): {dst}")

    eng = create_engine(f"sqlite:///{path}")

    @event.listens_for(eng, "connect")
    def _pragma(dbapi_conn, _rec):
        dbapi_conn.execute("PRAGMA secure_delete=ON")

    Session = sessionmaker(bind=eng)
    s = Session()
    try:
        try:
            rep = erase(s, author=a.author, document_ids=a.doc_id, apply=a.apply)
        except ErasureRefused as e:
            raise SystemExit(f"REFUSED: {e}")
    finally:
        s.close()

    if a.apply:
        audit.record(eng, "data.erase", actor="system:erase_personal_data.py", target="documents",
                     details={"reason": a.reason.strip()[:200], "selector": json.dumps(rep["selector"], sort_keys=True),
                              "documents_erased": rep["documents_erased"], "evidence_excerpts_erased": rep["evidence_excerpts_erased"],
                              "appearances_scrubbed": rep["appearances_scrubbed"], "entities_anonymised": rep["entities_anonymised"]},
                     strict=True)
    eng.dispose()

    if a.apply:
        c = sqlite3.connect(str(path))
        try:
            c.execute("PRAGMA secure_delete=ON")
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            c.execute("VACUUM")
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            c.close()

    if a.json:
        print(json.dumps(rep, indent=2, default=str))
        return 0

    print(("APPLIED" if a.apply else "DRY RUN (nothing written)") + f": selector fingerprint {rep['selector']['fingerprint']}")
    for k in ("documents_matched", "documents_already_erased", "documents_erased", "appearances_scrubbed", "evidence_excerpts_erased",
              "translations_erased", "entity_mentions_deleted", "entities_anonymised", "watchlist_matches_cleared"):
        print(f"  {k:<28} {rep.get(k)}")
    if rep["document_ids_not_found"]:
        print(f"  document ids not found: {rep['document_ids_not_found']}")
    res = rep.get("residual_references")
    if res:
        print("\nRESIDUAL REFERENCES (not changed; review by hand):")
        for col, info in sorted(res.items()):
            print(f"  {col}: {info['rows']} row(s), ids {info['ids']}")
    elif res is not None:
        print("\nno residual references to the handle found in any text column (audit trail excluded)")
    if a.apply:
        olds = backups_older_than_now()
        print(f"\nNOT ERASED: {len(olds)} backup(s) under {BACKUP_ROOT} (including the one just taken) still contain the data, as may logs and a running "
              "portal's memory. Decide with your data-protection owner whether those must be destroyed; this tool never deletes backups.")
        print("Re-collecting the same article would add a new source appearance naming the author again; the erased document text stays erased.")
        print("Verify: python3 scripts/audit_verify.py")
    else:
        print("\nRe-run with --apply --reason <ticket> to make these changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
