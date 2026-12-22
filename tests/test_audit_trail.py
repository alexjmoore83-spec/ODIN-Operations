"""
Tamper-evident audit trail (app/core/audit.py).

Verifies on disposable file databases that:
  * the chain verifies and its head changes with every event;
  * editing, deleting, reordering or inserting a row is detected by ``verify`` (and edits/deletes are refused outright by
    the database triggers);
  * secrets passed in by mistake are redacted, and details are size-capped;
  * concurrent writers cannot fork the chain;
  * an audit failure never breaks the business operation (non-strict) but is raised for strict callers and counted;
  * the real service paths (login, logout, denial, evidence mint, finding create/validate, report export) write events
    with the right actor and without secrets.
"""

from __future__ import annotations

import sqlite3
import threading

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core import audit
from app.database.models import Base
from app.database.session import ensure_audit_triggers


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "audit.db"
    eng = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(eng)
    ensure_audit_triggers(eng)
    s = sessionmaker(bind=eng)()
    s.path = path
    try:
        yield s
    finally:
        s.close()
        eng.dispose()


def _raw(path):
    return sqlite3.connect(str(path))


# --------------------------------------------------------------------------- chain integrity

def test_empty_chain_verifies(db):
    v = audit.verify(db)
    assert v["ok"] and v["count"] == 0 and v["head"] == audit.GENESIS


def test_chain_verifies_and_head_advances(db):
    heads = []
    for i in range(5):
        assert audit.record(db, "test.event", actor="alice", target=f"t{i}", details={"i": i})
        heads.append(audit.verify(db)["head"])
    v = audit.verify(db)
    assert v["ok"] and v["count"] == 5
    assert len(set(heads)) == 5, "every event must change the head hash"
    assert audit.anchor(db)["head"] == heads[-1] and audit.anchor(db)["verified"] is True


def test_events_are_returned_newest_first_and_filterable(db):
    audit.record(db, "a.one", actor="x")
    audit.record(db, "b.two", actor="y")
    audit.record(db, "a.one", actor="z")
    ev = audit.events(db)
    assert [e["actor"] for e in ev] == ["z", "y", "x"]
    assert [e["actor"] for e in audit.events(db, action="a.one")] == ["z", "x"]


def test_database_triggers_refuse_update_and_delete(db):
    audit.record(db, "t.event", actor="alice")
    c = _raw(db.path)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("UPDATE audit_events SET actor='mallory' WHERE seq=1")
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("DELETE FROM audit_events WHERE seq=1")
    finally:
        c.close()
    assert audit.verify(db)["ok"]


def _bypass(path, sql):
    """Simulate an attacker with file access who drops the triggers first (what verify exists to catch)."""
    c = _raw(path)
    try:
        c.execute("DROP TRIGGER IF EXISTS audit_events_no_update")
        c.execute("DROP TRIGGER IF EXISTS audit_events_no_delete")
        c.execute(sql)
        c.commit()
    finally:
        c.close()


def _trigger_names(path):
    c = _raw(path)
    try:
        return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'")]
    finally:
        c.close()


def test_triggers_exist_with_expected_names(db):
    assert sorted(_trigger_names(db.path)) == ["audit_events_no_delete", "audit_events_no_update"]


@pytest.mark.parametrize(
    "sql, expect_seq",
    [
        ("UPDATE audit_events SET actor='mallory' WHERE seq=3", 3),                      # edited content
        ("UPDATE audit_events SET outcome='ok' WHERE seq=2", 2),                          # edited outcome
        ("DELETE FROM audit_events WHERE seq=3", 3),                                      # deleted middle row
        ("UPDATE audit_events SET prev_hash='%s' WHERE seq=4" % ("f" * 64), 4),            # forged link
    ],
)
def test_tampering_is_detected_even_when_triggers_are_bypassed(db, sql, expect_seq):
    for i in range(5):
        audit.record(db, "t.event", actor="alice", target=str(i), outcome="denied" if i == 1 else "ok")
    assert audit.verify(db)["ok"]
    _bypass(db.path, sql)
    v = audit.verify(db)
    assert not v["ok"]
    assert v["first_bad_seq"] == expect_seq, v


