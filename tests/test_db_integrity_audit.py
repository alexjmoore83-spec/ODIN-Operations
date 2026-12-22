"""
Tests for scripts/db_integrity_audit.py.

Every test builds its own temporary SQLite fixture; nothing under data/ is touched.
"""

import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.database.models import Base
from scripts import db_integrity_audit as audit

T0 = "2026-10-01 10:00:00.000000"
RUN_START = "2026-10-02 10:00:00.000000"
RUN_DOC_TS = "2026-10-02 10:00:01.000000"
RUN_END = "2026-10-02 10:00:05.000000"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextlib.contextmanager
def fixture_conn(path: Path):
    """Writable connection for building TEMP fixtures only; always committed and closed."""
    c = sqlite3.connect(path)
    try:
        yield c
        c.commit()
    finally:
        c.close()


def finalize_fixture(path: Path) -> None:
    """Checkpoint and switch the temp fixture to rollback-journal mode (no -wal/-shm left behind).

    The app registers a global SQLAlchemy connect listener that enables WAL on every engine,
    so schema creation below leaves the fixture in WAL mode; the audit (correctly) refuses
    databases with un-checkpointed WAL content.
    """
    c = sqlite3.connect(path)
    try:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.execute("PRAGMA journal_mode=DELETE")
    finally:
        c.close()
    for suf in ("-wal", "-shm"):
        assert not Path(str(path) + suf).exists()


def _create_schema(path: Path) -> None:
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    with fixture_conn(path) as c:
        c.execute("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        c.execute("INSERT INTO alembic_version VALUES (?)", (audit.expected_alembic_heads()[0],))


def _insert_doc(c, doc_id, text, *, content_hash=None, platform="Google News", source_id=1, title=None,
                url=None, pub=T0, coll=T0, author="publisher"):
    c.execute(
        "INSERT INTO documents (id, source_id, title, text, author, platform, url, publication_timestamp, "
        "collection_timestamp, language, content_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (doc_id, source_id, title or f"Doc {doc_id}", text, author, platform, url or f"https://n.example/{doc_id}",
         pub, coll, "en", content_hash or sha(text)),
    )


def _insert_app(c, app_id, doc_id, meta, coll=T0):
    c.execute(
        "INSERT INTO document_appearances (id, document_id, source_id, url, author, platform, headline, "
        "publication_timestamp, collection_timestamp, metadata) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (app_id, doc_id, 1, f"https://n.example/{doc_id}", "publisher", "Google News", f"Doc {doc_id}", T0, coll,
         json.dumps(meta)),
    )


def _insert_ev(c, pk, token, doc_id, inv_id, notes="Extracted for analytical verification.", at=T0):
    c.execute(
        "INSERT INTO evidence (id, evidence_id, investigation_id, source_id, document_id, excerpt, evidence_type, "
        "collected_at, analyst_notes) VALUES (?,?,?,?,?,?,?,?,?)",
        (pk, token, inv_id, 1, doc_id, "excerpt", "text_excerpt", at, notes),
    )


def _insert_finding(c, fid, inv_id, tokens, validated):
    c.execute(
        "INSERT INTO analytic_findings (id, investigation_id, finding, evidence_ids_json, confidence, "
        "analyst_validated, created_at) VALUES (?,?,?,?,?,?,?)",
        (fid, inv_id, f"finding {fid}", json.dumps(tokens), "Moderate", int(validated), T0),
    )


def _insert_run(c, pk, run_id, *, discovered, new, dup, rejected, unprocessed, inv_id=1):
    audit_meta = {
        "investigation_id": inv_id, "initiated_by": "tester", "records_discovered": discovered,
        "records_ingested_new": new, "records_deduplicated": dup, "records_rejected": rejected,
        "records_unprocessed_due_to_limit": unprocessed, "max_new_documents": new,
        "limit_reached": unprocessed > 0,
    }
    c.execute(
        "INSERT INTO collection_runs (id, run_id, job_id, started_at, completed_at, status, providers_attempted_json, "
        "items_discovered, items_new, items_duplicate, items_failed, errors_json, duration_seconds) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pk, run_id, None, RUN_START, RUN_END, "PARTIAL_SUCCESS", '["google_news"]', discovered, new, dup,
         rejected, json.dumps({"errors": [], "audit_metadata": audit_meta}), 1.0),
    )


