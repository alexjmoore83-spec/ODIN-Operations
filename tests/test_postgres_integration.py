"""
End-to-end behaviour on a REAL PostgreSQL server (skipped unless one is provided).

    docker run -d --name odin-pg -e POSTGRES_PASSWORD=throwaway -e POSTGRES_DB=odin -p 127.0.0.1:55432:5432 postgres:16-alpine
    pip install "psycopg[binary]"
    ODIN_PG_TEST_URL=postgresql+psycopg://postgres:throwaway@127.0.0.1:55432/odin python -m pytest tests/test_postgres_integration.py

The test creates and drops its own throwaway schema; it refuses non-loopback hosts. Nothing here touches the application's own database.
"""

from __future__ import annotations

import os
import uuid

import pytest

PG_URL = os.environ.get("ODIN_PG_TEST_URL", "")
pytestmark = pytest.mark.skipif(not PG_URL, reason="set ODIN_PG_TEST_URL to a disposable PostgreSQL server to run")


@pytest.fixture
def pg():
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import sessionmaker

    from app.database.models import Base

    u = make_url(PG_URL)
    assert u.host in ("127.0.0.1", "localhost", "::1"), "refusing a non-loopback PostgreSQL host in tests"
    schema = "t_" + uuid.uuid4().hex[:10]
    admin = create_engine(PG_URL)
    with admin.begin() as c:
        c.execute(text(f'CREATE SCHEMA "{schema}"'))
    eng = create_engine(PG_URL, connect_args={"options": f"-c search_path={schema}"})
    Base.metadata.create_all(eng)
    from app.database.session import ensure_audit_triggers

    ensure_audit_triggers(eng)  # no-op on PostgreSQL; documents that create_all alone does not install its triggers
    with eng.begin() as c:  # the Alembic migration is the source of the PG triggers; install the same objects for this schema
        c.execute(text("CREATE OR REPLACE FUNCTION audit_events_block() RETURNS trigger AS $$ BEGIN RAISE EXCEPTION 'audit_events is append-only'; END; $$ LANGUAGE plpgsql"))
        c.execute(text("CREATE TRIGGER audit_events_no_update BEFORE UPDATE OR DELETE ON audit_events FOR EACH ROW EXECUTE FUNCTION audit_events_block()"))
    s = sessionmaker(bind=eng)()
    try:
        yield s, eng
    finally:
        s.close()
        eng.dispose()
        with admin.begin() as c:
            c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _world(s):
    from app.core.security import compute_sha256
    from app.database.models import Document, Investigation, Source

    src = Source(name="Wire", platform="news", source_type="news", url="https://example.invalid/w")
    s.add(src)
    s.add_all([Investigation(id=1, title="Case one", research_question="Q1?", status="OPEN"),
               Investigation(id=2, title="Case two", research_question="Q2?", status="OPEN")])
    s.flush()
    txt = "Port authorities report anomalous routing changes for vessels near the strait."
    d = Document(source_id=src.id, title="t", text=txt, author="a", platform="news", url="https://example.invalid/1",
                 content_hash=compute_sha256(txt))
    s.add(d)
    s.commit()
    return d.id


def test_analyst_workflow_authorization_and_audit_on_postgresql(pg, monkeypatch):
    import app.database.session as sess_mod
    from app.auth.models import Role, User
    from app.core import audit
    from app.evidence.provenance import create_evidence_item, verify_evidence_integrity
    from app.investigations.workflow import approve_and_validate_finding, record_analyst_finding
    from app.reporting.analyst_report import generate_analyst_report

    s, eng = pg
    monkeypatch.setattr(sess_mod, "engine", eng)  # denials are recorded through the application's default engine
    doc_id = _world(s)
    admin = User(username="pgadmin", role=Role.ADMIN, password_hash="x")
    scoped = User(username="pganalyst", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=[2])

    ev = create_evidence_item(s, doc_id, "anomalous routing changes", investigation_id=1, user=admin)
    assert verify_evidence_integrity(s, ev.evidence_id)["verified"] is True
    f, ok, msg = record_analyst_finding(s, 1, f"Routing changed [{ev.evidence_id}].", [ev.evidence_id], user=admin)
    assert ok, msg

    # cross-case isolation: an analyst authorised only for case 2 cannot validate or even touch case 1
    _, ok, _ = approve_and_validate_finding(s, 1, f.id, user=scoped)
    assert not ok
    from app.investigations.access import InvestigationAccessDenied
    with pytest.raises(InvestigationAccessDenied):
        generate_analyst_report(s, 1, user=scoped)

    _, ok, msg = approve_and_validate_finding(s, 1, f.id, user=admin)
    assert ok, msg
    rep = generate_analyst_report(s, 1, user=admin)
    assert ev.evidence_id in rep["markdown"]

    acts = [(e["action"], e["actor"], e["outcome"]) for e in reversed(audit.events(s))]
    for expected in (("evidence.mint", "pgadmin", "ok"), ("finding.create", "pgadmin", "ok"), ("finding.validate", "pganalyst", "denied"),
                     ("authz.denied", "pganalyst", "denied"), ("finding.validate", "pgadmin", "ok"), ("report.generate", "pgadmin", "ok")):
        assert expected in acts, (expected, acts)
    assert audit.verify(s)["ok"]


def test_database_rejects_audit_tampering_on_postgresql(pg):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from app.core import audit

    s, eng = pg
    audit.record(eng, "t.event", actor="x", strict=True)
    for sql in ("UPDATE audit_events SET actor='m'", "DELETE FROM audit_events"):
        with pytest.raises(DBAPIError):
            with eng.begin() as c:
                c.execute(text(sql))
    assert audit.verify(s)["ok"] and audit.verify(s)["count"] == 1


def test_erasure_tombstones_on_postgresql_without_breaking_citations(pg):
    from app.auth.models import Role, User
    from app.core.erasure import ERASED_TEXT, erase
    from app.database.models import Document
    from app.evidence.provenance import create_evidence_item, verify_evidence_integrity

    s, _ = pg
    doc_id = _world(s)
    admin = User(username="pgadmin", role=Role.ADMIN, password_hash="x")
    ev = create_evidence_item(s, doc_id, "anomalous routing changes", investigation_id=1, user=admin)
    rep = erase(s, document_ids=[doc_id], apply=True)
    assert rep["documents_erased"] == 1 and rep["evidence_excerpts_erased"] == 1
    s.expire_all()
    assert s.get(Document, doc_id).text == ERASED_TEXT
    r = verify_evidence_integrity(s, ev.evidence_id)
    assert r["hash_status"] == "erased" and r["found"] is True
