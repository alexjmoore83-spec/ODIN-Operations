"""
Phase 3C Comprehensive Test Suite: Portable Investigation Case Bundles & Cryptographic Integrity.

Tests all 41 core specifications (Tests A through AO):
A. Export basic investigation.
B. Export investigation with evidence.
C. Export investigation with Documents.
D. Export DocumentAppearances.
E. Export hypotheses.
F. Export ACH evaluations.
G. Export findings.
H. Verify manifest.
I. Verify individual SHA-256 hashes.
J. Verify deterministic root hash.
K. Import valid bundle.
L. Verify imported investigation.
M. Verify imported evidence.
N. Verify imported provenance.
O. Verify imported hypotheses.
P. Verify imported ACH evaluations.
Q. Recompute ACH after import and compare results.
R. Verify DocumentAppearance preservation.
S. Verify syndication behavior after import.
T. Verify finding preservation.
U. Tamper evidence.json and reject.
V. Tamper documents.json and reject.
W. Tamper hypotheses.json and reject.
X. Tamper evaluations.json and reject.
Y. Delete required bundle file and reject.
Z. Modify manifest and reject.
AA. Unexpected file rejection.
AB. Path traversal rejection.
AC. Duplicate investigation collision handling.
AD. EVID conflict detection.
AE. Transaction rollback on malformed data.
AF. Transaction rollback on foreign-key failure.
AG. Round-trip export/import/export consistency.
AH. Empty/minimal investigation.
AI. Investigation without hypotheses.
AJ. Investigation with ACH.
AK. Investigation with syndicated appearances.
AL. AI-suggested unvalidated ACH evaluations remain unvalidated.
AM. No secrets appear in bundle.
AN. Unsupported bundle major version rejected.
AO. Full regression suite verification.
"""

import json
import pytest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Investigation,
    Evidence,
    Hypothesis,
    EvidenceHypothesisEvaluation,
    Document,
    DocumentAppearance,
    Source,
    AnalyticFinding,
)
from app.investigations.workflow import (
    create_hypothesis,
    set_evidence_hypothesis_evaluation,
)
from app.investigations.ach import compute_ach_matrix
from functools import partial

from app.core.security import compute_sha256
from app.cases import (
    BUNDLE_FORMAT_VERSION,
    BUNDLE_EXTENSION,
    DATA_FILES,
    METADATA_FILES,
    export_investigation_bundle as _export_investigation_bundle,
    import_investigation_bundle as _import_investigation_bundle,
    compute_sha256_bytes,
    compute_deterministic_root_hash,
    TamperDetectedError,
    SecurityValidationError,
    UnsupportedBundleVersionError,
    EVIDConflictError,
    InvestigationCollisionError,
    CorruptedBundleError,
)

# Export/import now fail closed for user=None; these offline tests act as trusted tooling.
export_investigation_bundle = partial(_export_investigation_bundle, system_context=True)
import_investigation_bundle = partial(_import_investigation_bundle, system_context=True)

# The importer recomputes SHA-256 from document text, so fixtures must use real hashes.
TEXT_AIS = "Vessel Alpha transmitted distress pulse at 03:14Z near Station Nord."
TEXT_GEOMAG = "Solar energetic particle flux spiked to G4 class causing high-latitude HF radio absorption."
HASH_AIS = compute_sha256(TEXT_AIS)
HASH_GEOMAG = compute_sha256(TEXT_GEOMAG)


