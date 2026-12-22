"""
Analytical Validation Evaluator Engine (Milestone 3 Phases 2-5).

Executes comprehensive, deterministic evaluation against the 14 curated benchmark scenarios:
- Phase 2: Investigation Relevance & Scoping
- Phase 3: Temporal Metrics & Boundary Conditions
- Phase 4: Evidence Traceability & Citation Integrity
- Phase 5: Thematic Quality & Semantic Isolation
"""

from typing import Dict, List, Any, Optional, Set, Tuple
from datetime import datetime, timezone, timedelta
from sqlalchemy.orm import Session
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Document,
    DocumentAppearance,
    Evidence,
    Investigation,
    Source,
    AnalyticFinding,
)
from app.investigations.scoping import (
    get_investigation_document_ids,
    get_investigation_documents,
    is_synthetic_document,
    is_synthetic_investigation,
    get_operational_catalog_documents,
)
from app.nlp.themes import detect_emerging_themes
from app.nlp.keywords import extract_keywords_tfidf, clean_text_for_nlp
from app.evidence.citations import validate_citations, sanitize_citations
from app.evaluation.benchmark_dataset import (
    BenchmarkScenario,
    BenchmarkDocSpec,
    build_benchmark_scenarios,
    populate_benchmark_database,
    get_benchmark_reference_time,
)
import hashlib


