"""
Phase 3B Comprehensive Test Suite: Analysis of Competing Hypotheses (ACH) & Structured Hypothesis Testing.

Validates the full ACH subsystem across 31 critical functional tests (A through AE):
A. Create investigation with 3 competing hypotheses.
B. Persist hypotheses correctly.
C. Attach multiple evidence items.
D. Evaluate evidence differently across hypotheses.
E. Enforce unique hypothesis/evidence evaluation.
F. Verify CONSISTENT behavior.
G. Verify INCONSISTENT behavior.
H. Verify NEUTRAL behavior.
I. Verify NOT_ESTABLISHED behavior.
J. Verify unassessed cells are not silently treated as NEUTRAL.
K. Verify deterministic inconsistency scoring.
L. Verify diagnostic balance.
M. Verify hypothesis ranking (Heuer inconsistency minimization).
N. Verify highly diagnostic evidence.
O. Verify moderately diagnostic evidence.
P. Verify non-diagnostic evidence.
Q. Verify contradictory evidence extraction.
R. Verify cross-investigation rejection.
S. Verify transaction rollback.
T. Verify syndicated appearances do not multiply evidence weight.
U. Verify deleting evaluation preserves Evidence.
V. Verify deleting hypothesis preserves Evidence.
W. Verify AI suggestions are unvalidated.
X. Verify unvalidated AI evaluations are excluded from authoritative scoring.
Y. Verify invented EVID tokens are rejected by citation firewall.
Z. Verify existing reports remain compatible.
AA. Verify investigations without ACH still work.
AB. Verify ACH reports contain the required disclaimer.
AC. Verify counterfactual missing indicators become NOT_ESTABLISHED.
AD. Verify full investigation isolation.
AE. Verify database integrity.
"""

import pytest
from datetime import datetime, timezone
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
)
from app.investigations.ach import (
    compute_ach_matrix,
    classify_evidence_diagnosticity,
    format_ach_summary_markdown,
    ACH_DISCLOSURE,
)
from app.investigations.workflow import (
    create_hypothesis,
    update_hypothesis,
    delete_hypothesis,
    set_evidence_hypothesis_evaluation,
    delete_evaluation,
    validate_evaluation,
    attach_evidence_to_investigation,
    CrossInvestigationBoundaryError,
)
from app.ai.counterfactual import (
    suggest_candidate_hypotheses,
    suggest_evidence_evaluations,
    generate_counterfactual_indicators,
    COUNTERFACTUAL_DISCLOSURE,
)
from app.reporting.analyst_report import generate_analyst_report
from app.evidence.citations import validate_citations


