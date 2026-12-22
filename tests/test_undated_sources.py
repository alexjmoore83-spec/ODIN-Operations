"""
Regression: sources that state no publication date.

Ingestion must store a non-null publication_timestamp (schema), so the scenario loader stores the
collection time and marks the appearance ``publication_date_known: false``. Previously every
range, ordering and propagation computation treated that placeholder as a real publication date
(found during the real-world scenario evaluation, 2026-10-11).
"""

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Document, DocumentAppearance, Evidence, Investigation, Source


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    src = Source(name="Outlet", platform="news_web", source_type="public_web")
    inv = Investigation(title="Real case", research_question="?")
    s.add_all([src, inv])
    s.flush()
    rows = [
        ("dated early", datetime(2026, 10, 7, 9, tzinfo=timezone.utc), datetime(2026, 10, 10, 20, tzinfo=timezone.utc), True, "wire"),
        ("dated later", datetime(2026, 10, 8, 9, tzinfo=timezone.utc), datetime(2026, 10, 10, 20, tzinfo=timezone.utc), True, "news_web"),
        # Undated: placeholder = collection time, which is LATER than everything else and on another platform.
        ("undated", datetime(2026, 10, 10, 21, tzinfo=timezone.utc), datetime(2026, 10, 10, 21, tzinfo=timezone.utc), False, "commentary_web"),
    ]
    for i, (text, pub, coll, known, platform) in enumerate(rows):
        d = Document(source_id=src.id, text=text, author=f"a{i}", platform=platform, url=f"https://x.test/{i}",
                     publication_timestamp=pub, collection_timestamp=coll, content_hash=f"{i:064d}")
        s.add(d)
        s.flush()
        meta = {"investigation_id": inv.id, "investigation_ids": [inv.id]}
        if not known:
            meta.update({"publication_date_known": False, "publication_date_substitute": "collected_at"})
        s.add(DocumentAppearance(document_id=d.id, source_id=src.id, author=d.author, platform=platform,
                                 publication_timestamp=pub, collection_timestamp=coll, raw_metadata=json.dumps(meta)))
        s.add(Evidence(evidence_id=f"EVID-{i + 1:06d}", investigation_id=inv.id, document_id=d.id, excerpt=text))
    s.commit()
    yield s, inv
    s.close()


def test_undated_ids_detected(session):
    from app.investigations.scoping import undated_document_ids

    s, _ = session
    ids = [d.id for d in s.query(Document).all()]
    undated = undated_document_ids(s, ids)
    assert len(undated) == 1
    assert s.get(Document, next(iter(undated))).text == "undated"


def test_scope_summary_publication_range_excludes_placeholder(session):
    from app.investigations.scoping import get_investigation_scope_summary

    s, inv = session
    summary = get_investigation_scope_summary(s, inv.id)
    assert summary["documents_publication_date_unknown"] == 1
    assert summary["publication_range"]["latest"].startswith("2026-10-08")
    assert summary["collection_range"]["latest"].startswith("2026-10-10T21")


def test_ui_records_and_timestamp_profile(session):
    from app.ui.chart_kit import docs_to_records, timestamp_profile

    s, _ = session
    records = docs_to_records(s.query(Document).order_by(Document.id).all())
    undated = [r for r in records if r["text"] == "undated"][0]
    assert undated["published_at"] is None and undated["publication_date_known"] is False
    prof = timestamp_profile(records)
    assert prof["publication_date_unknown"] == 1
    assert prof["pub_max"].startswith("2026-10-08")


def test_report_propagation_ignores_undated(session):
    from app.reporting.data_scope import propagation_section

    s, _ = session
    _, data = propagation_section(s.query(Document).all())
    platforms = json.dumps(data, default=str)
    assert "commentary_web" not in platforms


def test_home_getting_started_on_empty_database(tmp_path, monkeypatch):
    """Clean-install Home shows a welcome/getting-started panel and no fabricated metrics."""
    import subprocess, sys, os
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    db = tmp_path / "empty.db"
    subprocess.run([sys.executable, "-m", "alembic", "-x", f"db_url=sqlite:///{db}", "upgrade", "head"],
                   cwd=root, check=True, capture_output=True)
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from unittest.mock import patch
    import streamlit as st  # noqa: F401
    from streamlit.testing.v1 import AppTest

    script = f'''
import sys
sys.path.insert(0, {str(root)!r})
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.ui.dashboard import render_home_dashboard
from app.ui import context
from app.auth.models import Role, User
context.set_ui_user(User(username="admin", role=Role.ADMIN, password_hash="x", is_active=True))
s = sessionmaker(bind=create_engine("sqlite:///{db}"))()
render_home_dashboard(s)
'''
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert len(at.exception) == 0, [e.value for e in at.exception]
    html = " ".join(str(m.value) for m in at.markdown)
    assert "Welcome" in html and "NO INVESTIGATIONS YET" in html
    assert any("create a case" in b.label for b in at.button)


def test_home_theme_sample_never_uses_placeholder_as_publication(session):
    from app.ui.home_widgets import compute_theme_profile, describe_sample, load_theme_sample, theme_sample_key

    s, _ = session
    ids = [d.id for d in s.query(Document).all()]
    rows = load_theme_sample(s, ids, include_synthetic=True)
    undated = [r for r in rows if r[1].startswith("undated")]
    assert undated and undated[0][4] is None
    desc = describe_sample(rows)
    assert "2026-10-10T21" not in str(desc)
    compute_theme_profile.clear()
    themes = compute_theme_profile(theme_sample_key(rows), 72, tuple(rows))  # must not crash on None dates
    assert isinstance(themes, list)