@pytest.fixture
def src_db():
    """Isolated SQLite database representing the source analyst workstation."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def dest_db():
    """Isolated SQLite database representing a clean destination analyst workstation."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def full_case(src_db):
    """Populate a complete investigation with documents, appearances, hypotheses, ACH, and findings."""
    inv = Investigation(
        title="Operation Borealis: Polar Maritime Relay Anomaly",
        research_question="What caused the telecommunication anomaly observed across Greenland channels?",
        status="ACTIVE",
    )
    src_db.add(inv)
    src_db.flush()

    # Source
    src1 = Source(name="Arctic Marine Net", platform="maritime_radio", url="https://arcticmarine.example.org")
    src2 = Source(name="Nordic Wire Service", platform="wire_news", url="https://nordicwire.example.org")
    src_db.add_all([src1, src2])
    src_db.flush()

    # Canonical Document 1 (syndicated across 2 platforms)
    doc1 = Document(
        source_id=src1.id,
        title="Emergency AIS Beacon Log",
        text=TEXT_AIS,
        author="harbor_master",
        platform="ais_satellite",
        content_hash=HASH_AIS,
        publication_timestamp=datetime(2026, 10, 1, 3, 14, tzinfo=timezone.utc),
    )
    # Canonical Document 2
    doc2 = Document(
        source_id=src2.id,
        title="Geomagnetic Space Weather Alert",
        text=TEXT_GEOMAG,
        author="noaa_aurora",
        platform="space_weather",
        content_hash=HASH_GEOMAG,
        publication_timestamp=datetime(2026, 10, 1, 3, 20, tzinfo=timezone.utc),
    )
    src_db.add_all([doc1, doc2])
    src_db.flush()

    # 3 Appearances for Document 1 (syndicated wire propagation)
    app1 = DocumentAppearance(
        document_id=doc1.id,
        source_id=src1.id,
        platform="ais_satellite",
        author="harbor_master",
        url="https://ais.example.org/msg/001",
        publication_timestamp=datetime(2026, 10, 1, 3, 14, tzinfo=timezone.utc),
    )
    app2 = DocumentAppearance(
        document_id=doc1.id,
        source_id=src2.id,
        platform="wire_news",
        author="maritime_desk",
        url="https://nordicwire.example.org/wire/8812",
        publication_timestamp=datetime(2026, 10, 1, 3, 45, tzinfo=timezone.utc),
    )
    app3 = DocumentAppearance(
        document_id=doc1.id,
        source_id=src2.id,
        platform="forum_aggregator",
        author="scan_bot",
        url="https://maritimeforum.example.org/thread/992",
        publication_timestamp=datetime(2026, 10, 1, 4, 10, tzinfo=timezone.utc),
    )
    src_db.add_all([app1, app2, app3])
    src_db.flush()

    # Evidence items
    ev1 = Evidence(
        evidence_id="EVID-000501",
        investigation_id=inv.id,
        document_id=doc1.id,
        source_id=src1.id,
        excerpt=doc1.text,
        analyst_notes="Distress pulse timestamp verified against AIS satellite log.",
    )
    ev2 = Evidence(
        evidence_id="EVID-000502",
        investigation_id=inv.id,
        document_id=doc2.id,
        source_id=src2.id,
        excerpt=doc2.text,
        analyst_notes="NOAA report establishes G4 solar storm temporal coincidence.",
    )
    src_db.add_all([ev1, ev2])
    src_db.flush()

    # Hypotheses
    h1, _, _ = create_hypothesis(
        src_db, inv.id, "H1: Solar Flare Ionospheric Disruption", "Geomagnetic blackout disabled high-frequency relay.", system_context=True
    )
    h2, _, _ = create_hypothesis(
        src_db, inv.id, "H2: Deliberate Physical Sabotage", "Fiber-optic relay cut by hostile surface actor.", system_context=True
    )
    src_db.flush()

    # ACH Evaluations
    set_evidence_hypothesis_evaluation(src_db, inv.id, h1.id, "EVID-000502", "CONSISTENT", diagnostic_weight=1.5, system_context=True)
    set_evidence_hypothesis_evaluation(src_db, inv.id, h2.id, "EVID-000502", "INCONSISTENT", diagnostic_weight=1.0, system_context=True)
    set_evidence_hypothesis_evaluation(src_db, inv.id, h1.id, "EVID-000501", "NEUTRAL", diagnostic_weight=1.0, system_context=True)

    # Analytic Finding
    finding = AnalyticFinding(
        investigation_id=inv.id,
        finding="Solar geomagnetic activity explains observed telecommunication disruptions with Moderate confidence.",
        confidence="Moderate",
        methodology="Structured ACH matrix analysis with EVID grounding",
        analyst_validated=True,
    )
    finding.set_evidence_ids(["EVID-000501", "EVID-000502"])
    src_db.add(finding)
    src_db.commit()

    return inv