@pytest.fixture
def ach_db():
    """In-memory SQLite database for isolated ACH testing."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def base_case(ach_db):
    """Investigation with 3 competing hypotheses and 4 evidence items."""
    # Create Investigation
    inv = Investigation(
        title="Operation Boreas: Arctic Communication Blackout",
        research_question="What caused the 48-hour communication outage at Station Nord?",
        status="OPEN",
    )
    ach_db.add(inv)
    ach_db.flush()

    # Create 3 Competing Hypotheses
    _, _, _ = create_hypothesis(
        ach_db, inv.id,
        "H1: Extreme Geomagnetic Solar Event",
        "The blackout was caused by an unpredicted severe geomagnetic storm inducing ionospheric disruption.",
        status="ACTIVE", system_context=True,
    )
    _, _, _ = create_hypothesis(
        ach_db, inv.id,
        "H2: Physical Undersea Cable Sabotage",
        "The fiber-optic link was physically severed by an external maritime actor.",
        status="ACTIVE", system_context=True,
    )
    _, _, _ = create_hypothesis(
        ach_db, inv.id,
        "H3: Internal Telecommunications Software Fault",
        "A botched firmware update caused cascading failovers across the redundant satellite relays.",
        status="ACTIVE", system_context=True,
    )

    # Create 4 Evidence items
    source = Source(name="Arctic Maritime Monitor", platform="telemetry", url="https://arctic.example.org")
    ach_db.add(source)
    ach_db.flush()

    doc1 = Document(
        source_id=source.id,
        title="NOAA Space Weather Alert",
        text="Kp index reached 8.7 indicating severe G4-class geomagnetic storm during the outage.",
        author="noaa_swpc",
        platform="noaa",
        content_hash="hash_geomag_001",
    )
    doc2 = Document(
        source_id=source.id,
        title="Acoustic Sonar Sweep",
        text="Hydrophone arrays detected zero surface or submarine vessel signatures in the vicinity.",
        author="coast_guard",
        platform="maritime_sonar",
        content_hash="hash_sonar_002",
    )
    doc3 = Document(
        source_id=source.id,
        title="Relay Switch Firmware Log",
        text="Router syslog timestamped at 02:14:00Z shows crash trace in routing daemon following firmware v4.2 update.",
        author="nord_sysadmin",
        platform="internal_logs",
        content_hash="hash_syslog_003",
    )
    doc4 = Document(
        source_id=source.id,
        title="Atmospheric Ionization Sensor Data",
        text="Total electron content (TEC) anomaly registered across northern latitudes corresponding with satellite link loss.",
        author="geomag_institute",
        platform="sensor_net",
        content_hash="hash_ion_004",
    )
    ach_db.add_all([doc1, doc2, doc3, doc4])
    ach_db.flush()

    ev1 = Evidence(
        evidence_id="EVID-000101",
        investigation_id=inv.id,
        document_id=doc1.id,
        source_id=source.id,
        excerpt=doc1.text,
    )
    ev2 = Evidence(
        evidence_id="EVID-000102",
        investigation_id=inv.id,
        document_id=doc2.id,
        source_id=source.id,
        excerpt=doc2.text,
    )
    ev3 = Evidence(
        evidence_id="EVID-000103",
        investigation_id=inv.id,
        document_id=doc3.id,
        source_id=source.id,
        excerpt=doc3.text,
    )
    ev4 = Evidence(
        evidence_id="EVID-000104",
        investigation_id=inv.id,
        document_id=doc4.id,
        source_id=source.id,
        excerpt=doc4.text,
    )
    ach_db.add_all([ev1, ev2, ev3, ev4])
    ach_db.commit()

    return inv


# -----------------------------------------------------------------------------
# Test A: Create investigation with 3 competing hypotheses
# -----------------------------------------------------------------------------
def test_create_investigation_with_3_competing_hypotheses(base_case, ach_db):
    inv = base_case
    hypotheses = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()
    assert len(hypotheses) == 3
    titles = [h.title for h in hypotheses]
    assert any("Geomagnetic" in t for t in titles)
    assert any("Cable Sabotage" in t for t in titles)
    assert any("Software Fault" in t for t in titles)


# -----------------------------------------------------------------------------
# Test B: Persist hypotheses correctly
# -----------------------------------------------------------------------------
def test_persist_hypotheses_correctly(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()
    assert h1 is not None
    assert h1.status == "ACTIVE"
    assert h1.created_at is not None
    assert h1.updated_at is not None
    assert len(h1.description) > 10


# -----------------------------------------------------------------------------
# Test C: Attach multiple evidence items
# -----------------------------------------------------------------------------
def test_attach_multiple_evidence_items(base_case, ach_db):
    inv = base_case
    ev_items = ach_db.query(Evidence).filter_by(investigation_id=inv.id).all()
    assert len(ev_items) == 4
    ev_ids = [e.evidence_id for e in ev_items]
    assert "EVID-000101" in ev_ids
    assert "EVID-000104" in ev_ids


# -----------------------------------------------------------------------------
# Test D: Evaluate evidence differently across hypotheses
# -----------------------------------------------------------------------------
def test_evaluate_evidence_differently_across_hypotheses(base_case, ach_db):
    inv = base_case
    hyps = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()
    h1, h2, h3 = hyps[0], hyps[1], hyps[2]

    # Evaluate EVID-000101 (Solar event)
    # Consistent with H1 (Solar), Inconsistent with H2 (Sabotage), Neutral with H3 (Software)
    e1, s1, _ = set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", system_context=True)
    e2, s2, _ = set_evidence_hypothesis_evaluation(ach_db, inv.id, h2.id, "EVID-000101", "INCONSISTENT", system_context=True)
    e3, s3, _ = set_evidence_hypothesis_evaluation(ach_db, inv.id, h3.id, "EVID-000101", "NEUTRAL", system_context=True)

    assert s1 and s2 and s3
    assert e1.assessment == "CONSISTENT"
    assert e2.assessment == "INCONSISTENT"
    assert e3.assessment == "NEUTRAL"


# -----------------------------------------------------------------------------
# Test E: Enforce unique hypothesis/evidence evaluation (Upsert)
# -----------------------------------------------------------------------------
def test_enforce_unique_hypothesis_evidence_evaluation(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()

    # Insert initial evaluation
    eval1, ok1, _ = set_evidence_hypothesis_evaluation(
        ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", diagnostic_weight=1.0, system_context=True
    )
    assert ok1
    assert eval1.assessment == "CONSISTENT"

    # Update same cell (should mutate, not create duplicate)
    eval2, ok2, _ = set_evidence_hypothesis_evaluation(
        ach_db, inv.id, h1.id, "EVID-000101", "INCONSISTENT", diagnostic_weight=1.5, system_context=True
    )
    assert ok2
    assert eval2.id == eval1.id
    assert eval2.assessment == "INCONSISTENT"
    assert eval2.diagnostic_weight == 1.5

    # Check database count
    count = ach_db.query(EvidenceHypothesisEvaluation).filter_by(
        hypothesis_id=h1.id, evidence_id="EVID-000101"
    ).count()
    assert count == 1


# -----------------------------------------------------------------------------
# Test F: Verify CONSISTENT behavior
# -----------------------------------------------------------------------------
def test_verify_consistent_behavior(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()

    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", diagnostic_weight=1.2, system_context=True)
    matrix = compute_ach_matrix(ach_db, inv.id)
    r1 = [r for r in matrix["rankings"] if r["hypothesis_id"] == h1.id][0]

    assert r1["consistency_sum"] == 1.2
    assert r1["inconsistency_sum"] == 0.0
    assert r1["diagnostic_balance"] == 1.2


# -----------------------------------------------------------------------------
# Test G: Verify INCONSISTENT behavior
# -----------------------------------------------------------------------------
def test_verify_inconsistent_behavior(base_case, ach_db):
    inv = base_case
    h2 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()[1]

    set_evidence_hypothesis_evaluation(ach_db, inv.id, h2.id, "EVID-000102", "INCONSISTENT", diagnostic_weight=1.8, system_context=True)
    matrix = compute_ach_matrix(ach_db, inv.id)
    r2 = [r for r in matrix["rankings"] if r["hypothesis_id"] == h2.id][0]

    assert r2["inconsistency_sum"] == 1.8
    assert r2["consistency_sum"] == 0.0
    assert r2["diagnostic_balance"] == -1.8


# -----------------------------------------------------------------------------
# Test H: Verify NEUTRAL behavior
# -----------------------------------------------------------------------------
def test_verify_neutral_behavior(base_case, ach_db):
    inv = base_case
    h3 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()[2]

    set_evidence_hypothesis_evaluation(ach_db, inv.id, h3.id, "EVID-000101", "NEUTRAL", system_context=True)
    matrix = compute_ach_matrix(ach_db, inv.id)
    r3 = [r for r in matrix["rankings"] if r["hypothesis_id"] == h3.id][0]

    assert r3["neutral_count"] == 1
    assert r3["consistency_sum"] == 0.0
    assert r3["inconsistency_sum"] == 0.0
    assert r3["diagnostic_balance"] == 0.0


# -----------------------------------------------------------------------------
# Test I: Verify NOT_ESTABLISHED behavior
# -----------------------------------------------------------------------------
def test_verify_not_established_behavior(base_case, ach_db):
    inv = base_case
    h3 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()[2]

    set_evidence_hypothesis_evaluation(ach_db, inv.id, h3.id, "EVID-000102", "NOT_ESTABLISHED", system_context=True)
    matrix = compute_ach_matrix(ach_db, inv.id)
    r3 = [r for r in matrix["rankings"] if r["hypothesis_id"] == h3.id][0]

    assert r3["not_established_count"] == 1
    assert r3["consistency_sum"] == 0.0
    assert r3["inconsistency_sum"] == 0.0
    assert r3["diagnostic_balance"] == 0.0


# -----------------------------------------------------------------------------
# Test J: Verify unassessed cells are not silently treated as NEUTRAL
# -----------------------------------------------------------------------------
def test_verify_unassessed_cells_are_not_silently_neutral(base_case, ach_db):
    inv = base_case
    # 4 evidence items attached, 0 evaluated
    matrix = compute_ach_matrix(ach_db, inv.id)
    for r in matrix["rankings"]:
        assert r["neutral_count"] == 0  # NOT silently neutral!
        assert r["unassessed_count"] == 4
        assert r["consistency_sum"] == 0.0
        assert r["inconsistency_sum"] == 0.0


# -----------------------------------------------------------------------------
# Test K: Verify deterministic inconsistency scoring
# -----------------------------------------------------------------------------
def test_verify_deterministic_inconsistency_scoring(base_case, ach_db):
    inv = base_case
    h2 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()[1]

    # Two inconsistent items with different diagnostic weights
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h2.id, "EVID-000101", "INCONSISTENT", diagnostic_weight=1.5, system_context=True)
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h2.id, "EVID-000102", "INCONSISTENT", diagnostic_weight=0.8, system_context=True)

    matrix = compute_ach_matrix(ach_db, inv.id)
    r2 = [r for r in matrix["rankings"] if r["hypothesis_id"] == h2.id][0]
    assert r2["inconsistency_sum"] == 2.3


# -----------------------------------------------------------------------------
# Test L: Verify diagnostic balance
# -----------------------------------------------------------------------------
def test_verify_diagnostic_balance(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()

    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", diagnostic_weight=1.0, system_context=True)
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000104", "CONSISTENT", diagnostic_weight=1.5, system_context=True)
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000103", "INCONSISTENT", diagnostic_weight=0.7, system_context=True)

    matrix = compute_ach_matrix(ach_db, inv.id)
    r1 = [r for r in matrix["rankings"] if r["hypothesis_id"] == h1.id][0]
    assert r1["consistency_sum"] == 2.5
    assert r1["inconsistency_sum"] == 0.7
    assert r1["diagnostic_balance"] == 1.8


# -----------------------------------------------------------------------------
# Test M: Verify hypothesis ranking (Heuer inconsistency minimization)
# -----------------------------------------------------------------------------
def test_verify_hypothesis_ranking(base_case, ach_db):
    inv = base_case
    hyps = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()
    h1, h2, h3 = hyps[0], hyps[1], hyps[2]

    # Case where H1 has 10 consistent items, but 2 inconsistent
    # Case where H2 has 1 consistent item, but 0 inconsistent
    # In Heuer ACH, H2 ranks HIGHER (Rank 1) because ACH aims to eliminate hypotheses by contradiction!
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", diagnostic_weight=2.0, system_context=True)
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000104", "CONSISTENT", diagnostic_weight=2.0, system_context=True)
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000102", "INCONSISTENT", diagnostic_weight=1.5, system_context=True)

    set_evidence_hypothesis_evaluation(ach_db, inv.id, h2.id, "EVID-000103", "CONSISTENT", diagnostic_weight=1.0, system_context=True)
    # H2 has 0 inconsistency!

    matrix = compute_ach_matrix(ach_db, inv.id)
    rankings = matrix["rankings"]

    # Rank 1 must be H2 or H3 (lowest inconsistency sum: 0.0), H1 must rank below them due to inconsistency
    assert rankings[0]["inconsistency_sum"] == 0.0
    h1_rank = [r["rank"] for r in rankings if r["hypothesis_id"] == h1.id][0]
    assert h1_rank > 1


# -----------------------------------------------------------------------------
# Test N: Verify highly diagnostic evidence
# -----------------------------------------------------------------------------
def test_verify_highly_diagnostic_evidence(base_case, ach_db):
    inv = base_case
    hyps = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()
    h1, h2 = hyps[0], hyps[1]

    # EVID-000101 is CONSISTENT with H1, INCONSISTENT with H2
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", system_context=True)
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h2.id, "EVID-000101", "INCONSISTENT", system_context=True)

    matrix = compute_ach_matrix(ach_db, inv.id)
    diag = matrix["diagnostic_summary"]
    assert "EVID-000101" in diag["highly_diagnostic"]


# -----------------------------------------------------------------------------
# Test O: Verify moderately diagnostic evidence
# -----------------------------------------------------------------------------
def test_verify_moderately_diagnostic_evidence(base_case, ach_db):
    inv = base_case
    hyps = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()
    h1, h2 = hyps[0], hyps[1]

    # EVID-000102 is CONSISTENT with H1, NEUTRAL with H2
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000102", "CONSISTENT", system_context=True)
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h2.id, "EVID-000102", "NEUTRAL", system_context=True)

    matrix = compute_ach_matrix(ach_db, inv.id)
    diag = matrix["diagnostic_summary"]
    assert "EVID-000102" in diag["moderately_diagnostic"]


# -----------------------------------------------------------------------------
# Test P: Verify non-diagnostic evidence
# -----------------------------------------------------------------------------
def test_verify_non_diagnostic_evidence(base_case, ach_db):
    inv = base_case
    hyps = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()

    # EVID-000103 is CONSISTENT across all 3 hypotheses
    for h in hyps:
        set_evidence_hypothesis_evaluation(ach_db, inv.id, h.id, "EVID-000103", "CONSISTENT", system_context=True)

    matrix = compute_ach_matrix(ach_db, inv.id)
    diag = matrix["diagnostic_summary"]
    assert "EVID-000103" in diag["non_diagnostic"]


# -----------------------------------------------------------------------------
# Test Q: Verify contradictory evidence extraction
# -----------------------------------------------------------------------------
def test_verify_contradictory_evidence_extraction(base_case, ach_db):
    inv = base_case
    h2 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()[1]

    set_evidence_hypothesis_evaluation(
        ach_db, inv.id, h2.id, "EVID-000102", "INCONSISTENT", diagnostic_weight=1.5, analyst_note="No sonar contacts observed.", system_context=True
    )

    matrix = compute_ach_matrix(ach_db, inv.id)
    contradictions = matrix["contradictory_evidence"].get(str(h2.id), [])
    assert len(contradictions) == 1
    assert contradictions[0]["evidence_id"] == "EVID-000102"
    assert contradictions[0]["diagnostic_weight"] == 1.5
    assert "sonar" in contradictions[0]["analyst_note"].lower()


# -----------------------------------------------------------------------------
# Test R: Verify cross-investigation rejection
# -----------------------------------------------------------------------------
def test_verify_cross_investigation_rejection(base_case, ach_db):
    inv1 = base_case

    # Create Case 2
    inv2 = Investigation(title="Case 2: Red Sea Escort", research_question="Telemetry inquiry", status="OPEN")
    ach_db.add(inv2)
    ach_db.flush()

    h_case2, _, _ = create_hypothesis(ach_db, inv2.id, "H_Other: External Campaign", "Case 2 hypothesis", system_context=True)

    # Attempt to evaluate Case 1 evidence (EVID-000101) against Case 2 hypothesis
    eval_rec, success, msg = set_evidence_hypothesis_evaluation(
        ach_db, inv2.id, h_case2.id, "EVID-000101", "CONSISTENT", system_context=True
    )
    assert not success
    assert eval_rec is None
    assert "Cross-investigation evaluation rejected" in msg

    # Test with explicit exception flag
    with pytest.raises(CrossInvestigationBoundaryError):
        set_evidence_hypothesis_evaluation(
            ach_db, inv2.id, h_case2.id, "EVID-000101", "CONSISTENT", raise_on_cross_case=True, system_context=True
        )


# -----------------------------------------------------------------------------
# Test S: Verify transaction rollback
# -----------------------------------------------------------------------------
def test_verify_transaction_rollback(base_case, ach_db):
    inv1 = base_case
    inv2 = Investigation(title="Case 2", research_question="Rollback test", status="OPEN")
    ach_db.add(inv2)
    ach_db.flush()
    h2, _, _ = create_hypothesis(ach_db, inv2.id, "H_Case2", "Case 2 hypothesis", system_context=True)

    count_before = ach_db.query(EvidenceHypothesisEvaluation).count()
    set_evidence_hypothesis_evaluation(ach_db, inv2.id, h2.id, "EVID-000101", "CONSISTENT", system_context=True)
    count_after = ach_db.query(EvidenceHypothesisEvaluation).count()

    assert count_before == count_after


# -----------------------------------------------------------------------------
# Test T: Verify syndicated appearances do not multiply evidence weight
# -----------------------------------------------------------------------------
def test_verify_syndicated_appearances_do_not_multiply_evidence_weight(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()

    # Create canonical doc with 5 appearances
    source = ach_db.query(Source).first()
    canonical_doc = Document(
        source_id=source.id,
        title="Syndicated Wire Story",
        text="Wire story republished across 5 distinct news portals.",
        author="ap_wire",
        platform="ap_wire",
        content_hash="hash_synd_wire_0099",
    )
    ach_db.add(canonical_doc)
    ach_db.flush()

    for p in ["reuters", "bloomberg", "yahoo", "msn", "tech_times"]:
        app = DocumentAppearance(
            document_id=canonical_doc.id,
            source_id=source.id,
            platform=p,
            author=f"{p}_editor",
            url=f"https://{p}.example.com/story",
            publication_timestamp=datetime.now(timezone.utc),
        )
        ach_db.add(app)
    ach_db.flush()

    # Create 1 Evidence record
    ev_synd = Evidence(
        evidence_id="EVID-000999",
        investigation_id=inv.id,
        document_id=canonical_doc.id,
        source_id=source.id,
        excerpt=canonical_doc.text,
    )
    ach_db.add(ev_synd)
    ach_db.commit()

    # Evaluate against H1 as CONSISTENT with standard weight 1.0
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000999", "CONSISTENT", diagnostic_weight=1.0, system_context=True)
    matrix = compute_ach_matrix(ach_db, inv.id)
    r1 = [r for r in matrix["rankings"] if r["hypothesis_id"] == h1.id][0]

    # Must be 1.0, NOT 5.0!
    assert r1["consistency_sum"] == 1.0


# -----------------------------------------------------------------------------
# Test U: Verify deleting evaluation preserves Evidence
# -----------------------------------------------------------------------------
def test_verify_deleting_evaluation_preserves_evidence(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()

    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", system_context=True)
    eval_cnt = ach_db.query(EvidenceHypothesisEvaluation).count()
    assert eval_cnt > 0

    ok, _ = delete_evaluation(ach_db, inv.id, h1.id, "EVID-000101", system_context=True)
    assert ok

    # Underlying Evidence record remains intact
    ev = ach_db.query(Evidence).filter_by(evidence_id="EVID-000101").first()
    assert ev is not None
    assert ev.investigation_id == inv.id


# -----------------------------------------------------------------------------
# Test V: Verify deleting hypothesis preserves Evidence
# -----------------------------------------------------------------------------
def test_verify_deleting_hypothesis_preserves_evidence(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()

    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", system_context=True)
    h1_id = h1.id

    ok, _ = delete_hypothesis(ach_db, inv.id, h1_id, system_context=True)
    assert ok

    # Hypothesis deleted
    assert ach_db.query(Hypothesis).filter_by(id=h1_id).first() is None
    # Evaluation deleted
    assert ach_db.query(EvidenceHypothesisEvaluation).filter_by(hypothesis_id=h1_id).count() == 0
    # Evidence record preserved
    assert ach_db.query(Evidence).filter_by(evidence_id="EVID-000101").first() is not None


# -----------------------------------------------------------------------------
# Test W: Verify AI suggestions are unvalidated
# -----------------------------------------------------------------------------
def test_verify_ai_suggestions_are_unvalidated(base_case, ach_db):
    inv = base_case
    hyps = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()
    h1 = hyps[0]

    # Test candidate hypothesis suggestions
    hyp_suggestions = suggest_candidate_hypotheses(ach_db, inv.id)
    for hs in hyp_suggestions:
        assert hs["is_ai_suggested"] is True
        assert hs["analyst_validated"] is False

    # Test candidate evaluation suggestions
    eval_suggestions = suggest_evidence_evaluations(ach_db, inv.id, h1.id)
    for es in eval_suggestions:
        assert es["is_ai_suggested"] is True
        assert es["analyst_validated"] is False


# -----------------------------------------------------------------------------
# Test X: Verify unvalidated AI evaluations are excluded from authoritative scoring
# -----------------------------------------------------------------------------
def test_verify_unvalidated_ai_evaluations_excluded_from_authoritative_scoring(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()

    # Insert an unvalidated AI evaluation: INCONSISTENT (weight 2.0)
    set_evidence_hypothesis_evaluation(
        ach_db, inv.id, h1.id, "EVID-000101", "INCONSISTENT",
        diagnostic_weight=2.0, is_ai_suggested=True, analyst_validated=False, system_context=True
    )

    # Authoritative scoring (default: include_unvalidated=False)
    matrix_auth = compute_ach_matrix(ach_db, inv.id, include_unvalidated=False)
    r_auth = [r for r in matrix_auth["rankings"] if r["hypothesis_id"] == h1.id][0]
    assert r_auth["inconsistency_sum"] == 0.0  # Excluded!
    assert r_auth["unassessed_count"] == 4

    # Non-authoritative inspection (include_unvalidated=True)
    matrix_all = compute_ach_matrix(ach_db, inv.id, include_unvalidated=True)
    r_all = [r for r in matrix_all["rankings"] if r["hypothesis_id"] == h1.id][0]
    assert r_all["inconsistency_sum"] == 2.0  # Included in preview


# -----------------------------------------------------------------------------
# Test Y: Verify invented EVID tokens are rejected by citation firewall
# -----------------------------------------------------------------------------
def test_verify_invented_evid_tokens_rejected_by_citation_firewall(base_case, ach_db):
    inv = base_case
    authorized = {"EVID-000101", "EVID-000102", "EVID-000103", "EVID-000104"}
    fake_text = "According to [EVID-999999], an explosion was detected."

    audit = validate_citations(ach_db, fake_text, authorized_tokens=authorized)
    assert not audit["is_fully_sourced"]
    assert "EVID-999999" in audit["invalid_citations"]
    assert "EVID-999999" in audit["invented_citations"]


# -----------------------------------------------------------------------------
# Test Z: Verify existing reports remain compatible
# -----------------------------------------------------------------------------
def test_verify_existing_reports_remain_compatible(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()
    set_evidence_hypothesis_evaluation(ach_db, inv.id, h1.id, "EVID-000101", "CONSISTENT", system_context=True)

    rep = generate_analyst_report(ach_db, inv.id, system_context=True)
    assert rep["report_type"] == "Analyst Report"
    assert len(rep["sections"]) == 19
    assert "10. Alternative Explanations" in rep["sections"]

    sec10 = rep["sections"]["10. Alternative Explanations"]
    assert "Analysis of Competing Hypotheses" in sec10
    assert "Heuer Inconsistency Minimization" in sec10


# -----------------------------------------------------------------------------
# Test AA: Verify investigations without ACH still work
# -----------------------------------------------------------------------------
def test_verify_investigations_without_ach_still_work(ach_db):
    inv_empty = Investigation(
        title="Operation No-ACH: Standard OSINT Case",
        research_question="General inquiry with no hypotheses.",
        status="OPEN",
    )
    ach_db.add(inv_empty)
    ach_db.commit()

    rep = generate_analyst_report(ach_db, inv_empty.id, system_context=True)
    assert rep["report_type"] == "Analyst Report"
    assert len(rep["sections"]) == 19
    sec10 = rep["sections"]["10. Alternative Explanations"]
    assert "Observed message clustering may reflect authentic" in sec10


# -----------------------------------------------------------------------------
# Test AB: Verify ACH reports contain the required disclaimer
# -----------------------------------------------------------------------------
def test_verify_ach_reports_contain_required_disclaimer(base_case, ach_db):
    inv = base_case
    matrix = compute_ach_matrix(ach_db, inv.id)
    summary_md = format_ach_summary_markdown(matrix)

    assert ACH_DISCLOSURE in matrix["disclosure"]
    assert ACH_DISCLOSURE in summary_md
    assert "does NOT represent statistical probability or objective ground truth" in summary_md


# -----------------------------------------------------------------------------
# Test AC: Verify counterfactual missing indicators become NOT_ESTABLISHED
# -----------------------------------------------------------------------------
def test_verify_counterfactual_missing_indicators_become_not_established(base_case, ach_db):
    inv = base_case
    h1 = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).first()

    custom_indicators = [
        "Kp index reached 8.7 indicating severe geomagnetic storm",  # Matches EVID-000101
        "Unobserved quantum submarine communication laser ping from station 42",  # Missing
    ]

    cf = generate_counterfactual_indicators(ach_db, inv.id, h1.id, custom_indicators=custom_indicators)
    assert cf["total_indicators_tested"] == 2
    assert cf["observed_count"] == 1
    assert cf["not_established_count"] == 1

    indicators = cf["indicators"]
    assert indicators[0]["status"] == "OBSERVED"
    assert indicators[0]["matching_evidence_id"] == "EVID-000101"
    assert indicators[1]["status"] == "NOT_ESTABLISHED"
    assert indicators[1]["matching_evidence_id"] is None


# -----------------------------------------------------------------------------
# Test AD: Verify full investigation isolation
# -----------------------------------------------------------------------------
def test_verify_full_investigation_isolation(base_case, ach_db):
    inv1 = base_case

    # Create Case 2 with its own hypothesis and evidence
    inv2 = Investigation(title="Case 2", research_question="Isolated case", status="OPEN")
    ach_db.add(inv2)
    ach_db.flush()

    h_case2, _, _ = create_hypothesis(ach_db, inv2.id, "H_Case2_Sole", "Hypothesis 2 only", system_context=True)
    ev_case2 = Evidence(
        evidence_id="EVID-000201",
        investigation_id=inv2.id,
        excerpt="Case 2 evidence text only.",
    )
    ach_db.add(ev_case2)
    ach_db.commit()

    set_evidence_hypothesis_evaluation(ach_db, inv2.id, h_case2.id, "EVID-000201", "CONSISTENT", system_context=True)

    matrix1 = compute_ach_matrix(ach_db, inv1.id)
    matrix2 = compute_ach_matrix(ach_db, inv2.id)

    # Matrix 1 must NOT contain Case 2 hypothesis or evidence
    assert all(h["id"] != h_case2.id for h in matrix1["hypotheses"])
    assert "EVID-000201" not in matrix1["evidence_items"]

    # Matrix 2 must NOT contain Case 1 hypotheses or evidence
    assert len(matrix2["hypotheses"]) == 1
    assert matrix2["hypotheses"][0]["id"] == h_case2.id
    assert matrix2["evidence_items"] == ["EVID-000201"]


# -----------------------------------------------------------------------------
# Test AE: Verify database integrity
# -----------------------------------------------------------------------------
def test_verify_database_integrity(base_case, ach_db):
    inv = base_case
    hyps = ach_db.query(Hypothesis).filter_by(investigation_id=inv.id).all()
    set_evidence_hypothesis_evaluation(ach_db, inv.id, hyps[0].id, "EVID-000101", "CONSISTENT", system_context=True)
    set_evidence_hypothesis_evaluation(ach_db, inv.id, hyps[1].id, "EVID-000102", "INCONSISTENT", system_context=True)

    eval_cnt_before = ach_db.query(EvidenceHypothesisEvaluation).count()
    assert eval_cnt_before == 2

    # Cascade delete investigation
    inv_id = inv.id
    ach_db.delete(inv)
    ach_db.commit()

    # Investigation gone
    assert ach_db.query(Investigation).filter_by(id=inv_id).first() is None
    # Hypotheses cascade deleted
    assert ach_db.query(Hypothesis).filter_by(investigation_id=inv_id).count() == 0
    # Evaluations cascade deleted
    assert ach_db.query(EvidenceHypothesisEvaluation).count() == 0