def build_clean_db(path: Path) -> None:
    """A small, internally consistent database (no planted defects)."""
    _create_schema(path)
    with fixture_conn(path) as c:
        c.execute("INSERT INTO sources (id, name, platform, source_type, collection_timestamp, publication_timestamp, "
                  "metadata) VALUES (1, 'Wire', 'Google News', 'news', ?, ?, '{}')", (T0, T0))
        c.execute("INSERT INTO sources (id, name, platform, source_type, collection_timestamp, publication_timestamp, "
                  "metadata) VALUES (2, 'Public Stream (SYNTHETIC / DEMONSTRATION DATA)', 'synth_x', "
                  "'synthetic_social', ?, ?, '{}')", (T0, T0))
        for inv_id, title in ((1, "Case One"), (2, "Case Two")):
            c.execute("INSERT INTO investigations (id, title, research_question, created_at, status) "
                      "VALUES (?,?,?,?,?)", (inv_id, title, "question?", T0, "OPEN"))
        for i in range(1, 6):
            _insert_doc(c, i, f"real public text number {i}")
            _insert_app(c, i, i, {"query": "q-old", "investigation_id": 1 if i <= 3 else 2,
                                  "collection_provider": "google_news"})
        # Synthetic doc hashed with the seeder "noise" scheme.
        pub = "2026-09-26 08:37:37.113840"
        _insert_doc(c, 6, "background chatter [SYNTHETIC / DEMO DATA #6]", platform="synth_x", source_id=2,
                    url="https://synth_x.synth/organic/6", pub=pub,
                    content_hash=sha("noise_6_2026-09-26T08:37:37.113840+00:00"))
        _insert_ev(c, 1, "EVID-000001", 1, 1)
        _insert_ev(c, 2, "EVID-000002", 2, 1)
        _insert_ev(c, 3, "EVID-000003", 3, 1)
        _insert_ev(c, 4, "EVID-000004", 4, 2)
        _insert_finding(c, 1, 1, ["EVID-000001", "EVID-000002"], True)
        _insert_finding(c, 2, 2, ["EVID-000004"], False)
        # Collection run: 1 new doc (id 7) + 1 duplicate reconciled (appearance 3), identity holds.
        _insert_run(c, 1, "RUN-TEST-1", discovered=5, new=1, dup=1, rejected=0, unprocessed=3)
        _insert_doc(c, 7, "snippet only headline — summary", coll=RUN_DOC_TS)
        _insert_app(c, 7, 7, {"query": "q-run", "investigation_id": 1, "run_id": "RUN-TEST-1",
                              "is_snippet_only": True, "investigation_ids": [1], "run_ids": ["RUN-TEST-1"]},
                    coll=RUN_DOC_TS)
        c.execute("UPDATE document_appearances SET metadata=? WHERE id=3", (json.dumps(
            {"query": "q-run", "investigation_id": 1, "collection_provider": "google_news",
             "investigation_ids": [1], "run_ids": ["RUN-TEST-1"], "run_id": "RUN-TEST-1",
             "feed_url": "https://n.example"}),))
    finalize_fixture(path)


def plant_defects(path: Path) -> None:
    with fixture_conn(path) as c:  # foreign_keys is OFF by default, so dangling rows can be planted
        # 1. Dangling evidence -> missing document 999
        _insert_ev(c, 5, "EVID-000005", 999, 1)
        # 2. Cross-case citation: finding of investigation 2 cites investigation 1 evidence
        _insert_finding(c, 3, 2, ["EVID-000001"], False)
        # 3. Hash mismatch on a non-synthetic document
        c.execute("UPDATE documents SET content_hash=? WHERE id=5", (sha("text that was later edited"),))
        # 4. Wrong-document token: EVID-000002 now points at doc 3 while document 2 exists
        c.execute("UPDATE evidence SET document_id=3 WHERE evidence_id='EVID-000002'")
        # 5. Metric identity violation: discovered != new + dup + rejected + unprocessed
        _insert_run(c, 2, "RUN-TEST-BAD", discovered=100, new=10, dup=30, rejected=0, unprocessed=50)
        # 6. Validated finding citing a token that does not exist
        _insert_finding(c, 4, 1, ["EVID-000777"], True)
        # 7. Auto-registered evidence created by the context builder
        _insert_ev(c, 6, "EVID-000006", 6, None, notes="Auto-registered context evidence for document 6")
    finalize_fixture(path)