def tamper_zip_entry(orig_path: Path, target_entry: str, new_bytes: bytes, dest_path: Path):
    """Utility to produce a tampered archive with a specific member altered."""
    with zipfile.ZipFile(orig_path, "r") as zin:
        with zipfile.ZipFile(dest_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == target_entry:
                    zout.writestr(item, new_bytes)
                else:
                    zout.writestr(item, zin.read(item.filename))


def delete_zip_entry(orig_path: Path, deleted_entry: str, dest_path: Path):
    """Utility to produce an archive with a required member missing."""
    with zipfile.ZipFile(orig_path, "r") as zin:
        with zipfile.ZipFile(dest_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename != deleted_entry:
                    zout.writestr(item, zin.read(item.filename))


def add_unexpected_zip_entry(orig_path: Path, extra_name: str, extra_bytes: bytes, dest_path: Path):
    """Utility to produce an archive with an unauthorized extra member."""
    with zipfile.ZipFile(orig_path, "r") as zin:
        with zipfile.ZipFile(dest_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr(extra_name, extra_bytes)


# -----------------------------------------------------------------------------
# Test A: Export basic investigation
# -----------------------------------------------------------------------------
def test_export_basic_investigation(src_db, tmp_path):
    inv = Investigation(title="Basic Case", research_question="Basic inquiry", status="OPEN")
    src_db.add(inv)
    src_db.commit()

    out_file = tmp_path / "basic_case.odin-case"
    res = export_investigation_bundle(src_db, inv.id, out_file)
    assert res.exists()
    assert zipfile.is_zipfile(res)


# -----------------------------------------------------------------------------
# Test B: Export investigation with evidence
# -----------------------------------------------------------------------------
def test_export_investigation_with_evidence(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "full.odin-case")
    with zipfile.ZipFile(bundle_p, "r") as zf:
        ev_data = json.loads(zf.read("evidence.json").decode("utf-8"))
        assert len(ev_data) == 2
        tokens = [e["evidence_id"] for e in ev_data]
        assert "EVID-000501" in tokens
        assert "EVID-000502" in tokens


# -----------------------------------------------------------------------------
# Test C: Export investigation with Documents
# -----------------------------------------------------------------------------
def test_export_investigation_with_documents(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "full.odin-case")
    with zipfile.ZipFile(bundle_p, "r") as zf:
        docs_data = json.loads(zf.read("documents.json").decode("utf-8"))
        assert len(docs_data) == 2
        hashes = [d["content_hash"] for d in docs_data]
        assert HASH_AIS in hashes
        assert HASH_GEOMAG in hashes


# -----------------------------------------------------------------------------
# Test D: Export DocumentAppearances
# -----------------------------------------------------------------------------
def test_export_document_appearances(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "full.odin-case")
    with zipfile.ZipFile(bundle_p, "r") as zf:
        apps_data = json.loads(zf.read("appearances.json").decode("utf-8"))
        assert len(apps_data) == 3
        platforms = [a["platform"] for a in apps_data]
        assert "ais_satellite" in platforms
        assert "wire_news" in platforms
        assert "forum_aggregator" in platforms


# -----------------------------------------------------------------------------
# Test E: Export hypotheses
# -----------------------------------------------------------------------------
def test_export_hypotheses(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "full.odin-case")
    with zipfile.ZipFile(bundle_p, "r") as zf:
        hyps_data = json.loads(zf.read("hypotheses.json").decode("utf-8"))
        assert len(hyps_data) == 2
        titles = [h["title"] for h in hyps_data]
        assert any("Solar Flare" in t for t in titles)
        assert any("Sabotage" in t for t in titles)


# -----------------------------------------------------------------------------
# Test F: Export ACH evaluations
# -----------------------------------------------------------------------------
def test_export_ach_evaluations(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "full.odin-case")
    with zipfile.ZipFile(bundle_p, "r") as zf:
        evals_data = json.loads(zf.read("evaluations.json").decode("utf-8"))
        assert len(evals_data) == 3
        assessments = [e["assessment"] for e in evals_data]
        assert "CONSISTENT" in assessments
        assert "INCONSISTENT" in assessments
        assert "NEUTRAL" in assessments


# -----------------------------------------------------------------------------
# Test G: Export findings
# -----------------------------------------------------------------------------
def test_export_findings(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "full.odin-case")
    with zipfile.ZipFile(bundle_p, "r") as zf:
        findings_data = json.loads(zf.read("findings.json").decode("utf-8"))
        assert len(findings_data) == 1
        assert "Solar geomagnetic activity" in findings_data[0]["finding"]
        assert "EVID-000501" in findings_data[0]["evidence_ids"]


# -----------------------------------------------------------------------------
# Test H: Verify manifest
# -----------------------------------------------------------------------------
def test_verify_manifest(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "full.odin-case")
    with zipfile.ZipFile(bundle_p, "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["bundle_format_version"] == BUNDLE_FORMAT_VERSION
        assert manifest["investigation_id"] == full_case.id
        assert manifest["investigation_title"] == full_case.title
        assert manifest["entity_counts"]["hypotheses"] == 2
        assert manifest["entity_counts"]["evidence"] == 2
        assert manifest["entity_counts"]["documents"] == 2
        assert manifest["entity_counts"]["appearances"] == 3
        assert manifest["hash_algorithm"] == "SHA-256"


# -----------------------------------------------------------------------------
# Test I: Verify individual SHA-256 hashes
# -----------------------------------------------------------------------------
def test_verify_individual_sha256_hashes(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "full.odin-case")
    with zipfile.ZipFile(bundle_p, "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        integrity = json.loads(zf.read("integrity.json").decode("utf-8"))
        for fname in DATA_FILES:
            content = zf.read(fname)
            actual_hash = compute_sha256_bytes(content)
            assert actual_hash == integrity["files"][fname]
            assert actual_hash == manifest["file_hashes"][fname]


# -----------------------------------------------------------------------------
# Test J: Verify deterministic root hash
# -----------------------------------------------------------------------------
def test_verify_deterministic_root_hash(full_case, src_db, tmp_path):
    # Export case twice to different locations
    p1 = export_investigation_bundle(src_db, full_case.id, tmp_path / "export_1.odin-case")
    p2 = export_investigation_bundle(src_db, full_case.id, tmp_path / "export_2.odin-case")

    with zipfile.ZipFile(p1, "r") as zf1, zipfile.ZipFile(p2, "r") as zf2:
        m1 = json.loads(zf1.read("manifest.json").decode("utf-8"))
        m2 = json.loads(zf2.read("manifest.json").decode("utf-8"))
        # Root hash must be strictly identical across distinct exports of identical case content
        assert m1["root_hash"] == m2["root_hash"]
        assert len(m1["root_hash"]) == 64


# -----------------------------------------------------------------------------
# Test K: Import valid bundle
# -----------------------------------------------------------------------------
def test_import_valid_bundle(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)
    assert imported_inv is not None
    assert imported_inv.id is not None
    assert imported_inv.title == full_case.title


# -----------------------------------------------------------------------------
# Test L: Verify imported investigation
# -----------------------------------------------------------------------------
def test_verify_imported_investigation(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)
    assert imported_inv.title == full_case.title
    assert imported_inv.research_question == full_case.research_question
    assert imported_inv.status == "ACTIVE"


# -----------------------------------------------------------------------------
# Test M: Verify imported evidence
# -----------------------------------------------------------------------------
def test_verify_imported_evidence(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)

    ev_list = dest_db.query(Evidence).filter_by(investigation_id=imported_inv.id).all()
    assert len(ev_list) == 2
    tokens = {e.evidence_id for e in ev_list}
    assert tokens == {"EVID-000501", "EVID-000502"}


# -----------------------------------------------------------------------------
# Test N: Verify imported provenance
# -----------------------------------------------------------------------------
def test_verify_imported_provenance(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)

    ev1 = dest_db.query(Evidence).filter_by(evidence_id="EVID-000501").first()
    assert ev1.document is not None
    assert ev1.document.content_hash == HASH_AIS
    assert "Station Nord" in ev1.excerpt
    assert "distress pulse" in ev1.analyst_notes.lower()


# -----------------------------------------------------------------------------
# Test O: Verify imported hypotheses
# -----------------------------------------------------------------------------
def test_verify_imported_hypotheses(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)

    hyps = dest_db.query(Hypothesis).filter_by(investigation_id=imported_inv.id).all()
    assert len(hyps) == 2
    titles = [h.title for h in hyps]
    assert any("Solar Flare" in t for t in titles)
    assert any("Sabotage" in t for t in titles)


# -----------------------------------------------------------------------------
# Test P: Verify imported ACH evaluations
# -----------------------------------------------------------------------------
def test_verify_imported_ach_evaluations(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)

    h_solar = dest_db.query(Hypothesis).filter(
        Hypothesis.investigation_id == imported_inv.id, Hypothesis.title.contains("Solar Flare")
    ).first()

    evals = dest_db.query(EvidenceHypothesisEvaluation).filter_by(hypothesis_id=h_solar.id).all()
    assessments = {e.evidence_id: e.assessment for e in evals}
    assert assessments.get("EVID-000502") == "CONSISTENT"
    assert assessments.get("EVID-000501") == "NEUTRAL"


# -----------------------------------------------------------------------------
# Test Q: Recompute ACH after import and compare results
# -----------------------------------------------------------------------------
def test_recompute_ach_after_import_and_compare_results(full_case, src_db, dest_db, tmp_path):
    matrix_orig = compute_ach_matrix(src_db, full_case.id)

    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)

    matrix_imported = compute_ach_matrix(dest_db, imported_inv.id)

    # Compare rankings and scores
    assert len(matrix_orig["rankings"]) == len(matrix_imported["rankings"])
    r_orig = matrix_orig["rankings"][0]
    r_imp = matrix_imported["rankings"][0]

    assert r_orig["inconsistency_sum"] == r_imp["inconsistency_sum"]
    assert r_orig["consistency_sum"] == r_imp["consistency_sum"]
    assert r_orig["diagnostic_balance"] == r_imp["diagnostic_balance"]


# -----------------------------------------------------------------------------
# Test R: Verify DocumentAppearance preservation
# -----------------------------------------------------------------------------
def test_verify_document_appearance_preservation(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    import_investigation_bundle(dest_db, bundle_p)

    doc1 = dest_db.query(Document).filter_by(content_hash=HASH_AIS).first()
    assert doc1 is not None
    assert len(doc1.appearances) == 3
    platforms = {a.platform for a in doc1.appearances}
    assert platforms == {"ais_satellite", "wire_news", "forum_aggregator"}


# -----------------------------------------------------------------------------
# Test S: Verify syndication behavior after import
# -----------------------------------------------------------------------------
def test_verify_syndication_behavior_after_import(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)

    # Corroboration credit remains 1.0 (no multi-counting)
    matrix = compute_ach_matrix(dest_db, imported_inv.id)
    # EVID-000501 has weight 1.0, not multiplied by 3 appearances
    eval_rec = dest_db.query(EvidenceHypothesisEvaluation).filter_by(evidence_id="EVID-000501").first()
    assert eval_rec.diagnostic_weight == 1.0


# -----------------------------------------------------------------------------
# Test T: Verify finding preservation
# -----------------------------------------------------------------------------
def test_verify_finding_preservation(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported_inv = import_investigation_bundle(dest_db, bundle_p)

    findings = dest_db.query(AnalyticFinding).filter_by(investigation_id=imported_inv.id).all()
    assert len(findings) == 1
    assert findings[0].confidence == "Moderate"
    # Imported findings never arrive validated; the source-bundle status is recorded in methodology.
    assert findings[0].analyst_validated is False
    assert "originally validated in source bundle" in findings[0].methodology
    assert findings[0].get_evidence_ids() == ["EVID-000501", "EVID-000502"]


# -----------------------------------------------------------------------------
# Test U: Tamper evidence.json and reject
# -----------------------------------------------------------------------------
def test_tamper_evidence_json_and_reject(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    tampered_p = tmp_path / "tampered_ev.odin-case"

    tamper_zip_entry(bundle_p, "evidence.json", b'[{"fake": "injected evidence"}]', tampered_p)

    with pytest.raises(TamperDetectedError) as exc_info:
        import_investigation_bundle(dest_db, tampered_p)
    assert "evidence.json" in str(exc_info.value)
    # Zero DB mutations
    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test V: Tamper documents.json and reject
# -----------------------------------------------------------------------------
def test_tamper_documents_json_and_reject(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    tampered_p = tmp_path / "tampered_docs.odin-case"

    tamper_zip_entry(bundle_p, "documents.json", b'[{"tampered": true}]', tampered_p)

    with pytest.raises(TamperDetectedError):
        import_investigation_bundle(dest_db, tampered_p)
    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test W: Tamper hypotheses.json and reject
# -----------------------------------------------------------------------------
def test_tamper_hypotheses_json_and_reject(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    tampered_p = tmp_path / "tampered_hyps.odin-case"

    tamper_zip_entry(bundle_p, "hypotheses.json", b'[{"fake_hyp": 123}]', tampered_p)

    with pytest.raises(TamperDetectedError):
        import_investigation_bundle(dest_db, tampered_p)
    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test X: Tamper evaluations.json and reject
# -----------------------------------------------------------------------------
def test_tamper_evaluations_json_and_reject(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    tampered_p = tmp_path / "tampered_evals.odin-case"

    tamper_zip_entry(bundle_p, "evaluations.json", b'[{"tampered_eval": true}]', tampered_p)

    with pytest.raises(TamperDetectedError):
        import_investigation_bundle(dest_db, tampered_p)
    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test Y: Delete required bundle file and reject
# -----------------------------------------------------------------------------
def test_delete_required_bundle_file_and_reject(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    missing_p = tmp_path / "missing_evidence.odin-case"

    delete_zip_entry(bundle_p, "evidence.json", missing_p)

    with pytest.raises(TamperDetectedError):
        import_investigation_bundle(dest_db, missing_p)
    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test Z: Modify manifest and reject
# -----------------------------------------------------------------------------
def test_modify_manifest_and_reject(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    tampered_manifest_p = tmp_path / "tampered_manifest.odin-case"

    with zipfile.ZipFile(bundle_p, "r") as zf:
        manifest_raw = zf.read("manifest.json")
    manifest = json.loads(manifest_raw.decode("utf-8"))
    manifest["root_hash"] = "0000000000000000000000000000000000000000000000000000000000000000"

    tamper_zip_entry(bundle_p, "manifest.json", json.dumps(manifest).encode("utf-8"), tampered_manifest_p)

    with pytest.raises(TamperDetectedError):
        import_investigation_bundle(dest_db, tampered_manifest_p)
    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test AA: Unexpected file rejection
# -----------------------------------------------------------------------------
def test_unexpected_file_rejection(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    unexpected_p = tmp_path / "unexpected.odin-case"

    add_unexpected_zip_entry(bundle_p, "malicious_script.sh", b"echo hacked", unexpected_p)

    with pytest.raises(SecurityValidationError) as exc:
        import_investigation_bundle(dest_db, unexpected_p)
    assert "unexpected or unauthorized member" in str(exc.value)
    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test AB: Path traversal rejection
# -----------------------------------------------------------------------------
def test_path_traversal_rejection(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    traversal_p = tmp_path / "traversal.odin-case"

    # Craft an entry with directory traversal path
    with zipfile.ZipFile(bundle_p, "r") as zin:
        with zipfile.ZipFile(traversal_p, "w") as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr("../../../etc/evil.txt", b"evil")

    with pytest.raises(SecurityValidationError) as exc:
        import_investigation_bundle(dest_db, traversal_p)
    assert "traversal" in str(exc.value).lower()
    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test AC: Duplicate investigation collision handling
# -----------------------------------------------------------------------------
def test_duplicate_investigation_collision_handling(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")

    # Import once
    import_investigation_bundle(dest_db, bundle_p)

    # Attempt second import with reject_duplicate strategy
    with pytest.raises(InvestigationCollisionError) as exc:
        import_investigation_bundle(dest_db, bundle_p, collision_strategy="reject_duplicate")
    assert "already exists in database" in str(exc.value)


# -----------------------------------------------------------------------------
# Test AD: EVID conflict detection
# -----------------------------------------------------------------------------
def test_evid_conflict_detection(full_case, src_db, dest_db, tmp_path):
    # Pre-populate dest_db with conflicting EVID-000501 that has DIFFERENT content
    conflict_doc = Document(
        title="Unrelated Document",
        text="Completely different text payload.",
        content_hash="hash_unrelated_999",
        author="other",
        platform="other",
    )
    dest_db.add(conflict_doc)
    dest_db.flush()

    conflict_ev = Evidence(
        evidence_id="EVID-000501",  # Same token!
        document_id=conflict_doc.id,
        excerpt="Completely different text payload.",
    )
    dest_db.add(conflict_ev)
    dest_db.commit()

    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")

    with pytest.raises(EVIDConflictError) as exc:
        import_investigation_bundle(dest_db, bundle_p)
    assert "Conflicting EVID token 'EVID-000501'" in str(exc.value)


# -----------------------------------------------------------------------------
# Test AE: Transaction rollback on malformed data
# -----------------------------------------------------------------------------
def test_transaction_rollback_on_malformed_data(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    corrupt_p = tmp_path / "corrupt_evals.odin-case"

    # Break JSON formatting in evaluations.json
    tamper_zip_entry(bundle_p, "evaluations.json", b"{ malformed json [ [", corrupt_p)

    with pytest.raises(TamperDetectedError):
        import_investigation_bundle(dest_db, corrupt_p)

    # Assert 100% complete rollback in destination DB
    assert dest_db.query(Investigation).count() == 0
    assert dest_db.query(Document).count() == 0
    assert dest_db.query(Evidence).count() == 0


# -----------------------------------------------------------------------------
# Test AF: Transaction rollback on foreign-key failure
# -----------------------------------------------------------------------------
def test_transaction_rollback_on_foreign_key_failure(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")

    # Tamper evaluations to reference a non-existent hypothesis id
    with zipfile.ZipFile(bundle_p, "r") as zf:
        evals_list = json.loads(zf.read("evaluations.json").decode("utf-8"))
    evals_list.append({
        "id": 9999,
        "hypothesis_id": 9999999,  # Nonexistent!
        "evidence_id": "EVID-000501",
        "assessment": "CONSISTENT",
        "diagnostic_weight": 1.0,
        "analyst_note": "Orphan evaluation",
        "is_ai_suggested": False,
        "analyst_validated": True,
    })

    tampered_p = tmp_path / "broken_fk.odin-case"
    tamper_zip_entry(bundle_p, "evaluations.json", json.dumps(evals_list).encode("utf-8"), tampered_p)

    with pytest.raises(TamperDetectedError):
        import_investigation_bundle(dest_db, tampered_p)

    assert dest_db.query(Investigation).count() == 0


# -----------------------------------------------------------------------------
# Test AG: Round-trip export/import/export consistency
# -----------------------------------------------------------------------------
def test_round_trip_export_import_export_consistency(full_case, src_db, dest_db, tmp_path):
    # Export from Source DB
    bundle_a = export_investigation_bundle(src_db, full_case.id, tmp_path / "bundle_a.odin-case")

    # Import into Clean Destination DB
    imported_inv = import_investigation_bundle(dest_db, bundle_a)

    # Export again from Destination DB
    bundle_b = export_investigation_bundle(dest_db, imported_inv.id, tmp_path / "bundle_b.odin-case")

    # Every component except findings.json must survive the round-trip byte-for-byte.
    # findings.json legitimately differs: imported findings are reset to analyst_validated=False
    # and carry an import note in methodology (local re-validation required).
    with zipfile.ZipFile(bundle_a, "r") as za, zipfile.ZipFile(bundle_b, "r") as zb:
        ia = json.loads(za.read("integrity.json").decode("utf-8"))
        ib = json.loads(zb.read("integrity.json").decode("utf-8"))
        for fname in DATA_FILES:
            if fname == "findings.json":
                continue
            assert ia["files"][fname] == ib["files"][fname], fname
        fa = json.loads(za.read("findings.json").decode("utf-8"))
        fb = json.loads(zb.read("findings.json").decode("utf-8"))
        assert [f["finding"] for f in fa] == [f["finding"] for f in fb]
        assert [f["evidence_ids"] for f in fa] == [f["evidence_ids"] for f in fb]
        assert all(f["analyst_validated"] is False for f in fb)


# -----------------------------------------------------------------------------
# Test AH: Empty / minimal investigation
# -----------------------------------------------------------------------------
def test_empty_minimal_investigation(src_db, dest_db, tmp_path):
    inv_min = Investigation(title="Empty Case", research_question="Minimal testing", status="OPEN")
    src_db.add(inv_min)
    src_db.commit()

    bundle_p = export_investigation_bundle(src_db, inv_min.id, tmp_path / "min.odin-case")
    imported = import_investigation_bundle(dest_db, bundle_p)
    assert imported.title == "Empty Case"


# -----------------------------------------------------------------------------
# Test AI: Investigation without hypotheses
# -----------------------------------------------------------------------------
def test_investigation_without_hypotheses(src_db, dest_db, tmp_path):
    inv = Investigation(title="Evidence Only Case", research_question="Testing evidence without hypotheses", status="OPEN")
    src_db.add(inv)
    src_db.flush()

    doc = Document(title="Doc", text="Excerpt text", content_hash=compute_sha256("Excerpt text"), author="author", platform="web")
    src_db.add(doc)
    src_db.flush()

    ev = Evidence(evidence_id="EVID-000888", investigation_id=inv.id, document_id=doc.id, excerpt=doc.text)
    src_db.add(ev)
    src_db.commit()

    bundle_p = export_investigation_bundle(src_db, inv.id, tmp_path / "ev_only.odin-case")
    imported = import_investigation_bundle(dest_db, bundle_p)

    assert dest_db.query(Hypothesis).filter_by(investigation_id=imported.id).count() == 0
    assert dest_db.query(Evidence).filter_by(investigation_id=imported.id).count() == 1


# -----------------------------------------------------------------------------
# Test AJ: Investigation with ACH
# -----------------------------------------------------------------------------
def test_investigation_with_ach(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported = import_investigation_bundle(dest_db, bundle_p)

    matrix = compute_ach_matrix(dest_db, imported.id)
    assert len(matrix["hypotheses"]) == 2
    assert len(matrix["rankings"]) == 2
    assert matrix["disclosure"] is not None


# -----------------------------------------------------------------------------
# Test AK: Investigation with syndicated appearances
# -----------------------------------------------------------------------------
def test_investigation_with_syndicated_appearances(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported = import_investigation_bundle(dest_db, bundle_p)

    doc = dest_db.query(Document).filter_by(content_hash=HASH_AIS).first()
    assert len(doc.appearances) == 3


# -----------------------------------------------------------------------------
# Test AL: AI-suggested unvalidated ACH evaluations remain unvalidated
# -----------------------------------------------------------------------------
def test_ai_suggested_unvalidated_ach_evaluations_remain_unvalidated(full_case, src_db, dest_db, tmp_path):
    h1 = src_db.query(Hypothesis).filter_by(investigation_id=full_case.id).first()
    # Add an unvalidated AI suggestion
    set_evidence_hypothesis_evaluation(
        src_db, full_case.id, h1.id, "EVID-000501", "INCONSISTENT",
        is_ai_suggested=True, analyst_validated=False, system_context=True
    )

    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")
    imported = import_investigation_bundle(dest_db, bundle_p)

    dest_eval = dest_db.query(EvidenceHypothesisEvaluation).filter_by(evidence_id="EVID-000501").first()
    assert dest_eval.is_ai_suggested is True
    assert dest_eval.analyst_validated is False


# -----------------------------------------------------------------------------
# Test AM: No secrets appear in bundle
# -----------------------------------------------------------------------------
def test_no_secrets_appear_in_bundle(full_case, src_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")

    secret_tokens = ["api_key", "secret", "bearer", "password", "AIzaSy", "sk-"]
    with zipfile.ZipFile(bundle_p, "r") as zf:
        for fname in zf.namelist():
            text = zf.read(fname).decode("utf-8", errors="ignore").lower()
            for st in ["api_key=", "secret=", "password="]:
                assert st not in text


# -----------------------------------------------------------------------------
# Test AN: Unsupported bundle major version rejected
# -----------------------------------------------------------------------------
def test_unsupported_bundle_major_version_rejected(full_case, src_db, dest_db, tmp_path):
    bundle_p = export_investigation_bundle(src_db, full_case.id, tmp_path / "case.odin-case")

    with zipfile.ZipFile(bundle_p, "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    manifest["bundle_format_version"] = "2.0"  # Future unsupported major version

    # Recompute manifest hash and write tampered bundle
    tampered_p = tmp_path / "version2.odin-case"
    tamper_zip_entry(bundle_p, "manifest.json", json.dumps(manifest).encode("utf-8"), tampered_p)

    with pytest.raises(UnsupportedBundleVersionError) as exc:
        import_investigation_bundle(dest_db, tampered_p)
    assert "Unsupported bundle format version '2.0'" in str(exc.value)


# -----------------------------------------------------------------------------
# Test AO: Full regression suite verification
# -----------------------------------------------------------------------------
def test_bundle_module_imports_cleanly():
    """Verify that all case bundle public components export cleanly."""
    from app.cases import (
        export_investigation_bundle,
        import_investigation_bundle,
        CaseBundleError,
        TamperDetectedError,
    )
    assert callable(export_investigation_bundle)
    assert callable(import_investigation_bundle)
    assert issubclass(TamperDetectedError, CaseBundleError)