def _make_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class AnalyticalEvaluator:
    """
    Evaluator harness that executes quantitative benchmarks across the
    platform's analytical and statistical engines.
    """

    def __init__(
        self,
        session: Session,
        scenarios: Optional[List[BenchmarkScenario]] = None,
        ref_time: Optional[datetime] = None,
    ):
        self.session = session
        self.ref_time = ref_time or get_benchmark_reference_time()
        self.scenarios = scenarios or build_benchmark_scenarios()
        self.scenarios_by_id = {s.scenario_id: s for s in self.scenarios}

    # =========================================================================
    # PHASE 2: Investigation Relevance & Scoping Evaluation
    # =========================================================================
    def evaluate_investigation_scoping(self, target_investigation_id: int = 3) -> Dict[str, Any]:
        """
        Evaluate document scoping for the target investigation.

        Two ground truths are reported separately:
        - provenance: the investigation_id the fixture itself writes into appearance metadata.
          This is CIRCULAR (the lookup is asked to return what the loader wrote) and is kept
          only as a plumbing check of metadata parsing and synthetic filtering.
        - relevance (headline): scenario.expected_relevance. DIRECTLY/TANGENTIALLY relevant,
          non-synthetic documents of the target investigation should be in scope; IRRELEVANT
          keyword collisions (SCN-07) and EXCLUDED scenarios should not.
        """
        # 1. Retrieve scoped documents for target investigation
        scoped_doc_ids = get_investigation_document_ids(self.session, target_investigation_id)
        operational_scoped_docs = get_investigation_documents(
            self.session, target_investigation_id, include_synthetic=False
        )
        operational_scoped_ids = {d.id for d in operational_scoped_docs}

        all_benchmark_doc_ids: Set[int] = set()
        provenance_included: Set[int] = set()
        relevant_included: Set[int] = set()
        doc_scenario: Dict[int, str] = {}

        for scenario in self.scenarios:
            for doc_spec in scenario.documents:
                canonical_d_id = doc_spec.canonical_id or doc_spec.doc_id
                all_benchmark_doc_ids.add(canonical_d_id)
                doc_scenario.setdefault(canonical_d_id, scenario.scenario_id)
                in_target = (
                    scenario.target_investigation_id == target_investigation_id
                    and not doc_spec.is_synthetic
                    and doc_spec.investigation_id == target_investigation_id
                )
                if in_target and scenario.expected_investigation_scope_included:
                    provenance_included.add(canonical_d_id)
                if in_target and scenario.expected_relevance in ("DIRECTLY_RELEVANT", "TANGENTIALLY_RELEVANT"):
                    relevant_included.add(canonical_d_id)

        def confusion(expected: Set[int]) -> Dict[str, Any]:
            tp_ids = all_benchmark_doc_ids & operational_scoped_ids & expected
            fp_ids = (all_benchmark_doc_ids & operational_scoped_ids) - expected
            fn_ids = (all_benchmark_doc_ids & expected) - operational_scoped_ids
            tn_ids = all_benchmark_doc_ids - operational_scoped_ids - expected
            tp_, fp_, fn_, tn_ = len(tp_ids), len(fp_ids), len(fn_ids), len(tn_ids)
            tot = tp_ + fp_ + fn_ + tn_
            return {
                "true_positives": tp_, "false_positives": fp_, "true_negatives": tn_, "false_negatives": fn_,
                "precision": round(tp_ / (tp_ + fp_), 4) if (tp_ + fp_) > 0 else 0.0,
                "recall": round(tp_ / (tp_ + fn_), 4) if (tp_ + fn_) > 0 else 0.0,
                "accuracy": round((tp_ + tn_) / tot, 4) if tot > 0 else 0.0,
                "expected_included_count": len(expected & all_benchmark_doc_ids),
                "false_positive_examples": sorted(
                    ({"doc_id": d, "scenario": doc_scenario.get(d)} for d in fp_ids), key=lambda x: x["doc_id"]
                ),
                "false_negative_examples": sorted(
                    ({"doc_id": d, "scenario": doc_scenario.get(d)} for d in fn_ids), key=lambda x: x["doc_id"]
                ),
            }

        provenance = confusion(provenance_included)
        provenance["note"] = (
            "Circular plumbing check: ground truth is the investigation_id written by the fixture loader."
        )
        relevance = confusion(relevant_included)
        relevance["note"] = (
            "Ground truth is scenario.expected_relevance. Scoping is provenance-based and has no relevance "
            "filter, so keyword-collision documents collected under the investigation are false positives."
        )
        tp = relevance["true_positives"]
        fp = relevance["false_positives"]
        tn = relevance["true_negatives"]
        fn = relevance["false_negatives"]
        total = tp + fp + tn + fn
        precision = relevance["precision"]
        recall = relevance["recall"]
        accuracy = relevance["accuracy"]
        expected_included_ids = relevant_included & all_benchmark_doc_ids
        expected_excluded_ids = all_benchmark_doc_ids - expected_included_ids

        # Cross-investigation isolation check: Scenario 13 (Baltic docs, inv 2)
        s13 = self.scenarios_by_id.get("SCN-13")
        s13_doc_ids = {d.doc_id for d in s13.documents} if s13 else set()
        s13_leaked_ids = s13_doc_ids.intersection(scoped_doc_ids)
        cross_investigation_isolated = len(s13_leaked_ids) == 0

        # Synthetic isolation check: Scenario 14 (synth docs)
        s14 = self.scenarios_by_id.get("SCN-14")
        s14_doc_ids = {d.doc_id for d in s14.documents} if s14 else set()
        s14_leaked_ids = s14_doc_ids.intersection(operational_scoped_ids)
        synthetic_isolated = len(s14_leaked_ids) == 0

        # Empty investigation check
        empty_doc_ids = get_investigation_document_ids(self.session, 99999)
        empty_docs = get_investigation_documents(self.session, 99999)
        empty_safe = (len(empty_doc_ids) == 0) and (len(empty_docs) == 0)

        return {
            "phase": "Phase 2: Investigation Relevance & Scoping",
            "target_investigation_id": target_investigation_id,
            "total_benchmark_documents": total,
            "expected_included_count": len(expected_included_ids),
            "expected_excluded_count": len(expected_excluded_ids),
            "actual_scoped_count": len(operational_scoped_ids),
            "true_positives": tp,
            "false_positives": fp,
            "true_negatives": tn,
            "false_negatives": fn,
            "precision": precision,
            "recall": recall,
            "accuracy": accuracy,
            "cross_investigation_isolated": cross_investigation_isolated,
            "cross_investigation_leaked_count": len(s13_leaked_ids),
            "synthetic_fixtures_isolated": synthetic_isolated,
            "synthetic_fixtures_leaked_count": len(s14_leaked_ids),
            "empty_investigation_handled_safely": empty_safe,
            "headline_ground_truth": "relevance (scenario.expected_relevance)",
            "relevance": relevance,
            "provenance": provenance,
            "status": "PASS" if (cross_investigation_isolated and synthetic_isolated and fn == 0 and fp == 0) else "FAIL",
        }

    # =========================================================================
    # PHASE 3: Temporal Metrics Validation
    # =========================================================================
    def evaluate_temporal_metrics(self) -> Dict[str, Any]:
        """
        Evaluate velocity, acceleration, volume delta, and emerging score across scenarios.
        """
        results: Dict[str, Any] = {}
        tests_passed = 0
        tests_total = 0

        # Helper to convert scenario docs to detect_emerging_themes input format
        def to_theme_docs(docs: List[BenchmarkDocSpec]) -> List[Dict[str, Any]]:
            theme_docs = []
            for d in docs:
                pub_time = self.ref_time - timedelta(hours=d.published_offset_hours) if not d.malformed_timestamp else "invalid-timestamp"
                col_time = self.ref_time - timedelta(hours=d.collected_offset_hours)
                theme_docs.append({
                    "id": d.doc_id,
                    "text": d.text,
                    "platform": d.platform,
                    "author": d.publisher,
                    "published_at": pub_time,
                    "collected_at": col_time,
                    "content_hash": d.content_hash or _make_hash(d.text),
                })
            return theme_docs

        # Test 1: SCN-01 (Sustained narrative - equal volume across windows)
        tests_total += 1
        s1 = self.scenarios_by_id["SCN-01"]
        s1_themes = detect_emerging_themes(to_theme_docs(s1.documents), n_themes=1, time_window_hours=72, reference_time=self.ref_time)
        s1_pass = False
        if s1_themes:
            th = s1_themes[0]
            # Velocity should be flat ~0.0x, acceleration ~0.0, volume delta == 0
            s1_pass = (
                th["velocity_status"] == "measured"
                and abs(th["velocity"] or 0.0) <= 0.1
                and th["volume_delta"] == 0
                and th["acceleration_status"] == "measured"
                and abs(th["acceleration"] or 0.0) <= 0.1
            )
        if s1_pass:
            tests_passed += 1
        results["SCN-01_sustained"] = {
            "passed": s1_pass,
            "details": s1_themes[0] if s1_themes else None,
            "expectation": "velocity ~0.0x, volume_delta=0, acceleration=0",
        }

        # Test 2: SCN-02 (Emerging narrative - accelerating volume)
        tests_total += 1
        s2 = self.scenarios_by_id["SCN-02"]
        s2_themes = detect_emerging_themes(to_theme_docs(s2.documents), n_themes=1, time_window_hours=72, reference_time=self.ref_time)
        s2_pass = False
        if s2_themes:
            th = s2_themes[0]
            # Prior=3, Recent=10: Velocity = +2.33x, Acceleration = +5.0
            s2_pass = (
                th["velocity_status"] == "measured"
                and (th["velocity"] or 0) >= 2.0
                and th["acceleration_status"] == "measured"
                and (th["acceleration"] or 0) > 0
                and th["novelty_ratio"] > 0.6
            )
        if s2_pass:
            tests_passed += 1
        results["SCN-02_emerging"] = {
            "passed": s2_pass,
            "details": s2_themes[0] if s2_themes else None,
            "expectation": "velocity >= 2.0x, acceleration > 0, novelty > 0.6",
        }

        # Test 3: SCN-03 (High-volume stable narrative)
        tests_total += 1
        s3 = self.scenarios_by_id["SCN-03"]
        s3_themes = detect_emerging_themes(to_theme_docs(s3.documents), n_themes=1, time_window_hours=72, reference_time=self.ref_time)
        s3_pass = False
        if s3_themes:
            th = s3_themes[0]
            s3_pass = (
                th["total_volume"] == 30
                and th["velocity_status"] == "measured"
                and abs(th["velocity"] or 0.0) <= 0.1
                and th["volume_delta"] == 0
                and abs(th["acceleration"] or 0.0) <= 0.1
            )
        if s3_pass:
            tests_passed += 1
        results["SCN-03_high_volume_stable"] = {
            "passed": s3_pass,
            "details": s3_themes[0] if s3_themes else None,
            "expectation": "total_volume=30, velocity ~0.0x, acceleration=0",
        }

        # Test 4: SCN-04 (Collection coverage shift vs publication burst)
        tests_total += 1
        s4 = self.scenarios_by_id["SCN-04"]
        s4_themes = detect_emerging_themes(to_theme_docs(s4.documents), n_themes=1, time_window_hours=72, reference_time=self.ref_time)
        s4_pass = False
        if s4_themes:
            th = s4_themes[0]
            # When driven by publication timestamps, recent volume is 0!
            s4_pass = (
                th["recent_volume"] == 0
                and th["velocity_status"] == "inactive"
                and th["novelty_ratio"] == 0.0
            )
        if s4_pass:
            tests_passed += 1
        results["SCN-04_collection_burst"] = {
            "passed": s4_pass,
            "details": s4_themes[0] if s4_themes else None,
            "expectation": "recent_volume=0, velocity_status='inactive', novelty=0.0",
        }

        # Test 5: SCN-05 (Backfilled historical articles)
        tests_total += 1
        s5 = self.scenarios_by_id["SCN-05"]
        s5_themes = detect_emerging_themes(to_theme_docs(s5.documents), n_themes=1, time_window_hours=72, reference_time=self.ref_time)
        s5_pass = False
        if s5_themes:
            th = s5_themes[0]
            s5_pass = (
                th["recent_volume"] == 0
                and th["prior_volume"] == 0
                and th["velocity_status"] == "inactive"
                and th["novelty_ratio"] == 0.0
            )
        if s5_pass:
            tests_passed += 1
        results["SCN-05_backfilled_historical"] = {
            "passed": s5_pass,
            "details": s5_themes[0] if s5_themes else None,
            "expectation": "recent=0, prior=0, velocity='inactive', novelty=0.0",
        }

        # Test 6: SCN-06 (Syndicated duplicates)
        tests_total += 1
        s6 = self.scenarios_by_id["SCN-06"]
        s6_themes = detect_emerging_themes(to_theme_docs(s6.documents), n_themes=1, time_window_hours=72, reference_time=self.ref_time)
        s6_pass = False
        if s6_themes:
            th = s6_themes[0]
            s6_pass = (
                th["total_volume"] == 8
                and th.get("unique_stories") == 1
                and th.get("syndication_ratio") == 8.0
            )
        if s6_pass:
            tests_passed += 1
        results["SCN-06_syndication_tracking"] = {
            "passed": s6_pass,
            "details": s6_themes[0] if s6_themes else None,
            "expectation": "total_volume=8, unique_stories=1, syndication_ratio=8.0",
        }

        # Test 7: SCN-10 (Sparse cluster - sample penalty)
        tests_total += 1
        s10 = self.scenarios_by_id["SCN-10"]
        s10_themes = detect_emerging_themes(to_theme_docs(s10.documents), n_themes=1, time_window_hours=72, reference_time=self.ref_time)
        s10_pass = False
        if s10_themes:
            th = s10_themes[0]
            s10_pass = (
                th["total_volume"] == 2
                and th.get("sample_size_status") == "sparse"
                and th["emerging_score"] <= 0.40  # Dampened by sample penalty 2/5 = 0.4
            )
        if s10_pass:
            tests_passed += 1
        results["SCN-10_sparse_cluster"] = {
            "passed": s10_pass,
            "details": s10_themes[0] if s10_themes else None,
            "expectation": "total_volume=2, sample_size_status='sparse', emerging_score <= 0.40",
        }

        # Test 8: Insufficient baseline history (acceleration must be N/A when prior=0 and baseline=0)
        tests_total += 1
        new_topic_docs = [
            {
                "id": 8801 + i,
                "text": "Novel emerging technical specification disclosed - TechDesk",
                "platform": "Google News",
                "author": "TechDesk",
                "published_at": self.ref_time - timedelta(hours=5.0 + i),
            }
            for i in range(5)
        ]
        # Include one ancient historical doc in corpus so has_baseline_window is True for corpus,
        # but this new topic cluster has 0 prior and 0 baseline!
        corpus_with_history = new_topic_docs + [
            {
                "id": 8899,
                "text": "Old historical archive text unrelated to topic",
                "platform": "archive",
                "author": "archivist",
                "published_at": self.ref_time - timedelta(hours=300.0),
            }
        ]
        new_themes = detect_emerging_themes(corpus_with_history, n_themes=2, time_window_hours=72, reference_time=self.ref_time)
        new_topic_theme = [th for th in new_themes if th["total_volume"] >= 5]
        accel_history_pass = False
        if new_topic_theme:
            th = new_topic_theme[0]
            # Since prior_volume=0 and baseline_volume=0, acceleration must be N/A (insufficient_history)
            accel_history_pass = (
                th["prior_volume"] == 0
                and th["acceleration"] is None
                and th["acceleration_display"] == "N/A"
                and th.get("acceleration_status") == "insufficient_history"
            )
        if accel_history_pass:
            tests_passed += 1
        results["insufficient_baseline_acceleration"] = {
            "passed": accel_history_pass,
            "details": new_topic_theme[0] if new_topic_theme else None,
            "expectation": "acceleration=None, acceleration_display='N/A', status='insufficient_history'",
        }

        # Test 9: Missing and malformed timestamps (must handle gracefully without crashing)
        tests_total += 1
        malformed_docs = [
            {
                "id": 9901,
                "text": "Document with completely malformed timestamp string - SourceA",
                "platform": "news",
                "author": "SourceA",
                "published_at": "not-a-valid-date-string",
            },
            {
                "id": 9902,
                "text": "Document with null publication timestamp - SourceB",
                "platform": "news",
                "author": "SourceB",
                "published_at": None,
            },
        ]
        malformed_themes = detect_emerging_themes(malformed_docs, n_themes=1, time_window_hours=72)
        malformed_pass = False
        if malformed_themes:
            th = malformed_themes[0]
            malformed_pass = (
                th["velocity"] is None
                and th["velocity_display"] == "N/A"
                and th["velocity_status"] == "missing_timestamps"
                and th["acceleration"] is None
                and th["acceleration_display"] == "N/A"
            )
        if malformed_pass:
            tests_passed += 1
        results["malformed_timestamps_graceful_handling"] = {
            "passed": malformed_pass,
            "details": malformed_themes[0] if malformed_themes else None,
            "expectation": "graceful handling without exception, velocity='N/A', acceleration='N/A'",
        }

        return {
            "phase": "Phase 3: Temporal Metrics Validation",
            "tests_total": tests_total,
            "tests_passed": tests_passed,
            "pass_rate": round(tests_passed / tests_total, 4) if tests_total > 0 else 0.0,
            "status": "PASS" if tests_passed == tests_total else "FAIL",
            "details": results,
        }

    # =========================================================================
    # PHASE 4: Evidence Traceability & Citation Integrity
    # =========================================================================
    def evaluate_evidence_traceability(self) -> Dict[str, Any]:
        """
        Evaluate citation validation, foreign-investigation leakage, and contradictory evidence.
        """
        results: Dict[str, Any] = {}
        tests_passed = 0
        tests_total = 0

        # Query valid evidence tokens attached to Investigation #3
        ev_target = (
            self.session.query(Evidence)
            .filter_by(investigation_id=3)
            .all()
        )
        auth_tokens_3 = [e.evidence_id for e in ev_target]

        # Query evidence tokens attached to Investigation #2 (Baltic)
        ev_foreign = (
            self.session.query(Evidence)
            .filter_by(investigation_id=2)
            .all()
        )
        foreign_tokens_2 = [e.evidence_id for e in ev_foreign]

        # Test 1: Valid citation in authorized context passes
        tests_total += 1
        if auth_tokens_3:
            sample_token = auth_tokens_3[0]
            synthesis = f"OBSERVED: Export licensing reviews remain on schedule according to [{sample_token}]."
            val = validate_citations(self.session, synthesis, authorized_tokens=auth_tokens_3)
            t1_pass = (
                val["has_citations"] is True
                and val["is_fully_sourced"] is True
                and val["valid_citations"] == [sample_token]
                and len(val["invalid_citations"]) == 0
            )
        else:
            t1_pass = False
        if t1_pass:
            tests_passed += 1
        results["authorized_citation_acceptance"] = {"passed": t1_pass}

        # Test 2: Fabricated / invented citation rejected
        tests_total += 1
        invented_token = "EVID-999999"
        synthesis_fake = f"OBSERVED: Fictitious statement cited as [{invented_token}]."
        val_fake = validate_citations(self.session, synthesis_fake, authorized_tokens=auth_tokens_3)
        t2_pass = (
            val_fake["is_fully_sourced"] is False
            and invented_token in val_fake["invalid_citations"]
            and invented_token in val_fake["invented_citations"]
        )
        sanitized, was_sanitized = sanitize_citations(synthesis_fake, val_fake["invalid_citations"])
        t2_pass = t2_pass and was_sanitized and ("[UNSUPPORTED REFERENCE EXCLUDED]" in sanitized)
        if t2_pass:
            tests_passed += 1
        results["invented_citation_rejection_and_sanitization"] = {"passed": t2_pass}

        # Test 3: Foreign investigation citation rejected as unauthorized
        tests_total += 1
        # Create a mock foreign evidence in DB if none exists
        if not foreign_tokens_2:
            foreign_ev = Evidence(
                evidence_id="EVID-000299",
                investigation_id=2,
                excerpt="Baltic sea pipeline telemetry.",
                evidence_type="text_excerpt",
            )
            self.session.add(foreign_ev)
            self.session.commit()
            foreign_token = "EVID-000299"
        else:
            foreign_token = foreign_tokens_2[0]

        synthesis_cross = f"OBSERVED: Statement attempting to cite foreign case token [{foreign_token}]."
        val_cross = validate_citations(self.session, synthesis_cross, authorized_tokens=auth_tokens_3)
        t3_pass = (
            val_cross["is_fully_sourced"] is False
            and foreign_token in val_cross["invalid_citations"]
            and foreign_token in val_cross["unauthorized_citations"]
        )
        if t3_pass:
            tests_passed += 1
        results["foreign_investigation_evidence_rejected"] = {"passed": t3_pass}

        # Test 4: Contradictory evidence preservation (Scenario 8), measured on platform output.
        # Fixture stance labels are used ONLY as ground truth; the observed side comes from
        # (a) the investigation's operational scope, (b) the citation firewall and
        # (c) the platform stance classifier (app.nlp.claims).
        from app.nlp.claims import classify_document_stance

        tests_total += 1
        s8 = self.scenarios_by_id["SCN-08"]
        scoped_ids = {d.id for d in get_investigation_documents(self.session, 3)}
        stance_rows = []
        for spec in s8.documents:
            doc = self.session.query(Document).filter_by(id=spec.doc_id).first()
            observed = classify_document_stance(doc.text if doc else "", []) if doc else None
            stance_rows.append({
                "doc_id": spec.doc_id,
                "ground_truth_stance": spec.contradiction_stance,
                "in_operational_scope": spec.doc_id in scoped_ids,
                "classifier_stance": observed,
            })
        s8_tokens = [d.evidence_id for d in s8.documents if d.evidence_id]
        s8_val = validate_citations(
            self.session, " ".join(f"[{t}]" for t in s8_tokens), authorized_tokens=auth_tokens_3, investigation_id=3
        )
        denials = [r for r in stance_rows if r["ground_truth_stance"] == "denial"]
        allegations = [r for r in stance_rows if r["ground_truth_stance"] == "allegation"]
        denial_recall = sum(r["classifier_stance"] == "opposing" for r in denials) / len(denials) if denials else 0.0
        allegation_false_opposing = sum(r["classifier_stance"] == "opposing" for r in allegations)
        t4_pass = (
            all(r["in_operational_scope"] for r in stance_rows)
            and sorted(s8_val["valid_citations"]) == sorted(s8_tokens)
            and len(s8_tokens) >= 2
            and denial_recall == 1.0
            and allegation_false_opposing == 0
        )
        if t4_pass:
            tests_passed += 1
        results["contradictory_evidence_preservation"] = {
            "passed": t4_pass,
            "stance_rows": stance_rows,
            "both_evidence_tokens_validate": sorted(s8_val["valid_citations"]) == sorted(s8_tokens),
            "denial_detection_recall": round(denial_recall, 4),
            "denial_denominator": len(denials),
            "allegations_mislabelled_as_opposing": allegation_false_opposing,
        }

        # Test 5: Human-validation boundary, exercised through the production service
        # app.investigations.workflow.save_synthesis_as_finding with a synthesis that claims
        # validation and cites a valid, a cross-case and a fabricated token.
        from app.investigations.workflow import save_synthesis_as_finding

        tests_total += 1
        valid_tok = auth_tokens_3[0] if auth_tokens_3 else None
        synthesis = (
            "ANALYST VALIDATED: export-review backlog confirmed "
            + (f"[{valid_tok}] " if valid_tok else "")
            + f"[{foreign_token}] [EVID-999998]."
        )
        finding, created, _msg = save_synthesis_as_finding(self.session, 3, synthesis, system_context=True)
        stored_ids = finding.get_evidence_ids() if (finding is not None and hasattr(finding, "get_evidence_ids")) else None
        t5_pass = bool(
            created
            and finding is not None
            and finding.analyst_validated is False
            and stored_ids == ([valid_tok] if valid_tok else [])
            and foreign_token not in (finding.finding or "")
            and "EVID-999998" not in (finding.finding or "")
        )
        if finding is not None and created:
            self.session.delete(finding)
            self.session.commit()
        if t5_pass:
            tests_passed += 1
        results["human_validation_boundary_preserved"] = {
            "passed": t5_pass,
            "service": "app.investigations.workflow.save_synthesis_as_finding",
            "stored_evidence_ids": stored_ids,
        }

        return {
            "phase": "Phase 4: Evidence Traceability & Citation Integrity",
            "tests_total": tests_total,
            "tests_passed": tests_passed,
            "pass_rate": round(tests_passed / tests_total, 4) if tests_total > 0 else 0.0,
            "status": "PASS" if tests_passed == tests_total else "FAIL",
            "details": results,
        }

    # =========================================================================
    # PHASE 5: Thematic Quality Evaluation
    # =========================================================================
    def evaluate_thematic_quality(self) -> Dict[str, Any]:
        """
        Evaluate clustering accuracy, keyword extraction, and publisher name filtering.
        """
        results: Dict[str, Any] = {}
        tests_passed = 0
        tests_total = 0

        # Test 1: Publisher names must NOT dominate theme keywords
        tests_total += 1
        sample_headlines = [
            "Semiconductor export restrictions tightened for advanced lithography - Reuters",
            "Global chip manufacturers review equipment compliance - Bloomberg",
            "Customs enforcement identifies semiconductor transshipment conduit - SCMP",
            "International trade authorities evaluate semiconductor licensing - Nikkei",
        ]
        extracted_kw = extract_keywords_tfidf(sample_headlines, top_k=6)
        kw_terms = [k.lower() for k, _ in extracted_kw]

        prohibited_publishers = {"reuters", "bloomberg", "scmp", "nikkei", "ft", "wsj", "imd"}
        publisher_leakage = [kw for kw in kw_terms if any(p in kw for p in prohibited_publishers)]
        t1_pass = len(publisher_leakage) == 0
        if t1_pass:
            tests_passed += 1
        results["publisher_name_exclusion"] = {
            "passed": t1_pass,
            "extracted_keywords": extracted_kw,
            "publisher_leakage": publisher_leakage,
        }

        # Test 2: Platform diversity vs Publisher diversity (SCN-11 vs SCN-12)
        tests_total += 1
        s11 = self.scenarios_by_id["SCN-11"]  # 6 publishers, 1 platform
        s12 = self.scenarios_by_id["SCN-12"]  # 8 publishers, 4 platforms

        s11_theme_docs = [
            {
                "id": d.doc_id,
                "text": d.text,
                "platform": d.platform,
                "author": d.publisher,
                "published_at": self.ref_time - timedelta(hours=d.published_offset_hours),
            }
            for d in s11.documents
        ]
        s12_theme_docs = [
            {
                "id": d.doc_id,
                "text": d.text,
                "platform": d.platform,
                "author": d.publisher,
                "published_at": self.ref_time - timedelta(hours=d.published_offset_hours),
            }
            for d in s12.documents
        ]

        th11 = detect_emerging_themes(s11_theme_docs, n_themes=1, time_window_hours=72)[0]
        th12 = detect_emerging_themes(s12_theme_docs, n_themes=1, time_window_hours=72)[0]

        # Ground truth comes from the scenario specification (expected_platform_count); the
        # observed values come from the detector output. Publisher multiplicity must not be
        # reported as platform spread, and every scenario document must be counted.
        t2_pass = (
            th11["cross_platform_count"] == s11.expected_platform_count
            and th11["total_volume"] == len(s11_theme_docs)
            and th12["cross_platform_count"] == s12.expected_platform_count
            and th12["total_volume"] == len(s12_theme_docs)
        )
        if t2_pass:
            tests_passed += 1
        results["platform_vs_publisher_diversity"] = {
            "passed": t2_pass,
            "scn11_platform_count": th11["cross_platform_count"],
            "scn11_expected_platform_count": s11.expected_platform_count,
            "scn11_expected_publisher_count": s11.expected_publisher_count,
            "scn12_platform_count": th12["cross_platform_count"],
            "scn12_expected_platform_count": s12.expected_platform_count,
        }

        # Test 3: Irrelevant keyword collision semantic separation (SCN-07)
        tests_total += 1
        s7 = self.scenarios_by_id["SCN-07"]  # Potato chips and poker chips
        s7_texts = [d.text for d in s7.documents]
        s7_keywords = [k.lower() for k, _ in extract_keywords_tfidf(s7_texts, top_k=5)]
        # Potato chips and poker chip keywords must reflect agriculture/casino, not lithography/semiconductor
        semiconductor_terms = {"semiconductor", "lithography", "wafer", "microchip", "transistor", "nanometer"}
        false_semicon_terms = [k for k in s7_keywords if k in semiconductor_terms]
        t3_pass = len(false_semicon_terms) == 0
        if t3_pass:
            tests_passed += 1
        results["keyword_collision_separation"] = {
            "passed": t3_pass,
            "s7_extracted_keywords": s7_keywords,
            "false_semiconductor_matches": false_semicon_terms,
        }

        return {
            "phase": "Phase 5: Thematic Quality Evaluation",
            "tests_total": tests_total,
            "tests_passed": tests_passed,
            "pass_rate": round(tests_passed / tests_total, 4) if tests_total > 0 else 0.0,
            "status": "PASS" if tests_passed == tests_total else "FAIL",
            "details": results,
        }

    # =========================================================================
    # Scenario expectation agreement (uses every machine-checkable expected_* field)
    # =========================================================================
    def evaluate_scenario_expectations(self) -> Dict[str, Any]:
        """
        Compare each scenario's declared expected_* fields against platform outputs.
        Every comparison is ground truth (fixture spec) vs observed (detector / DB query).
        """
        from app.nlp.claims import classify_document_stance

        ev_inv3 = [e.evidence_id for e in self.session.query(Evidence).filter_by(investigation_id=3).all()]
        operational_scope = {d.id for d in get_investigation_documents(self.session, 3)}
        fields: Dict[str, Dict[str, Any]] = {}

        def record(field: str, scenario_id: str, expected: Any, observed: Any, agree: bool) -> None:
            f = fields.setdefault(field, {"agree": 0, "total": 0, "disagreements": []})
            f["total"] += 1
            f["agree"] += int(agree)
            if not agree:
                f["disagreements"].append({"scenario": scenario_id, "expected": expected, "observed": observed})

        for s in self.scenarios:
            docs = []
            for d in s.documents:
                docs.append({
                    "id": d.doc_id, "text": d.text, "platform": d.platform, "author": d.publisher,
                    "published_at": (self.ref_time - timedelta(hours=d.published_offset_hours)) if not d.malformed_timestamp else None,
                    "content_hash": d.content_hash or _make_hash(d.text),
                })
            th = detect_emerging_themes(docs, n_themes=1, time_window_hours=72, reference_time=self.ref_time)[0]
            record("expected_platform_count", s.scenario_id, s.expected_platform_count, th["cross_platform_count"],
                   th["cross_platform_count"] == s.expected_platform_count)
            record("expected_unique_story_count", s.scenario_id, s.expected_unique_story_count, th["unique_stories"],
                   th["unique_stories"] == s.expected_unique_story_count)
            record("expected_acceleration_status", s.scenario_id, s.expected_acceleration_status, th["acceleration_status"],
                   th["acceleration_status"] == s.expected_acceleration_status)
            v, vs = th["velocity"], th["velocity_status"]
            observed_dir = ("positive" if (v is not None and v > 0.1) or vs == "newly_observed"
                            else "negative" if (v is not None and v < -0.1)
                            else "flat" if v is not None else None)
            record("expected_velocity_direction", s.scenario_id, s.expected_velocity_direction, observed_dir,
                   observed_dir == s.expected_velocity_direction)
            ts = s.expected_temporal_status
            if ts in ("sustained", "stable"):
                agree_ts = vs == "measured" and abs(v or 0.0) <= 0.1
            elif ts == "emerging":
                agree_ts = observed_dir == "positive"
            elif ts in ("coverage_shift", "backfilled", "inactive"):
                agree_ts = th["recent_volume"] == 0
            elif ts == "sparse":
                agree_ts = th["sample_size_status"] == "sparse"
            else:
                agree_ts = vs == "missing_timestamps"
            record("expected_temporal_status", s.scenario_id, ts,
                   {"velocity_status": vs, "velocity": v, "recent_volume": th["recent_volume"], "sample": th["sample_size_status"]}, agree_ts)
            # Publisher multiplicity preserved through DocumentAppearance provenance
            pubs = {
                (a.source.name if a.source else None)
                for a in self.session.query(DocumentAppearance).filter(
                    DocumentAppearance.raw_metadata.like(f'%"scenario_id": "{s.scenario_id}"%')
                ).all()
            }
            record("expected_publisher_count", s.scenario_id, s.expected_publisher_count, len(pubs), len(pubs) == s.expected_publisher_count)
            # Evidence grounding through the citation firewall
            toks = [d.evidence_id for d in s.documents if d.evidence_id]
            if toks:
                val = validate_citations(self.session, " ".join(f"[{t}]" for t in toks), authorized_tokens=ev_inv3, investigation_id=3)
                grounded = val["is_fully_sourced"]
            else:
                grounded = False
            record("expected_evidence_grounded", s.scenario_id, s.expected_evidence_grounded, grounded, grounded == s.expected_evidence_grounded)
            # Contradiction: stance classifier finds both opposing and non-opposing documents
            stances = [classify_document_stance(d.text, []) for d in s.documents]
            contra = ("opposing" in stances) and any(x != "opposing" for x in stances)
            record("expected_contradiction_present", s.scenario_id, s.expected_contradiction_present, contra, contra == s.expected_contradiction_present)
            # Synthetic isolation: all docs labelled synthetic AND absent from operational scope
            db_docs = [self.session.query(Document).filter_by(id=d.canonical_id or d.doc_id).first() for d in s.documents]
            isolated = all(dd is not None and is_synthetic_document(dd) and dd.id not in operational_scope for dd in db_docs)
            record("expected_synthetic_isolated", s.scenario_id, s.expected_synthetic_isolated, isolated, isolated == s.expected_synthetic_isolated)

        total = sum(f["total"] for f in fields.values())
        agree = sum(f["agree"] for f in fields.values())
        for f in fields.values():
            f["agreement_rate"] = round(f["agree"] / f["total"], 4) if f["total"] else None
        return {
            "phase": "Scenario expectation agreement (expected_* fields vs platform output)",
            "fields": fields,
            "agreements": agree,
            "comparisons": total,
            "agreement_rate": round(agree / total, 4) if total else 0.0,
            "not_machine_checked": ["expected_relevance (used by scoping phase)", "expected_investigation_scope_included (provenance, circular)", "sample_size_category"],
            "status": "PASS" if agree == total else "FAIL",
        }

    # =========================================================================
    # Full Evaluation Suite Execution
    # =========================================================================
    def run_full_evaluation(self) -> Dict[str, Any]:
        """Execute all validation phases and compile complete analytical score report."""
        scoping = self.evaluate_investigation_scoping(target_investigation_id=3)
        temporal = self.evaluate_temporal_metrics()
        traceability = self.evaluate_evidence_traceability()
        thematic = self.evaluate_thematic_quality()
        expectations = self.evaluate_scenario_expectations()

        all_phases = [scoping, temporal, traceability, thematic, expectations]
        overall_status = "PASS" if all(p.get("status") == "PASS" for p in all_phases) else "FAIL"

        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "overall_status": overall_status,
            "benchmark_scenario_count": len(self.scenarios),
            "phases": {
                "scoping": scoping,
                "temporal": temporal,
                "traceability": traceability,
                "thematic": thematic,
                "scenario_expectations": expectations,
            },
        }
