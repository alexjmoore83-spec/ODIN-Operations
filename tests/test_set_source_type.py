"""scripts/set_source_type.py: dry-run default, refuses protected DBs, narrow writes, audit trail."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import set_source_type as sst  # noqa: E402

from sqlalchemy import create_engine  # noqa: E402

from app.database.models import Base, Source  # noqa: E402


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "ops.db"
    e = create_engine(f"sqlite:///{p}")
    Base.metadata.create_all(e)
    c = sqlite3.connect(p)
    for name, st in (("Reuters", "csv_upload"), ("Local Blog", "rss_feed"), ("Social", "social_microblog")):
        c.execute("INSERT INTO sources (name, platform, source_type, collection_timestamp, publication_timestamp, metadata) "
                  "VALUES (?, 'x', ?, '2026-01-01', '2026-01-01', '{}')", (name, st))
    c.commit()
    c.close()
    e.dispose()
    return p


def _types(p):
    c = sqlite3.connect(p)
    try:
        return dict(c.execute("SELECT name, source_type FROM sources"))
    finally:
        c.close()


def test_dry_run_is_the_default_and_writes_nothing(db, capsys):
    assert sst.main(["--db", str(db), "--id", "1", "--type", "news"]) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert _types(db)["Reuters"] == "csv_upload"


def test_apply_changes_only_the_selected_source_and_writes_an_audit_line(db):
    assert sst.main(["--db", str(db), "--id", "1", "--type", "news", "--apply"]) == 0
    t = _types(db)
    assert t == {"Reuters": "news", "Local Blog": "rss_feed", "Social": "social_microblog"}
    rec = json.loads((db.parent / "source_type_changes.log").read_text().splitlines()[-1])
    assert rec["source_id"] == 1 and rec["from"] == "csv_upload" and rec["to"] == "news"


def test_name_like_selects_by_name(db):
    sst.main(["--db", str(db), "--name-like", "Reut", "--type", "wire_report", "--apply"])
    assert _types(db)["Reuters"] == "wire_report"


def test_never_changes_every_source_at_once(db):
    with pytest.raises(SystemExit, match="REFUSED"):
        sst.main(["--db", str(db), "--type", "news", "--apply"])
    assert set(_types(db).values()) == {"csv_upload", "rss_feed", "social_microblog"}


def test_unknown_type_is_rejected_by_argparse(db):
    with pytest.raises(SystemExit):
        sst.main(["--db", str(db), "--id", "1", "--type", "totally-made-up"])


@pytest.mark.parametrize("name", ["odin.db", "odin_production.db", "odin.db.bak"])
def test_protected_databases_are_refused(name):
    with pytest.raises(SystemExit, match="REFUSED"):
        sst.main(["--db", str(ROOT / "data" / name), "--list"])


def test_list_is_read_only(db, capsys):
    before = db.read_bytes()
    sst.main(["--db", str(db), "--list"])
    out = capsys.readouterr().out
    assert "Reuters" in out and "news" in out
    assert db.read_bytes() == before


def test_a_declared_news_type_makes_the_detector_exempt_that_source(db):
    from datetime import datetime, timedelta, timezone

    from app.network.coordination import detect_coordination_patterns

    text = "Prime Minister announces new energy agreement with neighbouring states after overnight talks in the capital"
    t0 = datetime(2026, 3, 1, 12, tzinfo=timezone.utc)
    mk = lambda i, a, st: {"id": i, "author": a, "text": text, "published_at": t0 + timedelta(seconds=i * 30), "source_type": st}
    undeclared = detect_coordination_patterns([mk(1, "a", "csv_upload"), mk(2, "b", "csv_upload")])
    assert set(undeclared["participating_accounts"]) == {"a", "b"}
    declared = detect_coordination_patterns([mk(1, "a", "news"), mk(2, "b", "wire_report")])
    assert declared["participating_accounts"] == [] and len(declared["syndication_groups"]) == 1