def codes(report):
    return {i["code"] for i in report["issues"]}


@pytest.fixture()
def clean_db(tmp_path):
    p = tmp_path / "clean.db"
    build_clean_db(p)
    return p


@pytest.fixture()
def defect_db(tmp_path):
    p = tmp_path / "defects.db"
    build_clean_db(p)
    plant_defects(p)
    return p


def run_single(path: Path, baseline: Path = None):
    result = audit.run_audit([path], baseline, path, None)
    return result, result["databases"][str(path.resolve())]


# ------------------------------------------------------------------------------------------
# Detection tests
# ------------------------------------------------------------------------------------------

def test_clean_fixture_has_no_defects(clean_db):
    _, rep = run_single(clean_db)
    assert rep["engine"]["integrity_check"] == "ok"
    assert rep["engine"]["foreign_key_check_violations"] == 0
    assert rep["alembic"]["at_head"] is True
    assert rep["schema"]["clean"] is True
    assert not [i for i in rep["issues"] if i["severity"] in ("CRITICAL", "HIGH")], rep["issues"]
    assert rep["content_hash"]["categories"] == {
        "non-synthetic: match": 6, "synthetic: seeder scheme verified": 1}
    run = rep["collection_runs"]["runs"][0]
    assert run["identity"]["holds"] is True
    assert run["data"]["tagged_appearances_new_docs"] == 1
    assert run["data"]["tagged_appearances_preexisting_docs"] == 1
    assert run["data"]["new_docs_is_snippet_only"] == {"True": 1}


def test_detects_dangling_evidence(defect_db):
    _, rep = run_single(defect_db)
    assert "EVIDENCE_DANGLING_DOCUMENT" in codes(rep)
    assert rep["referential"]["evidence_dangling"]["document"]["tokens"] == ["EVID-000005"]
    assert rep["engine"]["foreign_key_check_violations"] >= 1


def test_detects_cross_case_citation(defect_db):
    _, rep = run_single(defect_db)
    assert "FINDING_CITES_OTHER_INVESTIGATION_EVIDENCE" in codes(rep)
    cross = rep["scoping"]["cross_investigation_citations"]
    assert cross == [{"finding_id": 3, "finding_investigation_id": 2,
                      "cited": [{"token": "EVID-000001", "evidence_investigation_id": 1}]}]


def test_detects_content_hash_mismatch(defect_db):
    _, rep = run_single(defect_db)
    assert "CONTENT_HASH_MISMATCH" in codes(rep)
    assert [m["id"] for m in rep["content_hash"]["non_synthetic_mismatches"]] == [5]
    # synthetic seeder hashing is explained, not reported as corruption
    assert rep["content_hash"]["categories"]["synthetic: seeder scheme verified"] == 1


def test_detects_wrong_document_token(defect_db):
    _, rep = run_single(defect_db)
    assert "EVIDENCE_TOKEN_DOCUMENT_ID_COLLISION" in codes(rep)
    rows = rep["referential"]["token_number_collides_with_other_document"]["rows"]
    hit = [r for r in rows if r["token"] == "EVID-000002"]
    assert hit and hit[0]["linked_document_id"] == 3 and hit[0]["document_id_equal_to_token_number"] == 2


def test_detects_metric_identity_violation(defect_db):
    _, rep = run_single(defect_db)
    assert "COLLECTION_RUN_METRIC_IDENTITY_VIOLATED" in codes(rep)
    bad = [r for r in rep["collection_runs"]["runs"] if r["run_id"] == "RUN-TEST-BAD"][0]
    assert bad["identity"]["holds"] is False and bad["identity"]["rhs"] == 90


