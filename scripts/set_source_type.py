#!/usr/bin/env python3
"""
Declare what kind of publisher a Source is (owner question Q4).

The coordination detector exempts identical or near-identical text ONLY between sources that explicitly declare a
news/wire type. It never guesses from an account name or platform. Collection providers set 'news' for Google News
and GDELT; imports (RSS/CSV/JSON/file) record how data arrived, not who published it. This tool lets an analyst or
administrator state it deliberately, per source, with an audit trail.

    python3 scripts/set_source_type.py --list                         # sources, current type, document count
    python3 scripts/set_source_type.py --id 12 --id 15 --type news     # DRY RUN (default): shows what would change
    python3 scripts/set_source_type.py --id 12 --type news --apply     # applies; takes a verified backup first
    python3 scripts/set_source_type.py --name-like "Reuters" --type wire_report --apply

Safety: refuses the protected reference databases; DRY RUN unless --apply; takes a consistent verified backup of the
operational database before writing; only changes ``sources.source_type``; writes one audit line per change.
"""
from __future__ import annotations

import argparse, json, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.config import settings  # noqa: E402
from app.core.startup_check import PROTECTED_NAMES  # noqa: E402
from app.network.coordination import NEWS_SOURCE_TYPES  # noqa: E402

# 'news' types are the ones the detector treats as syndication-capable. Others are legitimate declarations that
# are deliberately NOT exempted.
ALLOWED = sorted(set(NEWS_SOURCE_TYPES) | {"social_microblog", "official_statement", "institutional_page", "forum", "blog",
                                           "government", "public_web", "research", "commentary"})


def db_path() -> Path:
    url = settings.resolved_database_url
    if not url.startswith("sqlite:///") or ":memory:" in url:
        raise SystemExit("REFUSED: the configured database is not a file-based SQLite database")
    p = Path(url[len("sqlite:///"):]).expanduser().resolve()
    if p in {(ROOT / "data" / n).resolve() for n in PROTECTED_NAMES}:
        raise SystemExit(f"REFUSED: {p.name} is a protected reference database")
    if not p.exists():
        raise SystemExit(f"REFUSED: {p} does not exist")
    return p


def select(conn, ids, name_like):
    q = ("SELECT s.id, s.name, s.platform, s.source_type, "
         "(SELECT COUNT(*) FROM documents d WHERE d.source_id = s.id) FROM sources s WHERE 1=1")
    args = []
    if ids:
        q += f" AND s.id IN ({','.join('?' * len(ids))})"
        args += ids
    if name_like:
        q += " AND s.name LIKE ?"
        args.append(f"%{name_like}%")
    return conn.execute(q + " ORDER BY s.id", args).fetchall()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--id", type=int, action="append", default=[])
    ap.add_argument("--name-like", default=None)
    ap.add_argument("--type", dest="new_type", choices=ALLOWED)
    ap.add_argument("--apply", action="store_true", help="write the change (default is a dry run)")
    ap.add_argument("--db", default=None, help="explicit database file (tests); default: the configured operational DB")
    a = ap.parse_args(argv)

    path = Path(a.db).resolve() if a.db else db_path()
    if a.db and path in {(ROOT / "data" / n).resolve() for n in PROTECTED_NAMES}:
        raise SystemExit("REFUSED: protected reference database")
    ro = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = select(ro, a.id, a.name_like)
    finally:
        ro.close()

    if a.list or not a.new_type:
        for sid, name, plat, st, n in rows:
            print(f"  #{sid:<4} {st or '(none)':<18} {plat or '':<14} docs={n:<4} {name}")
        print(f"{len(rows)} source(s). Detector treats these types as news/wire: {', '.join(sorted(NEWS_SOURCE_TYPES))}")
        return 0
    if not (a.id or a.name_like):
        raise SystemExit("REFUSED: give --id or --name-like (this tool never changes every source at once)")
    if not rows:
        print("no matching sources")
        return 1
    changes = [(sid, name, st) for sid, name, _p, st, _n in rows if st != a.new_type]
    for sid, name, old in changes:
        print(f"  {'WOULD CHANGE' if not a.apply else 'CHANGE'} #{sid} {name!r}: {old!r} -> {a.new_type!r}")
    if not changes:
        print("nothing to change")
        return 0
    if not a.apply:
        print("DRY RUN: nothing written. Re-run with --apply.")
        return 0

    if not a.db:  # operational DB: verified backup first
        import backup_operational_db as bk  # noqa: E402  (scripts/ is on sys.path when run as a script)
        dst = bk.backup(path, Path.home() / "ODIN_Backups", keep=14)
        print(f"backup before change: {dst}")
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            for sid, name, old in changes:
                conn.execute("UPDATE sources SET source_type = ? WHERE id = ?", (a.new_type, sid))
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        audit = Path(path).with_name("source_type_changes.log")
        with open(audit, "a", encoding="utf-8") as fh:
            for sid, name, old in changes:
                fh.write(json.dumps({"at": stamp, "source_id": sid, "name": name, "from": old, "to": a.new_type}) + "\n")
    finally:
        conn.close()
    from sqlalchemy import create_engine

    from app.core import audit as _audit

    eng = create_engine(f"sqlite:///{path}")
    try:
        for sid, name, old in changes:
            _audit.record(eng, "source.set_type", actor="system:set_source_type.py", target=f"source:{sid}",
                          details={"from": old, "to": a.new_type})
    finally:
        eng.dispose()
    print(f"applied {len(changes)} change(s); audit: {audit}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