def test_truncation_of_the_tail_is_detected_against_an_external_anchor(db):
    """Deleting the LAST rows leaves a valid shorter chain; only an externally stored anchor can reveal it."""
    for i in range(4):
        audit.record(db, "t.event", actor="alice", target=str(i))
    anchored = audit.anchor(db)
    _bypass(db.path, "DELETE FROM audit_events WHERE seq=4")
    v = audit.verify(db)
    assert v["ok"], "a shorter chain is internally consistent (documented limitation)"
    assert v["head"] != anchored["head"] and v["count"] < anchored["count"], "the anchor exposes the truncation"


# --------------------------------------------------------------------------- content safety

def test_secrets_in_details_are_redacted_and_values_capped(db):
    secret = "sk-" + "A" * 40
    audit.record(db, "t.event", actor="alice", details={"note": f"api_key={secret}", "big": "x" * 10000, "n": 7})
    row = audit.events(db)[0]
    assert secret not in row["details"]
    assert len(row["details"]) < 2500
    assert '"n":7' in row["details"]


def test_actor_defaults_and_system_actor_labels():
    assert audit.actor_of(None) == "anonymous"
    assert audit.actor_of(None, True, "scheduler") == "system:scheduler"

    class U:
        username = "carol"

    assert audit.actor_of(U()) == "carol"


# --------------------------------------------------------------------------- failure handling

def test_audit_failure_does_not_break_the_caller_but_is_counted(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'no_table.db'}")  # audit_events table does not exist
    before = audit.audit_failures()
    assert audit.record(eng, "t.event", actor="alice") is None
    assert audit.audit_failures() == before + 1
    with pytest.raises(Exception):
        audit.record(eng, "t.event", actor="alice", strict=True)
    eng.dispose()


# --------------------------------------------------------------------------- concurrency

def test_concurrent_writers_do_not_fork_the_chain(tmp_path):
    path = tmp_path / "conc.db"
    eng = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(eng)
    ensure_audit_triggers(eng)
    errors = []

    def worker(n):
        try:
            for i in range(15):
                assert audit.record(eng, "t.concurrent", actor=f"w{n}", target=str(i)) is not None
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    s = sessionmaker(bind=eng)()
    v = audit.verify(s)
    s.close()
    eng.dispose()
    assert v["ok"] and v["count"] == 90, v


# --------------------------------------------------------------------------- service paths

@pytest.fixture
def app_db(tmp_path, monkeypatch):
    """Point the application's default engine at a disposable file database."""
    import app.database.session as sess

    eng = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    Base.metadata.create_all(eng)
    ensure_audit_triggers(eng)
    monkeypatch.setattr(sess, "engine", eng)
    s = sessionmaker(bind=eng)()
    try:
        yield s
    finally:
        s.close()
        eng.dispose()


def _actions(s):
    return [(e["action"], e["actor"], e["outcome"]) for e in reversed(audit.events(s))]


def test_login_logout_events_have_actor_and_no_secret(app_db, tmp_path):
    from app.auth.models import Role, User
    from app.auth.provider import LocalConfigAuthProvider
    from app.auth.service import AuthService
    from app.auth.password import hash_password

    pw = "Correct-Horse-9!"
    user = User(username="dana", role=Role.ANALYST, password_hash=hash_password(pw))
    svc = AuthService(provider=LocalConfigAuthProvider(users_override=[user]), secret_key="k" * 48, max_failed_attempts=3)
    bad = svc.login("dana", "WRONG-secret-guess")
    assert not bad.success
    ok = svc.login("dana", pw)
    assert ok.success
    assert svc.logout(ok.session.token)
    acts = _actions(app_db)
    assert ("auth.login", "dana", "failed") in acts
    assert ("auth.login", "dana", "ok") in acts
    assert ("auth.logout", "dana", "ok") in acts
    blob = repr(audit.events(app_db))
    assert pw not in blob and "WRONG-secret-guess" not in blob and ok.session.token not in blob
    assert audit.verify(app_db)["ok"]


def test_lockout_is_audited(app_db):
    from app.auth.models import Role, User
    from app.auth.provider import LocalConfigAuthProvider
    from app.auth.service import AuthService
    from app.auth.password import hash_password

    svc = AuthService(provider=LocalConfigAuthProvider(users_override=[User(username="eve", role=Role.ANALYST, password_hash=hash_password("Right-Pass-1!"))]),
                      secret_key="k" * 48, max_failed_attempts=2)
    svc.login("eve", "bad1")
    svc.login("eve", "bad2")
    svc.login("eve", "bad3")
    outcomes = [o for a, who, o in _actions(app_db) if a == "auth.login" and who == "eve"]
    assert outcomes == ["failed", "lockout_started", "locked"]


