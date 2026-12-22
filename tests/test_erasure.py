"""
Personal-data erasure by tombstoning (app/core/erasure.py, scripts/erase_personal_data.py).

Disposable databases and synthetic people only. Verifies what changes, what must NOT change, idempotence, refusals,
how citations/reports/AI-index/coordination treat tombstones afterwards, the audit record, and that the CLI refuses
protected or in-use databases.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app.core import audit
from app.core.erasure import ERASED_EXCERPT, ERASED_TEXT, ErasureRefused, erase, handle_fingerprint
from app.core.security import compute_sha256
from app.database.models import (
    AnalyticFinding, Base, Document, DocumentAppearance, DocumentTranslation, Entity, EntityMention, Evidence,
    Investigation, Source,
)
from app.database.session import ensure_audit_triggers

ROOT = Path(__file__).resolve().parent.parent
SUBJECT = "@Jane_Doe_Example"        # synthetic person
OTHER = "bob_bystander"

T_SUBJECT = "Subject wrote this: port closures announced by Jane Doe Example today."
T_OTHER = "Bystander wrote an unrelated note about customs rules and container terminals."
T_REPOST = "Repost of the subject text by someone else with extra words about harbour traffic."


@pytest.fixture
def world(tmp_path):
    path = tmp_path / "erase.db"
    eng = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(eng)
    ensure_audit_triggers(eng)
    s = sessionmaker(bind=eng)()
    src = Source(name="Social", platform="social", source_type="public_web", url="https://example.invalid/s")
    s.add(src)
    s.add(Investigation(id=1, title="Harbour case", research_question="What changed?", status="OPEN"))
    s.flush()

    def doc(text_, author, url):
        d = Document(source_id=src.id, title=text_[:30], text=text_, author=author, platform="social", url=url,
                     content_hash=compute_sha256(text_))
        s.add(d)
        s.flush()
        s.add(DocumentAppearance(document_id=d.id, source_id=src.id, url=url, author=author, platform="social",
                                 headline=text_[:20], raw_metadata=json.dumps(
                                     {"investigation_id": 1, "investigation_ids": [1], "is_snippet_only": False,
                                      "external_id": f"ext-{d.id}", "query": "harbour", "reply_to": SUBJECT.lstrip("@")})))
        return d

    d1, d2, d3 = doc(T_SUBJECT, SUBJECT, "https://example.invalid/1"), doc(T_OTHER, OTHER, "https://example.invalid/2"), doc(
        T_REPOST, "carol", "https://example.invalid/3")
    # an appearance naming the subject on someone else's document (e.g. a repost credit)
    s.add(DocumentAppearance(document_id=d3.id, source_id=src.id, url="https://example.invalid/3b", author=SUBJECT.lstrip("@").upper(),
                             platform="social", raw_metadata="{}"))
    ev1 = Evidence(evidence_id="EVID-000001", investigation_id=1, source_id=src.id, document_id=d1.id,
                   excerpt="port closures announced", analyst_notes="Analyst note: reviewed.")
    ev2 = Evidence(evidence_id="EVID-000002", investigation_id=1, source_id=src.id, document_id=d2.id, excerpt="customs rules")
    s.add_all([ev1, ev2])
    s.add(DocumentTranslation(document_id=d1.id, source_language="en", target_language="fr", original_text_hash=d1.content_hash,
                              translated_text="Les fermetures de ports", translated_text_hash="h", translation_provider="mock"))
    person = Entity(entity_type="PERSON", canonical_name="Jane Doe Example", aliases_json='["JDE"]', extra_metadata='{"note":"x"}')
    acct = Entity(entity_type="ACCOUNT", canonical_name="jane_doe_example")
    shared = Entity(entity_type="ORG", canonical_name="Harbour Authority")
    s.add_all([person, acct, shared])
    s.flush()
    s.add_all([EntityMention(document_id=d1.id, entity_id=person.id), EntityMention(document_id=d1.id, entity_id=shared.id),
               EntityMention(document_id=d2.id, entity_id=shared.id)])
    s.add(AnalyticFinding(investigation_id=1, finding="Jane_Doe_Example appears to have amplified closures [EVID-000001].",
                          evidence_ids_json='["EVID-000001"]'))
    s.commit()
    s.ids = {"d1": d1.id, "d2": d2.id, "d3": d3.id, "person": person.id, "acct": acct.id, "shared": shared.id}
    s.path = path
    s.eng = eng
    try:
        yield s
    finally:
        s.close()
        eng.dispose()


def _doc(s, key):
    s.expire_all()
    return s.get(Document, s.ids[key])


# ------------------------------------------------------------------------------------------ what changes

def test_dry_run_reports_but_changes_nothing(world):
    before = _doc(world, "d1").text
    rep = erase(world, author=SUBJECT, apply=False)
    assert rep["applied"] is False and rep["documents_erased"] == 1
    assert _doc(world, "d1").text == before
    assert world.get(Evidence, 1).excerpt != ERASED_EXCERPT


def test_apply_tombstones_the_subjects_documents_and_keeps_structure(world):
    h = _doc(world, "d1").content_hash
    rep = erase(world, author=SUBJECT, apply=True)
    assert rep["applied"] and rep["documents_erased"] == 1 and rep["evidence_excerpts_erased"] == 1
    d = _doc(world, "d1")
    assert d.text == ERASED_TEXT and d.author == "unknown" and d.url is None and d.title is None
    assert d.content_hash == h, "the hash is kept so duplicates are still recognised and citations still resolve"
    assert d.platform == "social" and d.source_id is not None and d.publication_timestamp is not None
    ap = world.query(DocumentAppearance).filter_by(document_id=d.id).one()
    assert ap.author == "unknown" and ap.url is None and ap.headline is None
    meta = json.loads(ap.raw_metadata)
    assert meta == {"investigation_id": 1, "investigation_ids": [1], "is_snippet_only": False}, "only case-scoping keys survive"
    assert world.get(Evidence, 1).excerpt == ERASED_EXCERPT
    assert world.get(Evidence, 1).analyst_notes == "Analyst note: reviewed."
    t = world.query(DocumentTranslation).one()
    assert t.translated_text is None and t.translated_text_hash is None


def test_other_peoples_content_is_untouched(world):
    erase(world, author=SUBJECT, apply=True)
    assert _doc(world, "d2").text == T_OTHER and _doc(world, "d2").author == OTHER
    assert _doc(world, "d3").text == T_REPOST, "a document written by someone else keeps its text"
    assert world.get(Evidence, 2).excerpt == "customs rules"
    ap3 = world.query(DocumentAppearance).filter_by(document_id=world.ids["d3"]).all()
    assert all(a.author.lower() != SUBJECT.lstrip("@").lower() for a in ap3), "credit naming the subject is scrubbed"
    assert any(a.author == "carol" for a in ap3)


def test_entities_and_mentions(world):
    rep = erase(world, author=SUBJECT, apply=True)
    world.expire_all()
    person, acct, shared = (world.get(Entity, world.ids[k]) for k in ("person", "acct", "shared"))
    assert person.canonical_name.startswith("erased-entity-") and person.aliases_json == "[]" and person.extra_metadata == "{}"
    assert acct.canonical_name.startswith("erased-entity-"), "an ACCOUNT entity named by the handle is anonymised"
    assert shared.canonical_name == "Harbour Authority", "an organisation still mentioned elsewhere is untouched"
    assert world.query(EntityMention).filter_by(document_id=world.ids["d1"]).count() == 0
    assert world.query(EntityMention).filter_by(document_id=world.ids["d2"]).count() == 1
    assert rep["entity_mentions_deleted"] == 2 and rep["entities_anonymised"] == 2


def test_analyst_written_text_is_never_edited_but_is_reported_as_residual(world):
    rep = erase(world, author=SUBJECT, apply=True)
    f = world.query(AnalyticFinding).one()
    assert "Jane_Doe_Example" in f.finding, "analyst-written text must not be silently edited"
    res = rep["residual_references"]
    assert "analytic_findings.finding" in res and res["analytic_findings.finding"]["ids"] == [str(f.id)]
    assert "audit_events" not in " ".join(res)
    blob = json.dumps(res)
    assert "Jane" not in blob and "closures" not in blob, "the residual report lists locations only, never content"


def test_idempotent_second_run_changes_nothing(world):
    erase(world, author=SUBJECT, apply=True)
    # By handle: the author was replaced by the placeholder, so nothing matches any more.
    rep2 = erase(world, author=SUBJECT, apply=True)
    assert rep2["documents_matched"] == 0 and rep2["documents_erased"] == 0
    assert rep2["evidence_excerpts_erased"] == 0 and rep2["appearances_scrubbed"] == 0 and rep2["entities_anonymised"] == 0
    # By id: the document is recognised as already erased and nothing is touched again.
    rep3 = erase(world, document_ids=[world.ids["d1"]], apply=True)
    assert rep3["documents_already_erased"] == 1 and rep3["documents_erased"] == 0
    assert rep3["evidence_excerpts_erased"] == 0 and rep3["appearances_scrubbed"] == 0 and rep3["entities_anonymised"] == 0


def test_selection_by_document_id_and_unknown_ids_are_reported(world):
    rep = erase(world, document_ids=[world.ids["d2"], 9999], apply=True)
    assert rep["documents_erased"] == 1 and rep["document_ids_not_found"] == [9999]
    assert _doc(world, "d2").text == ERASED_TEXT and _doc(world, "d1").text == T_SUBJECT


def test_handle_normalisation_matches_case_and_at_sign(world):
    assert erase(world, author="JANE_doe_EXAMPLE", apply=False)["documents_matched"] == 1
    assert erase(world, author="@jane_doe_example", apply=False)["documents_matched"] == 1


# ------------------------------------------------------------------------------------------ refusals

@pytest.mark.parametrize("kwargs", [{}, {"author": "unknown"}, {"author": "@Unknown"}, {"author": "a"}, {"author": "  "}])
def test_unsafe_or_empty_requests_are_refused_and_change_nothing(world, kwargs):
    with pytest.raises(ErasureRefused):
        erase(world, apply=True, **kwargs)
    assert _doc(world, "d1").text == T_SUBJECT and _doc(world, "d2").text == T_OTHER


def test_a_failure_midway_rolls_everything_back(world, monkeypatch):
    import app.core.erasure as er

    def boom(*a, **k):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(er, "_residual_references", boom)
    with pytest.raises(RuntimeError):
        erase(world, author=SUBJECT, apply=True)
    assert _doc(world, "d1").text == T_SUBJECT and world.get(Evidence, 1).excerpt == "port closures announced"


def test_like_wildcards_in_the_handle_do_not_overmatch_residual_scan(world):
    rep = erase(world, author="jane%doe", apply=False)  # no document has this literal handle
    assert rep["documents_matched"] == 0
    assert not rep["residual_references"], "% must be treated literally"


# ------------------------------------------------------------------------------------------ downstream behaviour

def test_evidence_integrity_reports_erased_not_tampered(world):
    from app.evidence.provenance import verify_evidence_integrity

    erase(world, author=SUBJECT, apply=True)
    r = verify_evidence_integrity(world, "EVID-000001")
    assert r["hash_status"] == "erased" and r["excerpt_status"] == "erased"
    assert r["verified"] is False and r["found"] is True
    assert "ERASED" in " ".join(r["messages"])
    ok = verify_evidence_integrity(world, "EVID-000002")
    assert ok["excerpt_status"] in ("exact", "normalized"), "unrelated evidence still verifies"


def test_report_discloses_erased_sources_and_does_not_call_it_a_mismatch(world):
    from app.auth.models import Role, User
    from app.reporting.analyst_report import generate_analyst_report

    erase(world, author=SUBJECT, apply=True)
    rep = generate_analyst_report(world, 1, user=User(username="adm", role=Role.ADMIN, password_hash="x"))
    md = rep["markdown"]
    assert "1 evidence item(s) cite source content that was erased on request" in md
    assert "source content erased 1" in md
    assert "Integrity exceptions" not in md, "an erased source must not be reported as a hash mismatch / missing excerpt"
    assert "closures announced" not in md, "the erased excerpt must not reappear in the report"


def test_vector_index_never_indexes_tombstones_or_the_erased_text(world):
    from app.evidence.retrieval import LocalVectorIndex

    erase(world, author=SUBJECT, apply=True)
    idx = LocalVectorIndex()
    idx.build_from_database(world)
    blob = " ".join(c.text for c in idx.chunks)
    assert ERASED_TEXT not in blob and "closures" not in blob.lower() and "bystander" in blob.lower()


def test_coordination_detector_ignores_tombstones(world):
    from datetime import datetime, timedelta, timezone
    from app.network.coordination import detect_coordination_patterns

    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    docs = [{"id": i, "author": f"acct{i}", "text": ERASED_TEXT, "platform": "x", "published_at": t0 + timedelta(minutes=i)} for i in range(8)]
    r = detect_coordination_patterns(docs)
    assert r["overall_status"] == "Insufficient data to evaluate coordination"
    assert not r.get("participating_accounts")


def test_recollecting_the_same_text_is_a_duplicate_not_a_new_document(world):
    from app.ingestion.reconciler import ingest_or_reconcile_record

    erase(world, author=SUBJECT, apply=True)
    src = world.query(Source).first()
    doc, app_row, is_new_doc, _ = ingest_or_reconcile_record(
        world, {"text": T_SUBJECT, "author": "someone_new", "platform": "social", "url": "https://example.invalid/new"}, src)
    assert is_new_doc is False and doc.id == world.ids["d1"]
    assert world.get(Document, doc.id).text == ERASED_TEXT, "the erased text is NOT restored by re-collection"


# ------------------------------------------------------------------------------------------ CLI

def _cli(*args, env_extra=None):
    import os
    import tempfile

    env = dict(os.environ)
    env.update({"AI_PROVIDER": "mock"})
    args = list(args)
    if "--backup-dir" not in args:
        # Never let a test (or a mutated safeguard) write into the real ~/ODIN_Backups.
        args += ["--backup-dir", tempfile.mkdtemp(prefix="odin-test-bk-")]
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "erase_personal_data.py"), *args], capture_output=True, text=True,
                          cwd=ROOT, env=env, timeout=180)


def test_cli_helper_never_targets_the_real_backup_directory(monkeypatch):
    captured = {}

    def fake_run(cmd, **kw):
        captured["cmd"] = cmd
        class R:  # noqa: D401
            returncode, stdout, stderr = 0, "", ""
        return R()

    monkeypatch.setattr(subprocess, "run", fake_run)
    _cli("--db", "x.db", "--author", "someone")
    i = captured["cmd"].index("--backup-dir")
    assert not str(captured["cmd"][i + 1]).startswith(str(Path.home() / "ODIN_Backups"))


def test_cli_dry_run_then_apply_with_backup_audit_and_no_handle_in_audit(world, tmp_path):
    world.close()
    world.eng.dispose()  # release pooled connections: the tool refuses a database that is open elsewhere
    db = str(world.path)
    r = _cli("--db", db, "--author", SUBJECT)
    assert r.returncode == 0 and "DRY RUN" in r.stdout and "RESIDUAL" in r.stdout

    bk = tmp_path / "bk"
    r = _cli("--db", db, "--author", SUBJECT, "--apply", "--reason", "DSR-TEST-1", "--confirm", Path(db).name, "--backup-dir", str(bk))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "APPLIED" in r.stdout and "NOT ERASED" in r.stdout and "backup" in r.stdout
    made = list(bk.glob("ops-backup-*/operational.db")) + list(bk.glob("ops-backup-*/erase.db"))
    assert made, "a verified backup must exist"

    eng = create_engine(f"sqlite:///{db}")
    s = sessionmaker(bind=eng)()
    ev = [e for e in audit.events(s) if e["action"] == "data.erase"]
    assert len(ev) == 1 and "DSR-TEST-1" in ev[0]["details"] and handle_fingerprint(SUBJECT) in ev[0]["details"]
    blob = json.dumps(ev)
    assert "jane" not in blob.lower() and "doe" not in blob.lower(), "the subject's handle must never reach the audit trail"
    assert audit.verify(s)["ok"]
    s.close()
    eng.dispose()

    c = sqlite3.connect(db)
    raw = Path(db).read_bytes()
    assert b"port closures announced by Jane" not in raw, "erased text must not remain in free pages after VACUUM"
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()


def test_cli_vacuum_removes_text_already_sitting_in_free_pages(world, tmp_path):
    """Text freed EARLIER by something that ran without secure_delete must not survive an erase run."""
    marker = "LEFTOVERMARKER-" + "z" * 40
    world.add(Document(title="old", text=(marker + " ") * 200, author="gone", platform="social", content_hash=compute_sha256(marker)))
    world.commit()
    world.close()
    world.eng.dispose()
    c = sqlite3.connect(str(world.path))
    c.execute("PRAGMA secure_delete=OFF")
    c.execute("DELETE FROM documents WHERE author='gone'")  # pages are freed, bytes left behind
    c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()
    assert marker.encode() in Path(world.path).read_bytes(), "precondition: the freed bytes are still in the file"
    r = _cli("--db", str(world.path), "--author", SUBJECT, "--apply", "--reason", "DSR-TEST-2", "--confirm", world.path.name,
             "--backup-dir", str(tmp_path / "bk2"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert marker.encode() not in Path(world.path).read_bytes()


def test_cli_apply_requires_a_reason(world):
    world.close()
    world.eng.dispose()
    r = _cli("--db", str(world.path), "--author", SUBJECT, "--apply", "--confirm", world.path.name)
    assert r.returncode != 0 and "--reason" in (r.stdout + r.stderr)


@pytest.mark.parametrize("confirm", [[], ["--confirm", "wrong.db"], ["--confirm", ""]])
def test_cli_apply_requires_the_exact_database_name_and_changes_nothing_otherwise(world, tmp_path, confirm):
    world.close()
    world.eng.dispose()
    r = _cli("--db", str(world.path), "--author", SUBJECT, "--apply", "--reason", "X-1", *confirm, "--backup-dir", str(tmp_path / "bk3"))
    assert r.returncode != 0 and "--confirm" in (r.stdout + r.stderr)
    assert not (tmp_path / "bk3").exists(), "no backup, no change: it must refuse before doing anything"
    eng = create_engine(f"sqlite:///{world.path}")
    s = sessionmaker(bind=eng)()
    assert s.query(Document).filter_by(text=T_SUBJECT).count() == 1
    assert not [e for e in audit.events(s) if e["action"] == "data.erase"]
    s.close()
    eng.dispose()


@pytest.mark.parametrize("name", ["odin.db", "odin_production.db", "odin.db.bak"])
def test_cli_refuses_protected_databases_even_via_db_flag(name):
    r = _cli("--db", str(ROOT / "data" / name), "--author", "someone")
    assert r.returncode != 0 and "REFUSED" in (r.stdout + r.stderr)


def test_cli_refuses_a_database_that_is_open_elsewhere(world):
    world.close()
    world.eng.dispose()
    holder = sqlite3.connect(str(world.path))
    holder.execute("SELECT count(*) FROM documents").fetchone()
    try:
        r = _cli("--db", str(world.path), "--author", SUBJECT)
    finally:
        holder.close()
    assert r.returncode != 0 and "open in process" in (r.stdout + r.stderr)


# ------------------------------------------------------------------------------------------ UI badges

def test_ui_badges_show_erased_not_mismatch():
    erased = {"hash_status": "erased", "excerpt_status": "erased"}
    from app.ui.case_widgets import integrity_badges_html as case_badges
    from app.ui.workspace_widgets import integrity_badges_html as ws_badges

    for html_ in (case_badges(erased, False), ws_badges(erased, False)):
        assert "source erased on request" in html_ and "excerpt erased" in html_
        assert "mismatch" not in html_.lower() and "not in source" not in html_
