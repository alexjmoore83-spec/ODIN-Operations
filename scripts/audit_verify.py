#!/usr/bin/env python3
"""
Verify and inspect the tamper-evident audit trail (read-only).

    python3 scripts/audit_verify.py                       # verify the chain of the configured operational database
    python3 scripts/audit_verify.py --tail 20             # also print the newest 20 events
    python3 scripts/audit_verify.py --anchor-file F       # compare against a previously stored anchor (detects truncation)
    python3 scripts/audit_verify.py --save-anchor F       # append the current head to F (store F OFF this machine)
    python3 scripts/audit_verify.py --db /path/to.db      # an explicit file (e.g. a backup copy)

Exit code 0 = chain intact (and consistent with the anchor, if given); 1 = tampering or anchor mismatch; 2 = cannot verify.
The database is opened read-only. Protected reference databases are refused.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text  # noqa: E402

from app.core import audit  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.startup_check import PROTECTED_NAMES  # noqa: E402


def resolve(db_arg):
    """Return a SQLite Path, or the string URL when the configured database is PostgreSQL."""
    if not db_arg:
        url = settings.resolved_database_url
        if url.startswith("postgresql"):
            return url
    if db_arg and db_arg.startswith("postgresql"):
        return db_arg
    if db_arg:
        p = Path(db_arg).expanduser().resolve()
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=None)
    ap.add_argument("--tail", type=int, default=0)
    ap.add_argument("--anchor-file", default=None)
    ap.add_argument("--save-anchor", default=None)
    a = ap.parse_args(argv)

    path = resolve(a.db)
    if isinstance(path, str):  # PostgreSQL: verify only issues SELECTs; the URL (with its password) is never printed
        eng = create_engine(path)
        label = "PostgreSQL (" + (eng.url.host or "?") + "/" + (eng.url.database or "?") + ")"
    else:
        eng = create_engine(f"sqlite:///file:{path}?mode=ro&uri=true")
        label = str(path)
    try:
        with eng.connect() as c:
            has_table = (
                c.execute(text("SELECT to_regclass('audit_events')")).scalar() is not None
                if eng.dialect.name == "postgresql"
                else c.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_events'")).first()
            )
            if not has_table:
                print(f"CANNOT VERIFY: {label} has no audit_events table (run the Alembic upgrade first)")
                return 2
        v = audit.verify(eng)
        print(f"database : {label}")
        print(f"events   : {v['count']}")
        print(f"head     : {v['head']}")
        if not v["ok"]:
            print(f"RESULT   : TAMPERING DETECTED at seq {v['first_bad_seq']}: {v['reason']}")
            return 1
        print("RESULT   : chain intact")
        rc = 0
        if a.anchor_file:
            anchors = [json.loads(l) for l in Path(a.anchor_file).read_text().splitlines() if l.strip()]
            if not anchors:
                print("ANCHOR   : file has no entries")
                return 2
            last = anchors[-1]
            with eng.connect() as c:
                row = c.execute(text("SELECT entry_hash FROM audit_events WHERE seq = :s"), {"s": last["count"]}).first()
            if last["count"] > v["count"] or (last["count"] > 0 and (row is None or row[0] != last["head"])):
                print(f"ANCHOR   : MISMATCH - the stored anchor (count {last['count']}, {last['at']}) is not a prefix of this chain "
                      "(rows were removed or rewritten)")
                rc = 1
            else:
                print(f"ANCHOR   : consistent with stored anchor of {last['at']} (count {last['count']})")
        if a.tail:
            for e in audit.events(eng, limit=a.tail):
                print(f"  #{e['seq']:<6} {e['ts']}  {e['actor']:<22} {e['action']:<26} {e['outcome']:<14} {e['target']}")
        if a.save_anchor:
            with open(a.save_anchor, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(audit.anchor(eng)) + "\n")
            print(f"anchor appended to {a.save_anchor} (keep this file somewhere the database owner cannot edit)")
        return rc
    finally:
        eng.dispose()


if __name__ == "__main__":
    sys.exit(main())
