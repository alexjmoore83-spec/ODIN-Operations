"""
Service layer for evidence-linked information-integrity analysis.

Everything here is **derived** analysis stored in its own tables (``claims``, ``frame_observations``,
``claim_clusters``, ``provenance_links``, ``origin_assessments``, ``attribution_hypotheses``,
``audience_assessments``, ``language_annotations``, ``analysis_revisions``). Original documents,
evidence excerpts and translations are never rewritten.

Security and analytical rules enforced here (not in the UI):

* every function that reads or writes case data calls ``app.investigations.access`` first; an
  authorization refusal is indistinguishable from "not found" at the API boundary;
* every document used for analysis must belong to the investigation's authoritative scope
  (``app.investigations.scoping``);
* material changes append an ``analysis_revisions`` row and a tamper-evident audit event;
* automated suggestions are stored with ``origin='automated'`` / ``review_status='unreviewed'`` and are
  never described as analyst-verified;
* a claim with no linked evidence is ``unverified``/``requires_review`` -- never ``contradicted``;
* attribution confidence is capped by ``app.integrity.attribution`` rules; the analyst can accept,
  modify, dispute or reject a hypothesis, with the reasoning preserved;
* audience analysis is aggregate only and keeps intended audience, observed distribution, measured
  exposure and demonstrated effect strictly separate.

This module intentionally uses deterministic methods (lexicons, offsets, weighted similarity) and does
not call an external model. Model-assisted suggestions may be added later through the same interface,
but they must carry provider/model metadata and cite stored evidence like everything else.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.core import audit
from app.database.models import (
    AnalysisRevision,
    AttributionEvidence,
    AttributionHypothesis,
    AudienceAssessment,
    Claim,
    ClaimCluster,
    ClaimClusterMember,
    ClaimEvidenceLink,
    Document,
    DocumentTranslation,
    Evidence,
    FrameObservation,
    LanguageAnnotation,
    Narrative,
    NarrativeDocument,
    OriginAssessment,
    ProvenanceLink,
    Source,
    utcnow,
)
from app.integrity import attribution as attribution_rules
from app.integrity import audience as audience_rules
from app.integrity import crosslingual
from app.integrity import frames as framing
from app.integrity import verification
from app.integrity.extraction import (
    DEFAULT_CHECKWORTHINESS,
    METHOD as EXTRACT_METHOD,
    METHOD_VERSION as EXTRACT_VERSION,
    extract_document,
    sha256_text,
)
from app.integrity.language import identify
from app.integrity.language import METHOD_VERSION as LANGUAGE_VERSION
from app.integrity.normalize import normalize_for_matching
from app.investigations.access import (
    InvestigationAccessDenied,
    require_case_action,
    require_investigation_access,
)
from app.investigations.scoping import (
    document_visibility,
    get_investigation_document_ids,
)

DEFAULT_DOC_LIMIT = 200
MAX_CLUSTER_CLAIMS = 400
MAX_PROVENANCE_DOCS = 300
MAX_PAIRWISE_PER_GROUP = 60
CLAIM_CLUSTER_THRESHOLD = 0.55
CLUSTER_METHOD = "crosslingual_claim_clustering"
PROVENANCE_METHOD = "deterministic_provenance"

ORIGIN_STATUSES = ("unresolved", "earliest_observed_only", "established", "contradictory")
FRAME_REVIEW_STATUSES = ("unreviewed", "accepted", "disputed", "rejected")
CLUSTER_REVIEW_STATUSES = ("unreviewed", "accepted", "rejected")
ATTRIBUTION_STATUSES = ("proposed", "accepted", "modified", "disputed", "rejected")

_URL_RE = re.compile(r"https?://[^\s<>\"')\]}]+", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return value.isoformat()
    except Exception:
        return str(value)


def _json(raw: Any, default: Any):
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _actor(user: Any, system_context: bool = False) -> str:
    return audit.actor_of(user, system_context, "integrity")


def _require_read(user: Any, investigation_id: Optional[int], system_context: bool = False) -> None:
    if system_context:
        return
    require_investigation_access(user, investigation_id)


def _require_write(session: Session, user: Any, investigation_id: int, action: str,
                   system_context: bool = False) -> None:
    if system_context:
        return
    require_case_action(user, investigation_id, action)


def _scope_doc_ids(session: Session, investigation_id: int) -> set[int]:
    return get_investigation_document_ids(session, investigation_id)


def _visible_scope_docs(
    session: Session,
    investigation_id: int,
    user: Any,
    *,
    limit: Optional[int] = None,
    system_context: bool = False,
) -> List[Document]:
    ids = _scope_doc_ids(session, investigation_id)
    if not ids:
        return []
    if system_context:
        visible = set(ids)
    else:
        vis = document_visibility(session, user)
        visible = {i for i in ids if vis.allows(i)}
    if not visible:
        return []
    q = (
        session.query(Document)
        .filter(Document.id.in_(sorted(visible)))
        .order_by(Document.publication_timestamp.asc(), Document.id.asc())
    )
    if limit is not None and limit > 0:
        q = q.limit(int(limit))
    return q.all()


def _scoped_document(session: Session, investigation_id: int, document_id: int) -> Document:
    if document_id not in _scope_doc_ids(session, investigation_id):
        raise ValueError("Document is not part of this investigation's authoritative scope.")
    doc = session.query(Document).filter_by(id=document_id).first()
    if doc is None:
        raise ValueError("Document not found.")
    return doc


def _revision(
    session: Session,
    investigation_id: Optional[int],
    object_type: str,
    object_id: int,
    version: int,
    changes: Dict[str, Any],
    reason: Optional[str],
    actor: str,
) -> None:
    session.add(
        AnalysisRevision(
            investigation_id=investigation_id,
            object_type=object_type,
            object_id=int(object_id),
            version=int(version),
            changes_json=_json_dump(changes),
            reason=reason,
            actor=actor,
        )
    )


def _claim_row(claim: Claim) -> Dict[str, Any]:
    return {
        "id": claim.id,
        "investigation_id": claim.investigation_id,
        "document_id": claim.document_id,
        "passage_start": claim.passage_start,
        "passage_end": claim.passage_end,
        "text": claim.original_text,
        "language": claim.language,
        "language_confidence": claim.language_confidence,
        "statement_type": claim.statement_type,
        "checkworthiness": claim.checkworthiness,
        "verification_status": claim.verification_status,
        "verification_rationale": claim.verification_rationale,
        "confidence": claim.confidence,
        "origin": claim.origin,
        "method": claim.method,
        "method_version": claim.method_version,
        "review_status": claim.review_status,
        "reviewed_by": claim.reviewed_by,
        "reviewed_at": _iso(claim.reviewed_at),
        "created_at": _iso(claim.created_at),
        "version": claim.version,
        "verifiable": claim.statement_type not in verification.NON_FACTUAL_TYPES,
    }


def _frame_row(frame: FrameObservation) -> Dict[str, Any]:
    return {
        "id": frame.id,
        "investigation_id": frame.investigation_id,
        "document_id": frame.document_id,
        "category": frame.category,
        "passage_start": frame.passage_start,
        "passage_end": frame.passage_end,
        "excerpt": frame.excerpt,
        "cues": _json(frame.cues_json, []),
        "reason": frame.reason,
        "alternatives": _json(frame.alternatives_json, []),
        "requires_context": frame.requires_context,
        "language": frame.language,
        "confidence": frame.confidence,
        "method": frame.method,
        "method_version": frame.method_version,
        "review_status": frame.review_status,
        "analyst_note": frame.analyst_note,
        "reviewed_by": frame.reviewed_by,
        "created_at": _iso(frame.created_at),
    }


def _cluster_row(session: Session, cluster: ClaimCluster) -> Dict[str, Any]:
    members = []
    if cluster.members:
        claim_ids = [m.claim_id for m in cluster.members]
        claims = session.query(Claim).filter(Claim.id.in_(claim_ids)).all()
        by_id = {c.id: c for c in claims}
        for m in sorted(cluster.members, key=lambda x: x.claim_id):
            c = by_id.get(m.claim_id)
            if c is not None:
                members.append(_claim_row(c))
    return {
        "id": cluster.id,
        "investigation_id": cluster.investigation_id,
        "title": cluster.title,
        "description": cluster.description,
        "languages": _json(cluster.languages_json, []),
        "core_concepts": _json(cluster.core_concepts_json, []),
        "core_names": _json(cluster.core_names_json, []),
        "pairwise": _json(cluster.pairwise_json, []),
        "first_observed_document_id": cluster.first_observed_document_id,
        "first_observed_at": _iso(cluster.first_observed_at),
        "narrative_id": cluster.narrative_id,
        "method": cluster.method,
        "method_version": cluster.method_version,
        "review_status": cluster.review_status,
        "members": members,
    }


def _provenance_row(link: ProvenanceLink) -> Dict[str, Any]:
    return {
        "id": link.id,
        "investigation_id": link.investigation_id,
        "from_document_id": link.from_document_id,
        "to_document_id": link.to_document_id,
        "relation": link.relation,
        "basis": link.basis,
        "direction_basis": link.direction_basis,
        "score": link.score,
        "evidence": _json(link.evidence_json, {}),
        "method": link.method,
        "method_version": link.method_version,
        "review_status": link.review_status,
        "created_at": _iso(link.created_at),
    }


def _origin_row(origin: OriginAssessment) -> Dict[str, Any]:
    return {
        "id": origin.id,
        "investigation_id": origin.investigation_id,
        "subject_type": origin.subject_type,
        "subject_id": origin.subject_id,
        "earliest_observed_document_id": origin.earliest_observed_document_id,
        "earliest_observed_at": _iso(origin.earliest_observed_at),
        "earliest_known_reference": origin.earliest_known_reference,
        "earliest_known_at": _iso(origin.earliest_known_at),
        "original_publisher": origin.original_publisher,
        "status": origin.status,
        "basis": origin.basis,
        "updated_by": origin.updated_by,
        "updated_at": _iso(origin.updated_at),
        "caveat": (
            "The earliest record in this database is not the origin of a narrative. Origin remains unresolved unless "
            "independent evidence establishes an earlier publication."
            if origin.status != "established"
            else "An analyst recorded independent evidence of an earlier publication; inspect the reference."
        ),
    }


def _attribution_row(hypothesis: AttributionHypothesis) -> Dict[str, Any]:
    return {
        "id": hypothesis.id,
        "investigation_id": hypothesis.investigation_id,
        "subject": hypothesis.subject,
        "actor": hypothesis.actor,
        "relationship_type": hypothesis.relationship_type,
        "relationship_definition": attribution_rules.RELATIONSHIP_TYPES.get(hypothesis.relationship_type),
        "statement": hypothesis.statement,
        "confidence": hypothesis.confidence,
        "status": hypothesis.status,
        "methodology": hypothesis.methodology,
        "unproven_links": hypothesis.unproven_links,
        "alternative_explanations": hypothesis.alternative_explanations,
        "assessment": _json(getattr(hypothesis, "assessment_json", "{}"), {}),
        "created_by": hypothesis.created_by,
        "created_at": _iso(hypothesis.created_at),
        "updated_at": _iso(hypothesis.updated_at),
        "version": hypothesis.version,
        "evidence": [
            {
                "id": e.id,
                "category": e.category,
                "stance": e.stance,
                "evidence_token": e.evidence_token,
                "document_id": e.document_id,
                "external_reference": e.external_reference,
                "independence_key": e.independence_key,
                "description": e.description,
                "added_by": e.added_by,
                "created_at": _iso(e.created_at),
            }
            for e in sorted(hypothesis.evidence, key=lambda x: x.id or 0)
        ],
    }


def _audience_row(assessment: AudienceAssessment) -> Dict[str, Any]:
    return {
        "id": assessment.id,
        "investigation_id": assessment.investigation_id,
        "subject_type": assessment.subject_type,
        "subject_id": assessment.subject_id,
        "kind": assessment.kind,
        "statement": assessment.statement,
        "evidence": _json(assessment.evidence_json, []),
        "metric_name": assessment.metric_name,
        "metric_value": assessment.metric_value,
        "metric_definition": assessment.metric_definition,
        "metric_source": assessment.metric_source,
        "period_start": _iso(assessment.period_start),
        "period_end": _iso(assessment.period_end),
        "research_method": assessment.research_method,
        "limitations": assessment.limitations,
        "confidence": assessment.confidence,
        "origin": assessment.origin,
        "created_by": assessment.created_by,
        "created_at": _iso(assessment.created_at),
    }


def _audit(session: Session, action: str, actor: str, target: str, details: Optional[Dict[str, Any]] = None,
           outcome: str = "ok") -> None:
    audit.record(session, action, actor=actor, target=target, outcome=outcome, details=details or {})


def _document_language(session: Session, doc: Document) -> str:
    ann = session.query(LanguageAnnotation).filter_by(document_id=doc.id).first()
    if ann is not None:
        return ann.corrected_language or ann.detected_language or doc.language or "und"
    return doc.language or "und"


# ---------------------------------------------------------------------------
# Language annotations
# ---------------------------------------------------------------------------


def annotate_language(session: Session, investigation_id: int, document_id: int, user: Any = None,
                      *, system_context: bool = False) -> Dict[str, Any]:
    """Detect and store a document's language profile (idempotent). The document row is not modified."""
    _require_write(session, user, investigation_id, "annotate document language", system_context)
    doc = _scoped_document(session, investigation_id, document_id)
    existing = session.query(LanguageAnnotation).filter_by(document_id=doc.id).first()
    if existing is not None:
        return {
            "document_id": doc.id,
            "detected_language": existing.detected_language,
            "detected_confidence": existing.detected_confidence,
            "is_multilingual": existing.is_multilingual,
            "profile": _json(existing.profile_json, {}),
            "corrected_language": existing.corrected_language,
            "method_version": existing.method_version,
            "created": False,
        }
    profile = identify(doc.text or "")
    ann = LanguageAnnotation(
        document_id=doc.id,
        detected_language=profile.primary_language,
        detected_confidence=float(profile.confidence or 0.0),
        is_multilingual=bool(profile.is_multilingual),
        profile_json=_json_dump(profile.to_dict()),
        method_version=LANGUAGE_VERSION,
    )
    session.add(ann)
    session.commit()
    _audit(session, "integrity.language_annotate", _actor(user, system_context), f"document:{doc.id}",
           {"language": profile.primary_language, "confidence": profile.confidence,
            "multilingual": profile.is_multilingual})
    return {
        "document_id": doc.id,
        "detected_language": ann.detected_language,
        "detected_confidence": ann.detected_confidence,
        "is_multilingual": ann.is_multilingual,
        "profile": profile.to_dict(),
        "corrected_language": None,
        "method_version": ann.method_version,
        "created": True,
    }