def test_detects_validated_finding_with_invalid_token_and_auto_registered(defect_db):
    _, rep = run_single(defect_db)
    assert "VALIDATED_FINDING_INVALID_CITATIONS" in codes(rep)
    assert 4 in rep["referential"]["validated_findings_with_invalid_tokens"]
    assert rep["auto_registered_evidence"]["count"] == 1
    assert rep["auto_registered_evidence"]["rows"][0]["token"] == "EVID-000006"


def test_baseline_appearance_metadata_diff(tmp_path):
    base = tmp_path / "base.db"
    cur = tmp_path / "cur.db"
    build_clean_db(base)
    with fixture_conn(base) as c:  # baseline = state before the run touched appearance 3
        c.execute("UPDATE document_appearances SET metadata=? WHERE id=3",
                  (json.dumps({"query": "q-old", "investigation_id": 1, "collection_provider": "google_news"}),))
    finalize_fixture(base)
    build_clean_db(cur)
    _, rep = run_single(cur, baseline=base)
    altered = rep["collection_runs"]["runs"][0]["preexisting_appearances_altered"]
    assert [a["appearance_id"] for a in altered] == [3]
    diff = altered[0]["baseline_diff"]
    assert diff["query"] == {"before": "q-old", "after": "q-run"}
    assert diff["run_id"] == {"before": None, "after": "RUN-TEST-1"}


def test_run_claim_verification_flags_contradictions(clean_db):
    _, rep = run_single(clean_db)
    run = rep["collection_runs"]["runs"][0]
    rows = audit.verify_run_claims(run, {"items_discovered": 5, "new_canonical_documents": 2,
                                         "no_evidence_or_findings_auto_created": True})
    status = {r["claim"]: r["status"] for r in rows}
    assert status["items_discovered"] == "VERIFIED"
    assert status["new_canonical_documents"] == "CONTRADICTED"
    assert status["no_evidence_or_findings_auto_created"].startswith("VERIFIED")


# ------------------------------------------------------------------------------------------
# Read-only guarantees
# ------------------------------------------------------------------------------------------

def test_audit_leaves_file_byte_identical_and_creates_no_sidecars(defect_db, tmp_path):
    before = file_sha(defect_db)
    out = tmp_path / "out" / "audit.json"
    rc = audit.main(["--db", str(defect_db), "--json-out", str(out)])
    assert rc == 0
    assert file_sha(defect_db) == before
    for suf in ("-wal", "-shm", "-journal"):
        assert not Path(str(defect_db) + suf).exists()
    data = json.loads(out.read_text())
    assert data["preservation"]["unchanged"] is True


def test_connect_immutable_refuses_non_immutable_uri(clean_db):
    with pytest.raises(audit.ReadOnlyViolation):
        audit.connect_immutable(f"file:{clean_db}?mode=ro")
    with pytest.raises(audit.ReadOnlyViolation):
        audit.connect_immutable(f"file:{clean_db}")


def test_immutable_connection_rejects_writes(clean_db):
    before = file_sha(clean_db)
    conn = audit.connect_immutable(clean_db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM documents")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE x (a)")
        # Attempting to switch journal mode must not alter the file either.
        try:
            conn.execute("PRAGMA journal_mode=WAL").fetchall()
        except sqlite3.OperationalError:
            pass
    finally:
        conn.close()
    assert file_sha(clean_db) == before
    with open(clean_db, "rb") as fh:
        assert fh.read(20)[18:20] == b"\x01\x01"  # header still rollback-journal mode
    assert not Path(str(clean_db) + "-wal").exists()


def test_refuses_database_with_uncheckpointed_wal(clean_db):
    Path(str(clean_db) + "-wal").write_bytes(b"\x00" * 32)
    with pytest.raises(audit.ReadOnlyViolation):
        audit.connect_immutable(clean_db)


def test_json_out_cannot_target_audited_database(clean_db):
    before = file_sha(clean_db)
    with pytest.raises(SystemExit):
        audit.main(["--db", str(clean_db), "--json-out", str(clean_db)])
    assert file_sha(clean_db) == before
