"""Operational backup tool: consistent, verified, refuses protected/overwrite, prunes only its own backups."""

from __future__ import annotations

import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backup_operational_db as bk  # noqa: E402


def _db(path: Path, rows=3, wal=False):
    c = sqlite3.connect(path)
    if wal:
        c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    c.execute("CREATE TABLE p (id INTEGER PRIMARY KEY, t_id INTEGER REFERENCES t(id))")
    c.executemany("INSERT INTO t (v) VALUES (?)", [(f"row{i}",) for i in range(rows)])
    c.commit()
    return c


def test_backup_is_consistent_verified_and_private(tmp_path):
    src = tmp_path / "ops.db"
    _db(src).close()
    dst = bk.backup(src, tmp_path / "b", keep=0)
    m = __import__("json").loads((dst.parent / "MANIFEST.json").read_text())
    assert m["verified"] and m["integrity_check"] == "ok" and m["foreign_key_violations"] == 0
    assert m["table_row_counts"] == {"p": 0, "t": 3}
    assert m["sha256"] == hashlib.sha256(dst.read_bytes()).hexdigest()
    assert (dst.parent / "SHA256SUMS.txt").read_text().split()[0] == m["sha256"]
    assert oct(dst.stat().st_mode & 0o777) == "0o600" and oct(dst.parent.stat().st_mode & 0o777) == "0o700"


def test_backup_includes_uncheckpointed_wal_content_while_the_source_is_open(tmp_path):
    src = tmp_path / "ops.db"
    live = _db(src, wal=True)
    live.execute("INSERT INTO t (v) VALUES ('written-after-open')")
    live.commit()  # lives in the -wal file; a raw `cp ops.db` would miss it
    assert (tmp_path / "ops.db-wal").exists()
    dst = bk.backup(src, tmp_path / "b", keep=0)
    c = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
    assert c.execute("SELECT COUNT(*) FROM t WHERE v='written-after-open'").fetchone()[0] == 1
    live.close()


def test_backup_does_not_modify_the_source(tmp_path):
    src = tmp_path / "ops.db"
    _db(src).close()
    before = hashlib.sha256(src.read_bytes()).hexdigest()
    bk.backup(src, tmp_path / "b", keep=0)
    assert hashlib.sha256(src.read_bytes()).hexdigest() == before
    assert not (tmp_path / "ops.db-wal").exists()


@pytest.mark.parametrize("name", ["odin.db", "odin_production.db", "odin.db.bak"])
def test_protected_reference_databases_are_refused(tmp_path, name):
    with pytest.raises(SystemExit, match="protected reference"):
        bk.backup(ROOT / "data" / name, tmp_path / "b", keep=0)
    assert not (tmp_path / "b").exists() or not list((tmp_path / "b").iterdir())


def test_missing_source_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="does not exist"):
        bk.backup(tmp_path / "nope.db", tmp_path / "b", keep=0)


def test_existing_backup_directory_is_never_overwritten(tmp_path, monkeypatch):
    src = tmp_path / "ops.db"
    _db(src).close()
    from datetime import datetime, timezone as tz

    class Fixed(datetime):
        @classmethod
        def now(cls, tz_=None):
            return datetime(2026, 1, 1, 0, 0, 0, tzinfo=tz.utc)

    monkeypatch.setattr(bk, "datetime", Fixed)
    bk.backup(src, tmp_path / "b", keep=0)
    with pytest.raises(SystemExit, match="already exists"):
        bk.backup(src, tmp_path / "b", keep=0)


def test_pruning_removes_only_older_backups_made_by_this_tool(tmp_path):
    src = tmp_path / "ops.db"
    _db(src).close()
    root = tmp_path / "b"
    root.mkdir()
    stranger = root / "my-own-notes"
    stranger.mkdir()
    (stranger / "keep.txt").write_text("x")
    old_foreign = root / (bk.PREFIX + "20000101T000000Z")  # right name but no MANIFEST => not ours
    old_foreign.mkdir()
    for i in range(1, 5):
        d = root / (bk.PREFIX + f"2025010{i}T000000Z")
        d.mkdir()
        (d / "MANIFEST.json").write_text("{}")
        (d / "x.db").write_bytes(b"old")
    bk.backup(src, root, keep=2)
    mine = sorted(p.name for p in root.iterdir() if p.name.startswith(bk.PREFIX) and (p / "MANIFEST.json").exists())
    assert len(mine) == 2, mine
    assert (stranger / "keep.txt").exists() and old_foreign.exists()


def test_a_copy_whose_contents_differ_from_the_source_is_reported_not_trusted(tmp_path, monkeypatch):
    """Simulate a faulty backup by making the post-copy verification see different row counts than the source."""
    src = tmp_path / "ops.db"
    _db(src).close()
    seen = []
    real = bk.counts

    def flaky(conn):
        seen.append(1)
        c = real(conn)
        if len(seen) == 2:  # the second call is the verification of the COPY
            c = dict(c, t=c["t"] + 1)
        return c

    monkeypatch.setattr(bk, "counts", flaky)
    with pytest.raises(SystemExit, match="FAILED VERIFICATION"):
        bk.backup(src, tmp_path / "b", keep=0)
    kept = list((tmp_path / "b").iterdir())
    assert kept, "a failed backup is kept for inspection, never silently discarded"


def test_main_appends_a_verifiable_audit_anchor_and_records_the_backup(tmp_path, monkeypatch, capsys):
    import json
    from sqlalchemy import create_engine
    from app.core import audit
    from app.database.models import Base
    from app.database.session import ensure_audit_triggers

    src = tmp_path / "ops.db"
    eng = create_engine(f"sqlite:///{src}")
    Base.metadata.create_all(eng)
    ensure_audit_triggers(eng)
    audit.record(eng, "test.seed", actor="tester")
    eng.dispose()
    monkeypatch.setattr(bk, "source_path", lambda: src)
    monkeypatch.setattr(sys, "argv", ["backup_operational_db.py", "--dest", str(tmp_path / "bks"), "--keep", "0"])
    assert bk.main() == 0
    out = capsys.readouterr().out
    assert "audit chain: intact" in out
    lines = (tmp_path / "bks" / bk.ANCHOR_FILENAME).read_text().splitlines()
    assert len(lines) == 1
    a = json.loads(lines[0])
    assert a["verified"] is True and a["count"] == 2 and len(a["head"]) == 64  # seed event + backup.create event
    assert oct((tmp_path / "bks" / bk.ANCHOR_FILENAME).stat().st_mode)[-3:] == "600"
    # The anchor really is checkable with the verifier CLI.
    import subprocess
    r = subprocess.run([sys.executable, str(Path(__file__).resolve().parent.parent / "scripts" / "audit_verify.py"),
                        "--db", str(src), "--anchor-file", str(tmp_path / "bks" / bk.ANCHOR_FILENAME)], capture_output=True, text=True)
    assert r.returncode == 0 and "consistent with stored anchor" in r.stdout, r.stdout + r.stderr