def correct_language(session: Session, investigation_id: int, document_id: int, language: str,
                     user: Any = None, note: Optional[str] = None, *, system_context: bool = False) -> Dict[str, Any]:
    """Record an analyst correction to a language label; the detected value is preserved."""
    _require_write(session, user, investigation_id, "correct a language label", system_context)
    doc = _scoped_document(session, investigation_id, document_id)
    language = (language or "").strip()
    if not language or len(language) > 16:
        raise ValueError("A valid language code is required.")
    ann = session.query(LanguageAnnotation).filter_by(document_id=doc.id).first()
    if ann is None:
        profile = identify(doc.text or "")
        ann = LanguageAnnotation(
            document_id=doc.id,
            detected_language=profile.primary_language,
            detected_confidence=float(profile.confidence or 0.0),
            is_multilingual=bool(profile.is_multilingual),
            profile_json=_json_dump(profile.to_dict()),
            method_version=LANGUAGE_VERSION,
        )
        session.add(ann)
    old = ann.corrected_language
    ann.corrected_language = language
    ann.corrected_by = _actor(user, system_context)
    ann.correction_note = note
    ann.updated_at = utcnow()
    _revision(session, investigation_id, "language_annotation", ann.id or 0, 1,
              {"corrected_language": [old, language], "note": [None, note]}, note, _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.language_correct", _actor(user, system_context), f"document:{doc.id}",
           {"from": old, "to": language, "note": note})
    return {"document_id": doc.id, "detected_language": ann.detected_language,
            "corrected_language": ann.corrected_language, "is_multilingual": ann.is_multilingual}


def language_distribution(session: Session, investigation_id: int, user: Any = None,
                          *, system_context: bool = False) -> Dict[str, Any]:
    _require_read(user, investigation_id, system_context)
    docs = _visible_scope_docs(session, investigation_id, user, system_context=system_context)
    anns = {
        a.document_id: a
        for a in session.query(LanguageAnnotation).filter(
            LanguageAnnotation.document_id.in_([d.id for d in docs] or [-1])
        ).all()
    }
    counts: Counter = Counter()
    multilingual = 0
    for doc in docs:
        ann = anns.get(doc.id)
        lang = (ann.corrected_language or ann.detected_language) if ann else (doc.language or "und")
        counts[lang or "und"] += 1
        if ann and ann.is_multilingual:
            multilingual += 1
    return {
        "documents": len(docs),
        "annotated": len(anns),
        "multilingual_documents": multilingual,
        "languages": dict(counts.most_common()),
        "caveat": "Language labels are computational detections unless an analyst corrected them; confidence varies by language.",
    }


# ---------------------------------------------------------------------------
# Claim + frame extraction
# ---------------------------------------------------------------------------


def _suggest_initial_status(statement_type: str) -> Tuple[str, str, str]:
    if statement_type in verification.NON_FACTUAL_TYPES:
        return ("not_verifiable", "insufficient",
                f"Statement type '{statement_type}' is not a verifiable factual claim.")
    return ("requires_review", "insufficient",
            "Automatically extracted; no evidence has been linked or assessed by an analyst.")


