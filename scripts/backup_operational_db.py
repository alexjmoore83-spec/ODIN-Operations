#!/usr/bin/env python3
"""
Consistent, verified backup of the ACTIVE operational database (safe while the portal is running).

* Uses SQLite's online backup API, so the copy is transactionally consistent even with a WAL file present
  (never a raw ``cp`` of a live database).
* Refuses the protected reference databases, and refuses to overwrite an existing backup.
* Verifies the copy: ``PRAGMA integrity_check`` ok, ``foreign_key_check`` clean, identical table row counts,
  and records the SHA-256. Writes ``SHA256SUMS.txt`` and a small ``MANIFEST.json`` next to the copy.
* Keeps the newest ``--keep`` backups (default 14) and removes only the OLDER ones it created itself, never
  anything else. Deletion can be disabled with ``--keep 0``.
* Reads the target from ``DATABASE_URL`` (the same source the portal uses). No network.

    python3 scripts/backup_operational_db.py                    # backs up the configured DB
    python3 scripts/backup_operational_db.py --dest ~/ODIN_Backups --keep 14
"""
from __future__ import annotations

import argparse, hashlib, json, os, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.config import settings  # noqa: E402
from app.core.startup_check import PROTECTED_NAMES  # noqa: E402

PREFIX = "ops-backup-"
ANCHOR_FILENAME = "audit_anchors.jsonl"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for c in iter(lambda: fh.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def counts(conn: sqlite3.Connection) -> dict:
    tabs = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tabs}


def source_path() -> Path:
    url = settings.resolved_database_url
    if not url.startswith("sqlite:///") or ":memory:" in url:
        raise SystemExit("REFUSED: the configured database is not a file-based SQLite database")
    return Path(url[len("sqlite:///"):]).expanduser().resolve()


def backup(src: Path, dest_root: Path, keep: int) -> Path:
    protected = {(ROOT / "data" / n).resolve() for n in PROTECTED_NAMES}
    if src in protected:
        raise SystemExit(f"REFUSED: {src.name} is a protected reference database; this tool backs up the OPERATIONAL database")
    if not src.exists():
        raise SystemExit(f"REFUSED: {src} does not exist")
    dest_root = dest_root.expanduser().resolve()
    dest_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    out_dir = dest_root / (PREFIX + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    if out_dir.exists():
        raise SystemExit(f"REFUSED: {out_dir} already exists (never overwritten)")
    out_dir.mkdir(mode=0o700)
    dst = out_dir / src.name

    # Source opened READ-ONLY; the backup API takes a consistent snapshot.
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
        d.commit()
        src_counts = counts(s)
    finally:
        d.close()
        s.close()
    os.chmod(dst, 0o600)

    v = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
    try:
        integrity = [r[0] for r in v.execute("PRAGMA integrity_check")]
        fk = v.execute("PRAGMA foreign_key_check").fetchall()
        dst_counts = counts(v)
    finally:
        v.close()
    problems = []
    if integrity != ["ok"]:
        problems.append(f"integrity_check: {integrity[:3]}")
    if fk:
        problems.append(f"foreign_key_check violations: {len(fk)}")
    if src_counts != dst_counts:
        problems.append("row counts differ between source snapshot and copy")
    digest = sha256(dst)
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": str(src), "backup": str(dst), "sha256": digest, "bytes": dst.stat().st_size,
        "integrity_check": integrity[0] if integrity else None, "foreign_key_violations": len(fk),
        "table_row_counts": dst_counts, "verified": not problems, "problems": problems,
    }
    (out_dir / "SHA256SUMS.txt").write_text(f"{digest}  {dst.name}\n")
    (out_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2))
    os.chmod(out_dir / "SHA256SUMS.txt", 0o600)
    os.chmod(out_dir / "MANIFEST.json", 0o600)
    if problems:
        raise SystemExit("BACKUP FAILED VERIFICATION: " + "; ".join(problems) + f" (kept for inspection: {out_dir})")

    if keep > 0:
        mine = sorted(p for p in dest_root.iterdir() if p.is_dir() and p.name.startswith(PREFIX) and (p / "MANIFEST.json").exists())
        for old in mine[:-keep]:
            for f in old.iterdir():
                f.unlink()
            old.rmdir()
    return dst


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", default=str(Path.home() / "ODIN_Backups"))
    ap.add_argument("--keep", type=int, default=14, help="keep the newest N backups made by this tool (0 = never delete)")
    a = ap.parse_args()
    src = source_path()
    dst = backup(src, Path(a.dest), a.keep)
    m = json.loads((dst.parent / "MANIFEST.json").read_text())
    if "audit_events" in m.get("table_row_counts", {}):
        from sqlalchemy import create_engine

        from app.core import audit

        eng = create_engine(f"sqlite:///{src}")
        try:
            audit.record(eng, "backup.create", actor="system:backup_operational_db.py", target=dst.name,
                         details={"sha256": m["sha256"], "integrity": m["integrity_check"]})
            # Append the chain head to a local anchors file. It lives next to the backups, i.e. on the SAME disk, so it
            # exposes database-only tampering and truncation but NOT a rewrite of the whole disk: copy the file off-host.
            anchor = audit.anchor(eng)
            anchors = dst.parent.parent / ANCHOR_FILENAME
            with open(anchors, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(anchor) + "\n")
            os.chmod(anchors, 0o600)
            print(f"  audit chain: {'intact' if anchor['verified'] else 'TAMPERING DETECTED'}, {anchor['count']} events; anchor appended to {anchors}")
            if not anchor["verified"]:
                print("WARNING: the audit chain failed verification. Run scripts/audit_verify.py and investigate.", file=sys.stderr)
        finally:
            eng.dispose()
    print(f"backup OK: {dst}\n  sha256 {m['sha256']}\n  integrity {m['integrity_check']}, FK violations {m['foreign_key_violations']}, tables {len(m['table_row_counts'])}, rows {sum(m['table_row_counts'].values())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
