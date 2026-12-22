#!/usr/bin/env python3
"""
OPTION 1: create a NEW, EMPTY operational SQLite database at Alembic head.

Usage:
    python3 scripts/create_clean_operational_db.py --target /abs/path/clean_operational.db
    python3 scripts/create_clean_operational_db.py --target data/odin_operational.db   # NEW file in data/ only

Safety:
  * refuses existing files, the three original databases (and sidecars), anything inside ``backups/`` or
    ``~/ODIN_Backups``, and any path inside ``data/`` other than a NEW, explicitly named ``data/<name>.db``;
  * runs ``alembic -x db_url=sqlite:///<abs target> upgrade head`` in a subprocess whose environment also points
    DATABASE_URL/DATA_DIR at the target / a scratch directory, so nothing can fall back to data/odin.db;
  * verifies: every model table exists, every table has 0 rows except ``alembic_version`` (= repo head),
    schema matches app/database/models.py, PRAGMA integrity_check / foreign_key_check;
  * records SHA-256 of the original databases before/after;
  * prints the new file's SHA-256 and the ``DATABASE_URL=...`` line to use. ``.env`` is NOT read or edited.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import operational_inventory as inv  # noqa: E402
from scripts.db_integrity_audit import (  # noqa: E402
    expected_alembic_heads,
    load_expected_schema,
    schema_diff,
    sha256_file,
)


class CreateRefused(RuntimeError):
    pass


def run_alembic_upgrade(target: Path) -> Dict[str, Any]:
    url = f"sqlite:///{target}"
    scratch = Path(tempfile.mkdtemp(prefix="odin_clean_db_env_"))
    env = dict(os.environ)
    env.update({
        "DATABASE_URL": url,  # fallback in alembic/env.py can only ever resolve to the target
        "DATA_DIR": str(scratch / "data"), "SAMPLE_DIR": str(scratch / "sample"),
        "SYNTHETIC_DIR": str(scratch / "synthetic"), "CASES_DIR": str(scratch / "cases"),
        "EXPORTS_DIR": str(scratch / "exports"), "ARCHIVES_DIR": str(scratch / "archives"),
        "APP_ENV": "development",
    })
    cmd = [sys.executable, "-m", "alembic", "-c", str(REPO_ROOT / "alembic.ini"), "-x", f"db_url={url}",
           "upgrade", "head"]
    res = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=300)
    return {"command": " ".join(cmd[1:]).replace(sys.executable, "python3"), "returncode": res.returncode,
            "output_tail": (res.stdout + res.stderr).strip().splitlines()[-8:]}


def verify_clean_db(target: Path) -> Dict[str, Any]:
    conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        rows = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
        expected = load_expected_schema() or {}
        missing = sorted(set(expected) - set(tables)) if "error" not in expected else ["<models import failed>"]
        version = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")] \
            if "alembic_version" in tables else []
        heads = expected_alembic_heads()
        integrity = [r[0] for r in conn.execute("PRAGMA integrity_check")]
        fk = conn.execute("PRAGMA foreign_key_check").fetchall()
        diff = schema_diff(conn, expected)
    finally:
        conn.close()
    non_empty = {t: n for t, n in rows.items() if n and t != "alembic_version"}
    out = {
        "tables": len(tables), "model_tables_expected": len(expected), "missing_model_tables": missing,
        "row_counts": rows, "non_empty_data_tables": non_empty,
        "alembic_version": version, "repo_heads": heads, "at_head": sorted(version) == heads,
        "integrity_check": "ok" if integrity == ["ok"] else integrity, "foreign_key_check_violations": len(fk),
        "schema_matches_models": diff.get("clean"),
    }
    out["pass"] = (not missing and not non_empty and out["at_head"] and out["integrity_check"] == "ok"
                   and not fk and bool(diff.get("clean")) and rows.get("alembic_version") == 1)
    return out


def create_clean_db(target_arg: os.PathLike | str) -> Dict[str, Any]:
    target = inv.check_write_target(target_arg, purpose="clean operational DB", allow_new_file_in_data=True)
    if not inv._within(target, inv._norm(inv.DATA_DIR)):
        target.parent.mkdir(parents=True, exist_ok=True)
    elif not target.parent.is_dir():
        raise CreateRefused(f"{target.parent} does not exist")
    originals_before = inv.originals_state()
    report: Dict[str, Any] = {"tool": "scripts/create_clean_operational_db.py",
                              "started_at_utc": datetime.now(timezone.utc).isoformat(), "target": str(target)}
    report["alembic"] = run_alembic_upgrade(target)
    if report["alembic"]["returncode"] != 0 or not target.exists():
        raise CreateRefused(f"alembic upgrade failed: {report['alembic']['output_tail']}")
    for s in inv.SIDECAR_SUFFIXES:
        if Path(str(target) + s).exists() and Path(str(target) + s).stat().st_size:
            report.setdefault("sidecars", []).append(s)
    report["verification"] = verify_clean_db(target)
    report["sha256"] = sha256_file(target)
    report["size_bytes"] = target.stat().st_size
    report["env_line"] = f"DATABASE_URL=sqlite:///{target}"
    originals_after = inv.originals_state()
    report["originals_preservation"] = {"before": originals_before, "after": originals_after,
                                        "unchanged": originals_before == originals_after}
    report["pass"] = report["verification"]["pass"] and report["originals_preservation"]["unchanged"]
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", required=True, type=Path, help="NEW database file to create")
    ap.add_argument("--json-out", type=Path, default=None, help="optional JSON report path (must be outside data/)")
    args = ap.parse_args(argv)
    try:
        json_out = inv.check_write_target(args.json_out, purpose="creator report", must_not_exist=False) \
            if args.json_out else None
        report = create_clean_db(args.target)
    except (inv.UnsafeTargetError, CreateRefused) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    v = report["verification"]
    print(f"created {report['target']}")
    print(f"alembic_version={v['alembic_version']} at_head={v['at_head']} tables={v['tables']} "
          f"non_empty_data_tables={v['non_empty_data_tables'] or 'none'}")
    print(f"integrity_check={v['integrity_check']} foreign_key_check_violations={v['foreign_key_check_violations']} "
          f"schema_matches_models={v['schema_matches_models']}")
    print(f"sha256={report['sha256']}")
    print(f"originals unchanged: {report['originals_preservation']['unchanged']}")
    print("\nTo point the portal at it, put this line in .env yourself (not done by this script):")
    print(f"  {report['env_line']}")
    if json_out:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