def analyze_document(
    session: Session,
    investigation_id: int,
    document_id: int,
    user: Any = None,
    *,
    include_frames: bool = True,
    checkworthiness_threshold: float = DEFAULT_CHECKWORTHINESS,
    max_claims: int = 200,
    system_context: bool = False,
) -> Dict[str, Any]:
    """
    Extract claims and framing candidates for one in-scope document and persist them.

    Idempotent: existing claim rows for the same passage and existing frame observations for the same
    category/passage start are left untouched (analyst review is never overwritten).
    """
    _require_write(session, user, investigation_id, "analyze a document", system_context)
    doc = _scoped_document(session, investigation_id, document_id)
    ann = session.query(LanguageAnnotation).filter_by(document_id=doc.id).first()
    if ann is None:
        profile = identify(doc.text or "")
        ann = LanguageAnnotation(
            document_id=doc.id,
            detected_language=profile.primary_language,
            detected_confidence=float(profile.confidence or 0.0),
            is_multilingual=bool(profile.is_multilingual),
            profile_json=_json_dump(profile.to_dict()),
            method_version=LANGUAGE_VERSION,
        )
        session.add(ann)
        session.flush()
    language = ann.corrected_language or ann.detected_language or doc.language or "und"

    result = extract_document(
        doc.text or "",
        language=language,
        include_frames=include_frames,
        checkworthiness_threshold=checkworthiness_threshold,
        max_claims=max_claims,
    )

    existing_keys = {
        (c.passage_start, c.passage_end)
        for c in session.query(Claim).filter_by(investigation_id=investigation_id, document_id=doc.id).all()
    }
    created_claims = 0
    for item in result.claims:
        key = (item.passage_start, item.passage_end)
        if key in existing_keys:
            continue
        status, confidence, rationale = _suggest_initial_status(item.statement_type)
        session.add(
            Claim(
                investigation_id=investigation_id,
                document_id=doc.id,
                passage_start=item.passage_start,
                passage_end=item.passage_end,
                original_text=item.text,
                passage_sha256=item.passage_sha256,
                language=item.language,
                language_confidence=item.language_confidence,
                statement_type=item.statement_type,
                checkworthiness=item.checkworthiness,
                verification_status=status,
                verification_rationale=rationale,
                confidence=confidence,
                origin="automated",
                method=EXTRACT_METHOD,
                method_version=EXTRACT_VERSION,
                review_status="unreviewed",
                created_by=_actor(user, system_context),
            )
        )
        created_claims += 1

    existing_frames = {
        (f.category, f.passage_start)
        for f in session.query(FrameObservation).filter_by(investigation_id=investigation_id, document_id=doc.id).all()
    }
    created_frames = 0
    for cand in result.frames:
        key = (cand.category, cand.start)
        if key in existing_frames:
            continue
        session.add(
            FrameObservation(
                investigation_id=investigation_id,
                document_id=doc.id,
                category=cand.category,
                passage_start=cand.start,
                passage_end=cand.end,
                excerpt=cand.excerpt,
                cues_json=_json_dump(cand.cues),
                reason=cand.reason,
                alternatives_json=_json_dump(cand.alternative_interpretations),
                requires_context=bool(cand.requires_context),
                language=cand.language,
                confidence=cand.confidence,
                method=cand.method,
                method_version=cand.method_version,
                review_status="unreviewed",
            )
        )
        created_frames += 1

    session.commit()
    _audit(session, "integrity.analyze_document", _actor(user, system_context), f"document:{doc.id}",
           {"investigation": investigation_id, "claims_created": created_claims,
            "frames_created": created_frames, "language": language,
            "method": EXTRACT_METHOD, "method_version": EXTRACT_VERSION})
    return {
        "document_id": doc.id,
        "language": language,
        "language_profile": result.language_profile.to_dict(),
        "claims_created": created_claims,
        "claims_skipped_existing": len(result.claims) - created_claims,
        "frames_created": created_frames,
        "frames_skipped_existing": len(result.frames) - created_frames,
        "method": EXTRACT_METHOD,
        "method_version": EXTRACT_VERSION,
    }


def analyze_investigation(
    session: Session,
    investigation_id: int,
    user: Any = None,
    *,
    limit: int = DEFAULT_DOC_LIMIT,
    only_unanalyzed: bool = False,
    include_frames: bool = True,
    cluster: bool = True,
    system_context: bool = False,
) -> Dict[str, Any]:
    """Run extraction over up to ``limit`` in-scope documents, then (optionally) cross-language clustering."""
    _require_write(session, user, investigation_id, "run integrity analysis", system_context)
    docs = _visible_scope_docs(session, investigation_id, user, limit=max(1, int(limit)), system_context=system_context)
    analyzed_ids = {
        row[0] for row in session.query(Claim.document_id).filter(Claim.investigation_id == investigation_id).distinct()
    }
    selected = [d for d in docs if not only_unanalyzed or d.id not in analyzed_ids]
    results = []
    for doc in selected:
        try:
            results.append(analyze_document(
                session, investigation_id, doc.id, user,
                include_frames=include_frames, system_context=system_context,
            ))
        except Exception as exc:  # one bad document must not abort the batch
            session.rollback()
            results.append({"document_id": doc.id, "error": f"{type(exc).__name__}: {exc}"})
    clusters = build_claim_clusters(session, investigation_id, user, system_context=system_context) if cluster else []
    return {
        "investigation_id": investigation_id,
        "documents_in_scope": len(docs),
        "documents_selected": len(selected),
        "documents_analyzed": sum(1 for r in results if "error" not in r),
        "documents_failed": sum(1 for r in results if "error" in r),
        "claims_created": sum(r.get("claims_created", 0) for r in results),
        "frames_created": sum(r.get("frames_created", 0) for r in results),
        "clusters_created": len(clusters),
        "results": results,
    }