def test_authorization_denial_is_audited(app_db):
    from app.auth.models import Role, User
    from app.investigations.access import authorize_case_action

    scoped = User(username="frank", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=[1])
    assert authorize_case_action(scoped, 2, "attach evidence")
    assert authorize_case_action(scoped, 1, "attach evidence") is None
    ev = audit.events(app_db)
    assert len(ev) == 1 and ev[0]["action"] == "authz.denied" and ev[0]["actor"] == "frank"
    assert ev[0]["target"] == "investigation:2" and ev[0]["outcome"] == "denied"
    assert "no_case_access" in ev[0]["details"]


def _case_world(s):
    from app.core.security import compute_sha256
    from app.database.models import Document, Investigation, Source

    src = Source(name="Wire", platform="news", source_type="news", url="https://example.invalid/w")
    s.add(src)
    s.add(Investigation(id=1, title="Case", research_question="Q?", status="OPEN"))
    s.flush()
    text_ = "Port authorities report anomalous routing changes for vessels near the strait."
    d = Document(source_id=src.id, title="t", text=text_, author="a", platform="news", url="https://example.invalid/1",
                 content_hash=compute_sha256(text_))
    s.add(d)
    s.commit()
    return d.id


def test_evidence_finding_report_lifecycle_is_audited(app_db):
    from app.auth.models import Role, User
    from app.evidence.provenance import create_evidence_item
    from app.investigations.workflow import approve_and_validate_finding, record_analyst_finding
    from app.reporting.analyst_report import generate_analyst_report
    from app.reporting.executive_summary import generate_executive_brief

    doc_id = _case_world(app_db)
    admin = User(username="grace", role=Role.ADMIN, password_hash="x")
    ev = create_evidence_item(app_db, doc_id, "anomalous routing changes", investigation_id=1, user=admin)
    f, ok, msg = record_analyst_finding(app_db, 1, f"Routing changed [{ev.evidence_id}].", [ev.evidence_id], user=admin)
    assert ok, msg
    _, ok, msg = approve_and_validate_finding(app_db, 1, f.id, user=admin)
    assert ok, msg
    generate_analyst_report(app_db, 1, user=admin)
    generate_executive_brief(app_db, 1, user=admin)

    acts = [a for a, *_ in _actions(app_db)]
    for expected in ("evidence.mint", "finding.create", "finding.validate", "report.generate"):
        assert expected in acts, (expected, acts)
    assert acts.count("report.generate") == 2
    assert all(who == "grace" for a, who, _ in _actions(app_db))
    rep = [e for e in audit.events(app_db) if e["action"] == "report.generate"]
    assert all(len(__import__("json").loads(e["details"])["sha256"]) == 64 for e in rep)
    assert audit.verify(app_db)["ok"]


def test_denied_validation_is_audited_and_does_not_validate(app_db):
    from app.auth.models import Role, User
    from app.database.models import AnalyticFinding
    from app.investigations.workflow import approve_and_validate_finding, record_analyst_finding

    _case_world(app_db)
    admin = User(username="grace", role=Role.ADMIN, password_hash="x")
    analyst = User(username="heidi", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=[1])
    f, ok, _ = record_analyst_finding(app_db, 1, "A claim with no evidence.", [], user=admin)
    if not ok:  # service may refuse an evidence-free finding; the denial path is what matters here
        pytest.skip("evidence-free findings are refused by the service")
    _, ok, _ = approve_and_validate_finding(app_db, 1, f.id, user=analyst)
    assert not ok
    app_db.expire_all()
    assert app_db.get(AnalyticFinding, f.id).analyst_validated is False
    assert ("finding.validate", "heidi", "denied") in _actions(app_db)


def test_report_audit_failure_does_not_block_report(app_db, monkeypatch):
    from app.auth.models import Role, User
    from app.reporting.analyst_report import generate_analyst_report

    _case_world(app_db)
    monkeypatch.setattr(audit, "record", lambda *a, **k: None)  # simulate a failed (non-strict) audit write
    rep = generate_analyst_report(app_db, 1, user=User(username="ivan", role=Role.ADMIN, password_hash="x"))
    assert rep["report_type"] == "Analyst Report"