def list_claims(
    session: Session,
    investigation_id: int,
    user: Any = None,
    *,
    status: Optional[str] = None,
    statement_type: Optional[str] = None,
    language: Optional[str] = None,
    document_id: Optional[int] = None,
    review_status: Optional[str] = None,
    verifiable_only: bool = False,
    limit: int = 500,
    system_context: bool = False,
) -> List[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    q = session.query(Claim).filter(Claim.investigation_id == investigation_id)
    if status:
        q = q.filter(Claim.verification_status == status)
    if statement_type:
        q = q.filter(Claim.statement_type == statement_type)
    if language:
        q = q.filter(Claim.language == language)
    if document_id:
        q = q.filter(Claim.document_id == document_id)
    if review_status:
        q = q.filter(Claim.review_status == review_status)
    if verifiable_only:
        q = q.filter(~Claim.statement_type.in_(sorted(verification.NON_FACTUAL_TYPES)))
    rows = q.order_by(Claim.document_id.asc(), Claim.passage_start.asc()).limit(max(1, int(limit))).all()
    return [_claim_row(c) for c in rows]


def get_claim(session: Session, investigation_id: int, claim_id: int, user: Any = None,
              *, system_context: bool = False) -> Optional[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    claim = session.query(Claim).filter_by(id=claim_id, investigation_id=investigation_id).first()
    if claim is None:
        return None
    data = _claim_row(claim)
    data["evidence_links"] = [
        {
            "id": link.id,
            "evidence_token": link.evidence_token,
            "document_id": link.document_id,
            "external_reference": link.external_reference,
            "relation": link.relation,
            "independence_key": link.independence_key,
            "note": link.note,
            "added_by": link.added_by,
            "created_at": _iso(link.created_at),
        }
        for link in sorted(claim.evidence_links, key=lambda x: x.id or 0)
    ]
    summary = verification.summarise_evidence(_link_dicts(claim))
    data["evidence_summary"] = summary.to_dict()
    data["suggested_assessment"] = dict(zip(("status", "confidence", "rationale"),
                                            verification.suggest_status(claim.statement_type, summary)))
    data["status_definitions"] = verification.VERIFICATION_STATUSES
    return data


def _link_dicts(claim: Claim) -> List[Dict[str, Any]]:
    return [
        {
            "relation": link.relation,
            "independence_key": link.independence_key,
            "evidence_token": link.evidence_token,
            "document_id": link.document_id,
            "external_reference": link.external_reference,
        }
        for link in claim.evidence_links
    ]


def link_claim_evidence(
    session: Session,
    investigation_id: int,
    claim_id: int,
    user: Any,
    *,
    relation: str,
    document_id: Optional[int] = None,
    evidence_token: Optional[str] = None,
    external_reference: Optional[str] = None,
    independence_key: Optional[str] = None,
    note: Optional[str] = None,
    system_context: bool = False,
) -> Dict[str, Any]:
    """Link supporting/contradicting/context material to a claim. A link is not itself a verdict."""
    _require_write(session, user, investigation_id, "link evidence to a claim", system_context)
    claim = session.query(Claim).filter_by(id=claim_id, investigation_id=investigation_id).first()
    if claim is None:
        raise ValueError("Claim not found in this investigation.")
    relation = (relation or "").strip()
    if relation not in verification.RELATIONS:
        raise ValueError(f"Unknown evidence relation '{relation}'.")
    if not any([document_id, evidence_token, external_reference]):
        raise ValueError("Provide a document, an evidence token or an external reference.")
    if document_id is not None:
        _scoped_document(session, investigation_id, int(document_id))
    if evidence_token:
        ev = session.query(Evidence).filter(Evidence.evidence_id == evidence_token).first()
        if ev is None or ev.investigation_id != investigation_id:
            raise ValueError("Evidence token is not registered in this investigation.")

    link = ClaimEvidenceLink(
        claim_id=claim.id,
        evidence_token=evidence_token,
        document_id=document_id,
        external_reference=external_reference,
        relation=relation,
        independence_key=(independence_key or "").strip() or None,
        note=note,
        added_by=_actor(user, system_context),
    )
    session.add(link)

    summary = verification.summarise_evidence(
        _link_dicts(claim) + [{
            "relation": relation,
            "independence_key": independence_key,
            "evidence_token": evidence_token,
            "document_id": document_id,
            "external_reference": external_reference,
        }]
    )
    status, confidence, rationale = verification.suggest_status(claim.statement_type, summary)
    before = {"verification_status": claim.verification_status, "confidence": claim.confidence,
              "verification_rationale": claim.verification_rationale}
    claim.verification_status = status
    claim.confidence = confidence
    claim.verification_rationale = "Automated suggestion from linked evidence (requires analyst review). " + rationale
    claim.origin = "automated"
    claim.version = int(claim.version or 1) + 1
    _revision(session, investigation_id, "claim", claim.id, claim.version,
              {"evidence_link_added": [None, {"relation": relation, "document_id": document_id,
                                             "evidence_token": evidence_token,
                                             "external_reference": external_reference}],
               **{k: [v, getattr(claim, k)] for k, v in before.items()}},
              note, _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.claim_link_evidence", _actor(user, system_context), f"claim:{claim.id}",
           {"relation": relation, "document": document_id, "token": evidence_token,
            "suggested_status": status})
    return get_claim(session, investigation_id, claim.id, user, system_context=system_context) or {}


def review_claim(
    session: Session,
    investigation_id: int,
    claim_id: int,
    user: Any,
    *,
    verification_status: str,
    confidence: str,
    rationale: str,
    system_context: bool = False,
) -> Dict[str, Any]:
    """Record an analyst's verification decision. A rationale is mandatory for substantive statuses."""
    _require_write(session, user, investigation_id, "review a claim", system_context)
    claim = session.query(Claim).filter_by(id=claim_id, investigation_id=investigation_id).first()
    if claim is None:
        raise ValueError("Claim not found in this investigation.")
    error = verification.validate_status_change(verification_status, confidence, rationale, by_analyst=True)
    if error:
        raise ValueError(error)
    before = {"verification_status": claim.verification_status, "confidence": claim.confidence,
              "verification_rationale": claim.verification_rationale, "review_status": claim.review_status}
    claim.verification_status = verification_status
    claim.confidence = confidence
    claim.verification_rationale = rationale.strip()
    claim.origin = "analyst"
    claim.review_status = "reviewed"
    claim.reviewed_by = _actor(user, system_context)
    claim.reviewed_at = utcnow()
    claim.version = int(claim.version or 1) + 1
    _revision(session, investigation_id, "claim", claim.id, claim.version,
              {k: [v, getattr(claim, k)] for k, v in before.items()}, rationale, _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.claim_review", _actor(user, system_context), f"claim:{claim.id}",
           {"from": before["verification_status"], "to": verification_status, "confidence": confidence})
    return get_claim(session, investigation_id, claim.id, user, system_context=system_context) or {}


def suggest_evidence_candidates(
    session: Session,
    investigation_id: int,
    claim_id: int,
    user: Any = None,
    *,
    limit: int = 10,
    system_context: bool = False,
) -> List[Dict[str, Any]]:
    """
    Return in-scope documents that may be relevant to a claim, ranked by normalized token overlap.

    These are RESEARCH LEADS in material the analyst can already access. They are not "found facts", they
    are not fetched from the internet, and no URL or quotation is invented.
    """
    _require_read(user, investigation_id, system_context)
    claim = session.query(Claim).filter_by(id=claim_id, investigation_id=investigation_id).first()
    if claim is None:
        return []
    stop = {"the", "and", "that", "with", "from", "this", "have", "were", "been", "which", "their", "said", "says"}
    toks = {
        t for t in re.findall(r"[\w\u0600-\u06ff\u0400-\u04ff\u4e00-\u9fff]+", normalize_for_matching(claim.original_text, claim.language))
        if len(t) >= 3 and t not in stop
    }
    if not toks:
        return []
    docs = _visible_scope_docs(session, investigation_id, user, system_context=system_context)
    scored = []
    for doc in docs:
        if doc.id == claim.document_id:
            continue
        dtoks = set(re.findall(r"[\w\u0600-\u06ff\u0400-\u04ff\u4e00-\u9fff]+", normalize_for_matching(doc.text or "", claim.language)))
        overlap = toks & dtoks
        if not overlap:
            continue
        score = len(overlap) / max(1, len(toks))
        snippet = ""
        for sentence in re.split(r"(?<=[.!?。！？؟])\s+", doc.text or ""):
            if any(t in sentence.lower() for t in list(overlap)[:6]):
                snippet = sentence.strip()[:400]
                break
        scored.append({
            "document_id": doc.id,
            "title": doc.title,
            "url": doc.url,
            "platform": doc.platform,
            "language": _document_language(session, doc),
            "published_at": _iso(doc.publication_timestamp),
            "score": round(score, 3),
            "shared_terms": sorted(overlap)[:10],
            "snippet": snippet or (doc.text or "")[:300],
            "status": "lead_only",
            "caveat": "Candidate for analyst inspection. Token overlap is not evidence that the document supports or contradicts the claim.",
        })
    scored.sort(key=lambda r: (-r["score"], r["document_id"]))
    return scored[: max(1, int(limit))]


def list_frames(
    session: Session,
    investigation_id: int,
    user: Any = None,
    *,
    category: Optional[str] = None,
    document_id: Optional[int] = None,
    review_status: Optional[str] = None,
    language: Optional[str] = None,
    limit: int = 500,
    system_context: bool = False,
) -> List[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    q = session.query(FrameObservation).filter(FrameObservation.investigation_id == investigation_id)
    if category:
        q = q.filter(FrameObservation.category == category)
    if document_id:
        q = q.filter(FrameObservation.document_id == document_id)
    if review_status:
        q = q.filter(FrameObservation.review_status == review_status)
    if language:
        q = q.filter(FrameObservation.language == language)
    rows = q.order_by(FrameObservation.document_id.asc(), FrameObservation.passage_start.asc()).limit(max(1, int(limit))).all()
    return [_frame_row(f) for f in rows]


def review_frame(
    session: Session,
    investigation_id: int,
    frame_id: int,
    user: Any,
    *,
    review_status: str,
    note: Optional[str] = None,
    system_context: bool = False,
) -> Dict[str, Any]:
    _require_write(session, user, investigation_id, "review a framing observation", system_context)
    if review_status not in FRAME_REVIEW_STATUSES:
        raise ValueError(f"Unknown frame review status '{review_status}'.")
    if review_status in ("disputed", "rejected") and not (note or "").strip():
        raise ValueError("An analyst note is required when disputing or rejecting an observation.")
    frame = session.query(FrameObservation).filter_by(id=frame_id, investigation_id=investigation_id).first()
    if frame is None:
        raise ValueError("Framing observation not found in this investigation.")
    before = frame.review_status
    frame.review_status = review_status
    frame.analyst_note = note
    frame.reviewed_by = _actor(user, system_context)
    _revision(session, investigation_id, "frame_observation", frame.id, 1,
              {"review_status": [before, review_status], "analyst_note": [None, note]}, note,
              _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.frame_review", _actor(user, system_context), f"frame:{frame.id}",
           {"from": before, "to": review_status})
    return _frame_row(frame)


def taxonomy() -> List[Dict[str, Any]]:
    """The configurable framing taxonomy (categories, scope and DISARM cross-references)."""
    try:
        data = json.loads(framing.TAXONOMY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []
    return data.get("categories", [])


def repetition_report(session: Session, investigation_id: int, user: Any = None,
                      *, min_sources: int = 3, system_context: bool = False) -> List[Dict[str, Any]]:
    """Cross-document sentence repetition with benign explanations attached (never a coordination verdict)."""
    _require_read(user, investigation_id, system_context)
    docs = _visible_scope_docs(session, investigation_id, user, limit=MAX_PROVENANCE_DOCS, system_context=system_context)
    return framing.detect_repetition([(str(d.id), d.text or "") for d in docs], min_sources=max(2, int(min_sources)))


# ---------------------------------------------------------------------------
# Cross-language claim clusters
# ---------------------------------------------------------------------------


def _claim_features(session: Session, claim: Claim, translation: Optional[str] = None):
    return crosslingual.extract_features(claim.original_text, claim.language, translation=translation)


def build_claim_clusters(
    session: Session,
    investigation_id: int,
    user: Any = None,
    *,
    threshold: float = CLAIM_CLUSTER_THRESHOLD,
    max_claims: int = MAX_CLUSTER_CLAIMS,
    system_context: bool = False,
) -> List[Dict[str, Any]]:
    """
    Cluster claims across languages using the deterministic cross-lingual matcher.

    Only ``likely_same_claim`` pairs above ``threshold`` are linked, so a shared topic is not enough.
    Unreviewed clusters are replaced on each run; analyst-accepted/rejected clusters are preserved.
    """
    _require_write(session, user, investigation_id, "build cross-language claim clusters", system_context)
    claims = (
        session.query(Claim)
        .filter(Claim.investigation_id == investigation_id)
        .order_by(Claim.checkworthiness.desc(), Claim.id.asc())
        .limit(max(2, int(max_claims)))
        .all()
    )
    if len(claims) < 2:
        return []

    doc_ids = {c.document_id for c in claims if c.document_id}
    translations = {
        t.document_id: t.translated_text
        for t in session.query(DocumentTranslation).filter(
            DocumentTranslation.document_id.in_(sorted(doc_ids) or [-1]),
            DocumentTranslation.target_language == "en",
            DocumentTranslation.translation_status == "TRANSLATED",
        ).all()
        if t.translated_text
    }
    docs = {d.id: d for d in session.query(Document).filter(Document.id.in_(sorted(doc_ids) or [-1])).all()}

    items = []
    for claim in claims:
        translation = translations.get(claim.document_id) if claim.language not in ("en", "und") else None
        try:
            items.append((str(claim.id), _claim_features(session, claim, translation)))
        except Exception:
            continue
    if len(items) < 2:
        return []

    groups = crosslingual.cluster_passages(items, threshold=threshold)
    if not groups:
        return []

    # Replace only unreviewed clusters (reviewed analyst work is preserved).
    old = session.query(ClaimCluster).filter_by(investigation_id=investigation_id, review_status="unreviewed").all()
    for cluster in old:
        session.delete(cluster)
    session.flush()

    created: List[ClaimCluster] = []
    for group in groups:
        member_ids = []
        for raw in group.get("members", []):
            try:
                member_ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        if len(member_ids) < 2:
            continue
        member_claims = [c for c in claims if c.id in set(member_ids)]
        if len(member_claims) < 2:
            continue
        concepts = [c for c in group.get("core_concepts", []) if c]
        names = [c for c in group.get("core_names", []) if c]
        title_bits = ", ".join(concepts[:4]) if concepts else ", ".join(names[:3])
        title = (f"Cross-language claim candidate: {title_bits}" if title_bits else "Cross-language claim candidate")[:255]
        description = (
            "Candidate grouping of claims that the deterministic matcher judged likely to express the same claim "
            f"across {', '.join(group.get('languages', [])) or 'unknown'} languages. This is a machine suggestion, "
            "not an analyst-accepted narrative. Inspect the pairwise evidence and the original passages before use."
        )
        first_doc = None
        first_at = None
        for claim in member_claims:
            doc = docs.get(claim.document_id)
            if doc is None or doc.publication_timestamp is None:
                continue
            if first_at is None or doc.publication_timestamp < first_at:
                first_at = doc.publication_timestamp
                first_doc = doc.id
        cluster = ClaimCluster(
            investigation_id=investigation_id,
            title=title,
            description=description,
            languages_json=_json_dump(group.get("languages", [])),
            core_concepts_json=_json_dump(concepts),
            core_names_json=_json_dump(names),
            pairwise_json=_json_dump(group.get("pairwise", [])),
            first_observed_document_id=first_doc,
            first_observed_at=first_at,
            method=CLUSTER_METHOD,
            method_version=crosslingual.METHOD_VERSION,
            review_status="unreviewed",
        )
        session.add(cluster)
        session.flush()
        for claim in member_claims:
            session.add(ClaimClusterMember(cluster_id=cluster.id, claim_id=claim.id))
        created.append(cluster)
    session.commit()
    _audit(session, "integrity.clusters_build", _actor(user, system_context), f"investigation:{investigation_id}",
           {"clusters": len(created), "claims": len(claims), "threshold": threshold,
            "method": CLUSTER_METHOD, "method_version": crosslingual.METHOD_VERSION})
    return [_cluster_row(session, c) for c in created]


def list_clusters(session: Session, investigation_id: int, user: Any = None, *,
                  review_status: Optional[str] = None, limit: int = 200,
                  system_context: bool = False) -> List[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    q = session.query(ClaimCluster).filter(ClaimCluster.investigation_id == investigation_id)
    if review_status:
        q = q.filter(ClaimCluster.review_status == review_status)
    rows = q.order_by(ClaimCluster.id.desc()).limit(max(1, int(limit))).all()
    return [_cluster_row(session, c) for c in rows]


def review_cluster(
    session: Session,
    investigation_id: int,
    cluster_id: int,
    user: Any,
    *,
    review_status: str,
    note: Optional[str] = None,
    system_context: bool = False,
) -> Dict[str, Any]:
    _require_write(session, user, investigation_id, "review a claim cluster", system_context)
    if review_status not in CLUSTER_REVIEW_STATUSES:
        raise ValueError(f"Unknown cluster review status '{review_status}'.")
    cluster = session.query(ClaimCluster).filter_by(id=cluster_id, investigation_id=investigation_id).first()
    if cluster is None:
        raise ValueError("Claim cluster not found in this investigation.")
    before = cluster.review_status
    cluster.review_status = review_status
    if note:
        cluster.description = (cluster.description or "") + f"\n\nAnalyst note: {note.strip()}"
    _revision(session, investigation_id, "claim_cluster", cluster.id, 1, {"review_status": [before, review_status]},
              note, _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.cluster_review", _actor(user, system_context), f"cluster:{cluster.id}",
           {"from": before, "to": review_status})
    return _cluster_row(session, cluster)


def promote_cluster_to_narrative(
    session: Session,
    investigation_id: int,
    cluster_id: int,
    user: Any,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    system_context: bool = False,
) -> Dict[str, Any]:
    """
    Create a Narrative from an analyst-accepted claim cluster and link the underlying documents.

    The narrative's ``confidence`` is set to 0.0: a candidate cluster does not establish the narrative's
    prevalence, intent or coordination. Method and version are written into the description.
    """
    _require_write(session, user, investigation_id, "promote a claim cluster to a narrative", system_context)
    cluster = session.query(ClaimCluster).filter_by(id=cluster_id, investigation_id=investigation_id).first()
    if cluster is None:
        raise ValueError("Claim cluster not found in this investigation.")
    rows = _cluster_row(session, cluster)
    if cluster.narrative_id:
        existing = session.query(Narrative).filter_by(id=cluster.narrative_id).first()
        if existing is not None:
            return {"narrative_id": existing.id, "created": False}

    doc_ids = sorted({m["document_id"] for m in rows["members"] if m.get("document_id")})
    if not doc_ids:
        raise ValueError("The cluster has no linked documents.")
    narrative = Narrative(
        name=(name or cluster.title)[:255],
        description=(description or cluster.description or "") + (
            f"\n\nPromoted from claim cluster #{cluster.id} by {_actor(user, system_context)}. "
            f"Method: {cluster.method} {cluster.method_version}. "
            "Promotion records an analyst judgement that the grouping is analytically useful; it does not validate "
            "the claims or establish coordination."
        ),
        status="MONITORING",
        confidence=0.0,
    )
    session.add(narrative)
    session.flush()
    for doc_id in doc_ids:
        session.add(NarrativeDocument(narrative_id=narrative.id, document_id=doc_id, similarity_score=0.0))
    cluster.narrative_id = narrative.id
    cluster.review_status = "accepted"
    _revision(session, investigation_id, "claim_cluster", cluster.id, 1,
              {"narrative_id": [None, narrative.id]}, "Promoted to narrative", _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.cluster_promote", _actor(user, system_context), f"cluster:{cluster.id}",
           {"narrative_id": narrative.id, "documents": len(doc_ids)})
    return {"narrative_id": narrative.id, "created": True}


# ---------------------------------------------------------------------------
# Provenance, propagation and origin
# ---------------------------------------------------------------------------


def build_provenance_links(
    session: Session,
    investigation_id: int,
    user: Any = None,
    *,
    max_docs: int = MAX_PROVENANCE_DOCS,
    min_sources: int = 2,
    include_translation: bool = True,
    system_context: bool = False,
) -> Dict[str, Any]:
    """
    Derive observable/inferred document relationships: exact/near-duplicate text, explicit URL links and
    translation-assisted similarity.

    * ``basis='observed'`` means the textual overlap or hyperlink is directly present in the records.
    * Propagation DIRECTION is only stated as ``explicit`` (hyperlink) or ``timestamp``; otherwise it is
      ``unknown``. A similarity score never establishes who copied whom.
    """
    _require_write(session, user, investigation_id, "build provenance relationships", system_context)
    docs = _visible_scope_docs(session, investigation_id, user, limit=max(2, int(max_docs)), system_context=system_context)
    doc_by_id = {d.id: d for d in docs}
    existing = {
        (l.from_document_id, l.to_document_id, l.relation)
        for l in session.query(ProvenanceLink).filter_by(investigation_id=investigation_id).all()
    }
    created = 0
    skipped = 0

    def add(from_id: int, to_id: int, relation: str, basis: str, direction: str, score: Optional[float],
            evidence: Dict[str, Any]) -> None:
        nonlocal created, skipped
        if from_id == to_id or (from_id, to_id, relation) in existing:
            skipped += 1
            return
        session.add(ProvenanceLink(
            investigation_id=investigation_id,
            from_document_id=from_id,
            to_document_id=to_id,
            relation=relation,
            basis=basis,
            direction_basis=direction,
            score=score,
            evidence_json=_json_dump(evidence),
            method=PROVENANCE_METHOD,
            method_version=framing.METHOD_VERSION,
        ))
        existing.add((from_id, to_id, relation))
        created += 1

    # 1. Repeated sentences (identical or near-identical) across distinct documents.
    groups = framing.detect_repetition(
        [(str(d.id), d.text or "") for d in docs], min_sources=max(2, int(min_sources))
    )
    for group in groups:
        ids = []
        for raw in group.get("sources", []):
            try:
                ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        pairs = 0
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                if pairs >= MAX_PAIRWISE_PER_GROUP:
                    break
                a, b = doc_by_id.get(ids[i]), doc_by_id.get(ids[j])
                if a is None or b is None:
                    continue
                ta, tb = a.publication_timestamp, b.publication_timestamp
                if ta is not None and tb is not None and ta != tb:
                    first, second = (a, b) if ta < tb else (b, a)
                    direction = "timestamp"
                else:
                    first, second = (a, b) if a.id < b.id else (b, a)
                    direction = "unknown"
                add(first.id, second.id, "near_duplicate", "observed", direction,
                    1.0 if group.get("match_type") == "identical" else None,
                    {"sentence": group.get("sentence"), "match_type": group.get("match_type"),
                     "occurrences": group.get("occurrences"),
                     "alternative_explanations": group.get("alternative_explanations", []),
                     "note": group.get("note")})
                pairs += 1

    # 2. Explicit hyperlinks from one in-scope document to another's URL.
    by_url = {}
    for doc in docs:
        if doc.url:
            by_url[doc.url.strip().rstrip("/").lower()] = doc
    for doc in docs:
        for url in _URL_RE.findall(doc.text or ""):
            target = by_url.get(url.strip().rstrip("/").lower())
            if target is not None:
                add(doc.id, target.id, "link", "observed", "explicit", 1.0,
                    {"url": url, "note": "The source text contains a hyperlink to the target document."})

    # 3. Translation-assisted cross-language similarity (inferred, direction unknown).
    if include_translation:
        translations = session.query(DocumentTranslation).filter(
            DocumentTranslation.document_id.in_(sorted(doc_by_id) or [-1]),
            DocumentTranslation.target_language == "en",
            DocumentTranslation.translation_status == "TRANSLATED",
        ).all()
        pairs = 0
        for tr in translations:
            source = doc_by_id.get(tr.document_id)
            if source is None or not tr.translated_text or pairs >= MAX_PAIRWISE_PER_GROUP:
                continue
            try:
                fa = crosslingual.extract_features(source.text or "", _document_language(session, source),
                                                   translation=tr.translated_text)
            except Exception:
                continue
            for other in docs:
                if other.id == source.id or pairs >= MAX_PAIRWISE_PER_GROUP:
                    continue
                other_lang = _document_language(session, other)
                if other_lang == fa.language:
                    continue
                try:
                    fb = crosslingual.extract_features(other.text or "", other_lang)
                    result = crosslingual.match(fa, fb)
                except Exception:
                    continue
                if result.verdict != "likely_same_claim":
                    continue
                add(source.id, other.id, "translation", "inferred", "unknown", result.score,
                    {"verdict": result.verdict, "signals": result.signals,
                     "translation_provider": tr.translation_provider, "translation_model": tr.translation_model,
                     "note": "A machine translation assisted the comparison. This is an inferred relationship, "
                             "not proof of translation or of who copied whom."})
                pairs += 1

    session.commit()
    _audit(session, "integrity.provenance_build", _actor(user, system_context), f"investigation:{investigation_id}",
           {"documents": len(docs), "created": created, "skipped": skipped})
    return {"documents": len(docs), "created": created, "skipped_existing": skipped,
            "method": PROVENANCE_METHOD, "method_version": framing.METHOD_VERSION}


def list_provenance(session: Session, investigation_id: int, user: Any = None, *,
                    relation: Optional[str] = None, limit: int = 500,
                    system_context: bool = False) -> List[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    q = session.query(ProvenanceLink).filter(ProvenanceLink.investigation_id == investigation_id)
    if relation:
        q = q.filter(ProvenanceLink.relation == relation)
    rows = q.order_by(ProvenanceLink.id.desc()).limit(max(1, int(limit))).all()
    return [_provenance_row(link) for link in rows]


def _earliest_for_subject(session: Session, investigation_id: int, subject_type: str,
                          subject_id: int) -> Tuple[Optional[int], Optional[datetime]]:
    if subject_type == "claim":
        claim = session.query(Claim).filter_by(id=subject_id, investigation_id=investigation_id).first()
        if claim is None or claim.document_id is None:
            return None, None
        doc = session.query(Document).filter_by(id=claim.document_id).first()
        return (doc.id, doc.publication_timestamp) if doc else (None, None)
    if subject_type == "cluster":
        cluster = session.query(ClaimCluster).filter_by(id=subject_id, investigation_id=investigation_id).first()
        if cluster is None:
            return None, None
        doc_ids = [
            c.document_id
            for c in session.query(Claim)
            .join(ClaimClusterMember, ClaimClusterMember.claim_id == Claim.id)
            .filter(ClaimClusterMember.cluster_id == cluster.id)
            .all()
            if c.document_id
        ]
        docs = session.query(Document).filter(Document.id.in_(doc_ids or [-1])).all()
        dated = [d for d in docs if d.publication_timestamp is not None]
        if not dated:
            return (docs[0].id if docs else None), None
        first = min(dated, key=lambda d: (d.publication_timestamp, d.id))
        return first.id, first.publication_timestamp
    raise ValueError("subject_type must be 'claim' or 'cluster'.")


def compute_origin(session: Session, investigation_id: int, subject_type: str, subject_id: int,
                   user: Any = None, *, system_context: bool = False) -> Dict[str, Any]:
    """Create/refresh the *earliest observed* record for a claim or cluster. Never called 'origin'."""
    _require_write(session, user, investigation_id, "assess provenance origin", system_context)
    if subject_type not in ("claim", "cluster"):
        raise ValueError("subject_type must be 'claim' or 'cluster'.")
    if subject_type == "claim" and session.query(Claim).filter_by(id=subject_id, investigation_id=investigation_id).first() is None:
        raise ValueError("Claim not found in this investigation.")
    if subject_type == "cluster" and session.query(ClaimCluster).filter_by(id=subject_id, investigation_id=investigation_id).first() is None:
        raise ValueError("Cluster not found in this investigation.")
    doc_id, observed_at = _earliest_for_subject(session, investigation_id, subject_type, subject_id)
    row = session.query(OriginAssessment).filter_by(
        investigation_id=investigation_id, subject_type=subject_type, subject_id=subject_id
    ).first()
    created = False
    if row is None:
        row = OriginAssessment(
            investigation_id=investigation_id,
            subject_type=subject_type,
            subject_id=subject_id,
            earliest_observed_document_id=doc_id,
            earliest_observed_at=observed_at,
            status="earliest_observed_only" if doc_id else "unresolved",
            basis=(
                "Earliest appearance among records collected for this investigation. The database's earliest "
                "record is NOT evidence of the narrative's true origin: an inaccessible source may have published it earlier."
            ),
            updated_by=_actor(user, system_context),
        )
        session.add(row)
        created = True
    else:
        before = {"earliest_observed_document_id": row.earliest_observed_document_id,
                  "earliest_observed_at": _iso(row.earliest_observed_at)}
        row.earliest_observed_document_id = doc_id
        row.earliest_observed_at = observed_at
        row.updated_by = _actor(user, system_context)
        _revision(session, investigation_id, "origin_assessment", row.id or 0, 1,
                  {k: [v, (doc_id if k.endswith("document_id") else _iso(observed_at))] for k, v in before.items()},
                  "Refreshed earliest observed appearance", _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.origin_compute", _actor(user, system_context),
           f"{subject_type}:{subject_id}", {"document": doc_id, "created": created})
    return _origin_row(row)


def record_origin_research(
    session: Session,
    investigation_id: int,
    subject_type: str,
    subject_id: int,
    user: Any,
    *,
    earliest_known_reference: Optional[str] = None,
    earliest_known_at: Optional[datetime] = None,
    original_publisher: Optional[str] = None,
    status: Optional[str] = None,
    basis: Optional[str] = None,
    system_context: bool = False,
) -> Dict[str, Any]:
    """Record analyst research about an EARLIER publication, with the reference required."""
    _require_write(session, user, investigation_id, "record provenance research", system_context)
    row = session.query(OriginAssessment).filter_by(
        investigation_id=investigation_id, subject_type=subject_type, subject_id=subject_id
    ).first()
    if row is None:
        row = compute_origin(session, investigation_id, subject_type, subject_id, user,
                             system_context=system_context)
        row = session.query(OriginAssessment).filter_by(
            investigation_id=investigation_id, subject_type=subject_type, subject_id=subject_id
        ).first()
    new_status = status or row.status
    if new_status not in ORIGIN_STATUSES:
        raise ValueError(f"Unknown origin status '{new_status}'.")
    if earliest_known_reference and not (basis or "").strip():
        raise ValueError("Describe the basis for the earlier publication (what the reference shows).")
    if new_status == "established" and not (earliest_known_reference or "").strip():
        raise ValueError("An established origin requires an external reference to the earlier publication.")
    before = {k: getattr(row, k) for k in ("earliest_known_reference", "earliest_known_at", "original_publisher",
                                            "status", "basis")}
    row.earliest_known_reference = earliest_known_reference or row.earliest_known_reference
    row.earliest_known_at = earliest_known_at or row.earliest_known_at
    row.original_publisher = original_publisher or row.original_publisher
    row.status = new_status
    row.basis = basis or row.basis
    row.updated_by = _actor(user, system_context)
    _revision(session, investigation_id, "origin_assessment", row.id, 1,
              {k: [_iso(v) if isinstance(v, datetime) else v, _iso(getattr(row, k)) if isinstance(getattr(row, k), datetime) else getattr(row, k)]
               for k, v in before.items()}, basis, _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.origin_research", _actor(user, system_context),
           f"{subject_type}:{subject_id}", {"status": new_status, "has_reference": bool(earliest_known_reference)})
    return _origin_row(row)


def get_origin(session: Session, investigation_id: int, subject_type: str, subject_id: int,
               user: Any = None, *, system_context: bool = False) -> Optional[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    row = session.query(OriginAssessment).filter_by(
        investigation_id=investigation_id, subject_type=subject_type, subject_id=subject_id
    ).first()
    return _origin_row(row) if row else None


# ---------------------------------------------------------------------------
# Attribution hypotheses
# ---------------------------------------------------------------------------


def create_attribution_hypothesis(
    session: Session,
    investigation_id: int,
    user: Any,
    *,
    subject: str,
    actor: str,
    relationship_type: str,
    statement: str,
    evidence: Optional[Sequence[Dict[str, Any]]] = None,
    methodology: Optional[str] = None,
    unproven_links: Optional[str] = None,
    alternative_explanations: Optional[str] = None,
    confidence: Optional[str] = None,
    system_context: bool = False,
) -> Dict[str, Any]:
    _require_write(session, user, investigation_id, "create an attribution hypothesis", system_context)
    if relationship_type not in attribution_rules.RELATIONSHIP_TYPES:
        raise ValueError(f"Unknown attribution relationship type '{relationship_type}'.")
    if not (subject or "").strip() or not (actor or "").strip() or not (statement or "").strip():
        raise ValueError("Subject, actor and statement are required.")
    hypothesis = AttributionHypothesis(
        investigation_id=investigation_id,
        subject=subject.strip()[:512],
        actor=actor.strip()[:255],
        relationship_type=relationship_type,
        statement=statement.strip(),
        confidence="insufficient",
        status="proposed",
        methodology=methodology,
        unproven_links=unproven_links,
        alternative_explanations=alternative_explanations,
        created_by=_actor(user, system_context),
        version=1,
    )
    session.add(hypothesis)
    session.flush()
    for item in evidence or []:
        _add_attribution_evidence_row(session, investigation_id, hypothesis, item, _actor(user, system_context))
    session.flush()
    assessment = attribution_rules.assess_confidence(relationship_type, _attribution_evidence_dicts(hypothesis),
                                                     methodology)
    chosen = confidence or assessment["max_confidence"]
    error = attribution_rules.validate_confidence_choice(chosen, assessment, by_analyst=True)
    if error:
        raise ValueError(error)
    hypothesis.confidence = chosen
    hypothesis.assessment_json = _json_dump(assessment)
    session.commit()
    _audit(session, "integrity.attribution_create", _actor(user, system_context), f"hypothesis:{hypothesis.id}",
           {"relationship_type": relationship_type, "confidence": chosen,
            "supporting": assessment.get("independent_supporting_items"),
            "contradicting": assessment.get("contradicting_items")})
    return _attribution_row(hypothesis)


def _attribution_evidence_dicts(hypothesis: AttributionHypothesis) -> List[Dict[str, Any]]:
    return [
        {"category": e.category, "stance": e.stance, "evidence_token": e.evidence_token,
         "document_id": e.document_id, "external_reference": e.external_reference,
         "independence_key": e.independence_key}
        for e in hypothesis.evidence
    ]


def _add_attribution_evidence_row(
    session: Session,
    investigation_id: int,
    hypothesis: AttributionHypothesis,
    item: Dict[str, Any],
    actor: str,
) -> AttributionEvidence:
    category = (item.get("category") or "").strip()
    stance = (item.get("stance") or "").strip()
    if category not in attribution_rules.EVIDENCE_CATEGORIES:
        raise ValueError(f"Unknown evidence category '{category}'.")
    if stance not in ("supports", "contradicts"):
        raise ValueError("Evidence stance must be 'supports' or 'contradicts'.")
    description = (item.get("description") or "").strip()
    if not description:
        raise ValueError("Describe the evidence item.")
    document_id = item.get("document_id")
    if document_id is not None:
        _scoped_document(session, investigation_id, int(document_id))
    token = item.get("evidence_token")
    if token:
        ev = session.query(Evidence).filter(Evidence.evidence_id == token).first()
        if ev is None or ev.investigation_id != investigation_id:
            raise ValueError("Evidence token is not registered in this investigation.")
    row = AttributionEvidence(
        hypothesis_id=hypothesis.id,
        category=category,
        stance=stance,
        evidence_token=token,
        document_id=document_id,
        external_reference=item.get("external_reference"),
        independence_key=item.get("independence_key"),
        description=description,
        added_by=actor,
    )
    session.add(row)
    # Do not also append to ``hypothesis.evidence``: the relationship already reflects the pending row after
    # a flush, and appending here duplicated the item in the assessment (counted twice as corroboration).
    return row


def add_attribution_evidence(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
    user: Any,
    item: Dict[str, Any],
    *,
    system_context: bool = False,
) -> Dict[str, Any]:
    _require_write(session, user, investigation_id, "add attribution evidence", system_context)
    hypothesis = session.query(AttributionHypothesis).filter_by(
        id=hypothesis_id, investigation_id=investigation_id
    ).first()
    if hypothesis is None:
        raise ValueError("Attribution hypothesis not found in this investigation.")
    row = _add_attribution_evidence_row(session, investigation_id, hypothesis, item, _actor(user, system_context))
    session.flush()
    assessment = attribution_rules.assess_confidence(
        hypothesis.relationship_type, _attribution_evidence_dicts(hypothesis), hypothesis.methodology
    )
    hypothesis.assessment_json = _json_dump(assessment)
    if hypothesis.status == "proposed":
        hypothesis.confidence = assessment["max_confidence"]
    hypothesis.version = int(hypothesis.version or 1) + 1
    _revision(session, investigation_id, "attribution_hypothesis", hypothesis.id, hypothesis.version,
              {"evidence_added": [None, {"category": row.category, "stance": row.stance}]},
              None, _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.attribution_evidence", _actor(user, system_context), f"hypothesis:{hypothesis.id}",
           {"category": row.category, "stance": row.stance, "confidence": hypothesis.confidence})
    return _attribution_row(hypothesis)


def reassess_attribution(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
    user: Any = None,
    *,
    system_context: bool = False,
) -> Dict[str, Any]:
    _require_write(session, user, investigation_id, "reassess an attribution hypothesis", system_context)
    hypothesis = session.query(AttributionHypothesis).filter_by(
        id=hypothesis_id, investigation_id=investigation_id
    ).first()
    if hypothesis is None:
        raise ValueError("Attribution hypothesis not found in this investigation.")
    assessment = attribution_rules.assess_confidence(
        hypothesis.relationship_type, _attribution_evidence_dicts(hypothesis), hypothesis.methodology
    )
    previous = hypothesis.confidence
    hypothesis.assessment_json = _json_dump(assessment)
    if hypothesis.status == "proposed":
        hypothesis.confidence = assessment["max_confidence"]
    session.commit()
    _audit(session, "integrity.attribution_reassess", _actor(user, system_context), f"hypothesis:{hypothesis.id}",
           {"max_confidence": assessment["max_confidence"], "recorded_confidence": hypothesis.confidence})
    data = _attribution_row(hypothesis)
    data["confidence_changed"] = previous != hypothesis.confidence
    data["previous_confidence"] = previous
    return data


def review_attribution(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
    user: Any,
    *,
    status: str,
    confidence: Optional[str] = None,
    rationale: Optional[str] = None,
    alternative_explanations: Optional[str] = None,
    unproven_links: Optional[str] = None,
    system_context: bool = False,
) -> Dict[str, Any]:
    _require_write(session, user, investigation_id, "review an attribution hypothesis", system_context)
    if status not in ATTRIBUTION_STATUSES:
        raise ValueError(f"Unknown attribution status '{status}'.")
    if status in ("modified", "disputed", "rejected") and not (rationale or "").strip():
        raise ValueError("A rationale is required when modifying, disputing or rejecting a hypothesis.")
    hypothesis = session.query(AttributionHypothesis).filter_by(
        id=hypothesis_id, investigation_id=investigation_id
    ).first()
    if hypothesis is None:
        raise ValueError("Attribution hypothesis not found in this investigation.")
    assessment = attribution_rules.assess_confidence(
        hypothesis.relationship_type, _attribution_evidence_dicts(hypothesis), hypothesis.methodology
    )
    chosen = confidence or hypothesis.confidence
    error = attribution_rules.validate_confidence_choice(chosen, assessment, by_analyst=True)
    if error:
        raise ValueError(error)
    before = {"status": hypothesis.status, "confidence": hypothesis.confidence,
              "alternative_explanations": hypothesis.alternative_explanations,
              "unproven_links": hypothesis.unproven_links}
    hypothesis.status = status
    hypothesis.confidence = chosen
    hypothesis.alternative_explanations = alternative_explanations or hypothesis.alternative_explanations
    hypothesis.unproven_links = unproven_links or hypothesis.unproven_links
    hypothesis.assessment_json = _json_dump(assessment)
    hypothesis.version = int(hypothesis.version or 1) + 1
    _revision(session, investigation_id, "attribution_hypothesis", hypothesis.id, hypothesis.version,
              {k: [v, getattr(hypothesis, k)] for k, v in before.items()}, rationale, _actor(user, system_context))
    session.commit()
    _audit(session, "integrity.attribution_review", _actor(user, system_context), f"hypothesis:{hypothesis.id}",
           {"from": before["status"], "to": status, "confidence": chosen})
    return _attribution_row(hypothesis)


def list_attribution(session: Session, investigation_id: int, user: Any = None, *,
                     status: Optional[str] = None, limit: int = 200,
                     system_context: bool = False) -> List[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    q = session.query(AttributionHypothesis).filter(AttributionHypothesis.investigation_id == investigation_id)
    if status:
        q = q.filter(AttributionHypothesis.status == status)
    rows = q.order_by(AttributionHypothesis.id.desc()).limit(max(1, int(limit))).all()
    return [_attribution_row(h) for h in rows]


def attribution_relationship_types() -> Dict[str, Any]:
    return {
        "types": attribution_rules.RELATIONSHIP_TYPES,
        "evidence_categories": list(attribution_rules.EVIDENCE_CATEGORIES),
        "direct_categories": {k: sorted(v) for k, v in attribution_rules.DIRECT_CATEGORIES.items()},
        "warnings": attribution_rules.WARNINGS,
        "confidence_levels": list(attribution_rules.CONFIDENCE_ORDER),
        "method_version": attribution_rules.METHOD_VERSION,
    }


# ---------------------------------------------------------------------------
# Audience (aggregate only)
# ---------------------------------------------------------------------------


def create_audience_assessment(
    session: Session,
    investigation_id: int,
    user: Any,
    *,
    kind: str,
    subject_type: str,
    statement: str,
    subject_id: Optional[int] = None,
    confidence: str = "insufficient",
    metric_name: Optional[str] = None,
    metric_value: Optional[float] = None,
    metric_definition: Optional[str] = None,
    metric_source: Optional[str] = None,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
    research_method: Optional[str] = None,
    limitations: Optional[str] = None,
    evidence: Optional[Sequence[Any]] = None,
    system_context: bool = False,
) -> Dict[str, Any]:
    _require_write(session, user, investigation_id, "record an audience assessment", system_context)
    error = audience_rules.validate_assessment(
        kind, subject_type=subject_type, statement=statement, confidence=confidence,
        metric_name=metric_name, metric_value=metric_value, metric_definition=metric_definition,
        metric_source=metric_source, research_method=research_method,
    )
    if error:
        raise ValueError(error)
    if subject_type == "document" and subject_id is not None:
        _scoped_document(session, investigation_id, int(subject_id))
    if subject_type == "narrative" and subject_id is not None:
        if session.query(Narrative).filter_by(id=subject_id).first() is None:
            raise ValueError("Narrative not found.")
    if subject_type in audience_rules.PROHIBITED_SUBJECT_TYPES:
        raise ValueError("Audience analysis is aggregate only; individuals are not valid subjects.")
    row = AudienceAssessment(
        investigation_id=investigation_id,
        subject_type=subject_type,
        subject_id=subject_id,
        kind=kind,
        statement=statement.strip(),
        evidence_json=_json_dump(list(evidence or [])),
        metric_name=metric_name,
        metric_value=metric_value,
        metric_definition=metric_definition,
        metric_source=metric_source,
        period_start=period_start,
        period_end=period_end,
        research_method=research_method,
        limitations=limitations,
        confidence=confidence,
        origin="analyst",
        created_by=_actor(user, system_context),
    )
    session.add(row)
    session.commit()
    _audit(session, "integrity.audience_create", _actor(user, system_context), f"audience:{row.id}",
           {"kind": kind, "subject_type": subject_type, "confidence": confidence})
    return _audience_row(row)


def list_audience(session: Session, investigation_id: int, user: Any = None, *,
                  kind: Optional[str] = None, limit: int = 200,
                  system_context: bool = False) -> List[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    q = session.query(AudienceAssessment).filter(AudienceAssessment.investigation_id == investigation_id)
    if kind:
        q = q.filter(AudienceAssessment.kind == kind)
    rows = q.order_by(AudienceAssessment.id.desc()).limit(max(1, int(limit))).all()
    return [_audience_row(a) for a in rows]


def observed_distribution_summary(session: Session, investigation_id: int, user: Any = None,
                                  *, system_context: bool = False) -> Dict[str, Any]:
    """Aggregate distribution of in-scope records. Availability only: never exposure or effect."""
    _require_read(user, investigation_id, system_context)
    docs = _visible_scope_docs(session, investigation_id, user, system_context=system_context)
    rows = [
        {
            "platform": d.platform,
            "source": d.source.name if d.source else None,
            "language": _document_language(session, d),
            "published_at": d.publication_timestamp,
        }
        for d in docs
    ]
    summary = audience_rules.observed_distribution(rows)
    summary["intended_audience_signals"] = audience_rules.intended_audience_signals(rows)
    summary["metrics"] = dict(audience_rules.METRICS)
    summary["limitations"] = [
        "Counts describe the documents collected for this investigation, not the population of published content.",
        "Availability is not exposure: appearing on a platform does not show that anyone saw it.",
        "Engagement metrics are not recorded here; if recorded, they are engagement, not belief or behaviour change.",
    ]
    return summary


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


def overview(session: Session, investigation_id: int, user: Any = None, *,
             system_context: bool = False) -> Dict[str, Any]:
    """Case-level coverage and review status. Every number is derived from stored rows."""
    _require_read(user, investigation_id, system_context)
    docs = _visible_scope_docs(session, investigation_id, user, system_context=system_context)
    doc_ids = {d.id for d in docs}
    claims = session.query(Claim).filter(Claim.investigation_id == investigation_id).all()
    frames = session.query(FrameObservation).filter(FrameObservation.investigation_id == investigation_id).all()
    clusters = session.query(ClaimCluster).filter(ClaimCluster.investigation_id == investigation_id).all()
    links = session.query(ProvenanceLink).filter(ProvenanceLink.investigation_id == investigation_id).all()
    hypotheses = session.query(AttributionHypothesis).filter(
        AttributionHypothesis.investigation_id == investigation_id
    ).all()
    audiences = session.query(AudienceAssessment).filter(
        AudienceAssessment.investigation_id == investigation_id
    ).all()
    annotations = session.query(LanguageAnnotation).filter(
        LanguageAnnotation.document_id.in_(sorted(doc_ids) or [-1])
    ).all()

    status_counts = Counter(c.verification_status for c in claims)
    review_counts = Counter(c.review_status for c in claims)
    frame_categories = Counter(f.category for f in frames)
    frame_review = Counter(f.review_status for f in frames)
    attribution_status = Counter(h.status for h in hypotheses)
    return {
        "investigation_id": investigation_id,
        "documents_in_scope": len(docs),
        "documents_with_language_annotation": len(annotations),
        "documents_analyzed": len({c.document_id for c in claims if c.document_id}),
        "claims": len(claims),
        "verifiable_claims": sum(1 for c in claims if c.statement_type not in verification.NON_FACTUAL_TYPES),
        "claims_by_status": dict(status_counts.most_common()),
        "claims_by_review_status": dict(review_counts.most_common()),
        "frames": len(frames),
        "frames_by_category": dict(frame_categories.most_common()),
        "frames_by_review_status": dict(frame_review.most_common()),
        "claim_clusters": len(clusters),
        "claim_clusters_accepted": sum(1 for c in clusters if c.review_status == "accepted"),
        "provenance_links": len(links),
        "attribution_hypotheses": len(hypotheses),
        "attribution_by_status": dict(attribution_status.most_common()),
        "audience_assessments": len(audiences),
        "audience_by_kind": dict(Counter(a.kind for a in audiences).most_common()),
        "methods": {
            "extraction": f"{EXTRACT_METHOD} {EXTRACT_VERSION}",
            "language": LANGUAGE_VERSION,
            "statement_typing": "stmt-v1",
            "framing": f"{framing.METHOD} {framing.METHOD_VERSION}",
            "crosslingual": crosslingual.METHOD_VERSION,
            "verification": verification.METHOD_VERSION,
            "attribution": attribution_rules.METHOD_VERSION,
            "audience": audience_rules.METHOD_VERSION,
        },
        "validation_status": (
            "Deterministic methods with developer-authored evaluation only (docs/integrity_eval). "
            "Claim verification, coordination and attribution are NOT empirically validated on independent real-world data."
        ),
        "review_backlog": {
            "unreviewed_claims": sum(1 for c in claims if c.review_status == "unreviewed"),
            "unreviewed_frames": sum(1 for f in frames if f.review_status == "unreviewed"),
            "unreviewed_clusters": sum(1 for c in clusters if c.review_status == "unreviewed"),
            "unreviewed_attribution": sum(1 for h in hypotheses if h.status == "proposed"),
        },
    }


def list_revisions(session: Session, investigation_id: int, user: Any = None, *,
                   object_type: Optional[str] = None, limit: int = 200,
                   system_context: bool = False) -> List[Dict[str, Any]]:
    _require_read(user, investigation_id, system_context)
    q = session.query(AnalysisRevision).filter(AnalysisRevision.investigation_id == investigation_id)
    if object_type:
        q = q.filter(AnalysisRevision.object_type == object_type)
    rows = q.order_by(AnalysisRevision.id.desc()).limit(max(1, int(limit))).all()
    return [
        {
            "id": r.id,
            "object_type": r.object_type,
            "object_id": r.object_id,
            "version": r.version,
            "changes": _json(r.changes_json, {}),
            "reason": r.reason,
            "actor": r.actor,
            "created_at": _iso(r.created_at),
        }
        for r in rows
    ]


__all__ = [
    "DEFAULT_DOC_LIMIT",
    "CLAIM_CLUSTER_THRESHOLD",
    "ORIGIN_STATUSES",
    "FRAME_REVIEW_STATUSES",
    "CLUSTER_REVIEW_STATUSES",
    "ATTRIBUTION_STATUSES",
    "annotate_language",
    "correct_language",
    "language_distribution",
    "analyze_document",
    "analyze_investigation",
    "list_claims",
    "get_claim",
    "link_claim_evidence",
    "review_claim",
    "suggest_evidence_candidates",
    "list_frames",
    "review_frame",
    "taxonomy",
    "repetition_report",
    "build_claim_clusters",
    "list_clusters",
    "review_cluster",
    "promote_cluster_to_narrative",
    "build_provenance_links",
    "list_provenance",
    "compute_origin",
    "record_origin_research",
    "get_origin",
    "create_attribution_hypothesis",
    "add_attribution_evidence",
    "reassess_attribution",
    "review_attribution",
    "list_attribution",
    "attribution_relationship_types",
    "create_audience_assessment",
    "list_audience",
    "observed_distribution_summary",
    "overview",
    "list_revisions",
]
