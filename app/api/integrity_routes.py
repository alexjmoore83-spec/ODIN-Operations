"""
REST API for evidence-linked information-integrity analysis.

Mounted at ``/api/integrity`` by ``app.api_app``. Every route requires a bearer session
(``require_api_user``) and is additionally gated by ``app.investigations.access`` at the service
boundary. Investigation-scoped items are addressed with an ``investigation_id`` query parameter.

Responses are DERIVED ANALYTICAL RECORDS. Automated suggestions are labelled ``origin='automated'``
and ``review_status='unreviewed'``; they are never presented as analyst-verified or as established fact.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.integrity_schemas import (
    AnalyzeDocumentRequest,
    AnalyzeInvestigationRequest,
    AttributionCreateRequest,
    AttributionEvidenceRequest,
    AttributionReviewRequest,
    AudienceCreateRequest,
    ClaimEvidenceRequest,
    ClaimReviewRequest,
    ClusterPromoteRequest,
    ClusterReviewRequest,
    FrameReviewRequest,
    LanguageCorrectionRequest,
    OriginComputeRequest,
    OriginResearchRequest,
    ProvenanceBuildRequest,
)
from app.api.security import require_api_user
from app.auth.models import User
from app.database.models import Investigation
from app.database.session import get_db
from app.integrity import service
from app.investigations.access import InvestigationAccessDenied, require_case_action, require_investigation_access

router = APIRouter()

ACCESS_DENIED = "Access denied for the requested investigation."
NOT_FOUND = "Not found."


def _read(user: User, investigation_id: int) -> None:
    try:
        require_investigation_access(user, investigation_id)
    except InvestigationAccessDenied:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED)


def _write(user: User, investigation_id: int, action: str) -> None:
    try:
        require_case_action(user, investigation_id, action)
    except InvestigationAccessDenied:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED)


def _existing(db: Session, investigation_id: int) -> None:
    if db.query(Investigation.id).filter(Investigation.id == investigation_id).first() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investigation not found.")


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except InvestigationAccessDenied:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _case(db: Session, user: User, investigation_id: int) -> None:
    _read(user, investigation_id)
    _existing(db, investigation_id)


# ---------------------------------------------------------------------------
# Coverage / batch analysis
# ---------------------------------------------------------------------------


@router.get("/investigations/{investigation_id}/overview")
def integrity_overview(investigation_id: int, user: User = Depends(require_api_user),
                       db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    return _call(service.overview, db, investigation_id, user)


@router.post("/investigations/{investigation_id}/analyze")
def analyze_investigation(investigation_id: int, body: AnalyzeInvestigationRequest,
                          user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "run integrity analysis")
    return _call(service.analyze_investigation, db, investigation_id, user,
                 limit=body.limit, only_unanalyzed=body.only_unanalyzed,
                 include_frames=body.include_frames, cluster=body.cluster)


@router.post("/investigations/{investigation_id}/documents/{document_id}/analyze")
def analyze_document(investigation_id: int, document_id: int, body: AnalyzeDocumentRequest,
                     user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "analyze a document")
    return _call(service.analyze_document, db, investigation_id, document_id, user,
                 include_frames=body.include_frames,
                 checkworthiness_threshold=body.checkworthiness_threshold,
                 max_claims=body.max_claims)


# ---------------------------------------------------------------------------
# Language
# ---------------------------------------------------------------------------


@router.get("/investigations/{investigation_id}/languages")
def language_distribution(investigation_id: int, user: User = Depends(require_api_user),
                          db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    return _call(service.language_distribution, db, investigation_id, user)


@router.post("/investigations/{investigation_id}/documents/{document_id}/language")
def annotate_language(investigation_id: int, document_id: int, user: User = Depends(require_api_user),
                      db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "annotate document language")
    return _call(service.annotate_language, db, investigation_id, document_id, user)


@router.post("/investigations/{investigation_id}/documents/{document_id}/language/correct")
def correct_language(investigation_id: int, document_id: int, body: LanguageCorrectionRequest,
                     user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "correct a language label")
    return _call(service.correct_language, db, investigation_id, document_id, body.language, user, body.note)


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------


@router.get("/investigations/{investigation_id}/claims")
def list_claims(investigation_id: int, verification_status: Optional[str] = None,
                statement_type: Optional[str] = None, language: Optional[str] = None,
                document_id: Optional[int] = None, review_status: Optional[str] = None,
                verifiable_only: bool = False, limit: int = Query(default=500, ge=1, le=2000),
                user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.list_claims, db, investigation_id, user, status=verification_status,
                 statement_type=statement_type, language=language, document_id=document_id,
                 review_status=review_status, verifiable_only=verifiable_only, limit=limit)


@router.get("/claims/{claim_id}")
def get_claim(claim_id: int, investigation_id: int = Query(...), user: User = Depends(require_api_user),
              db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    claim = _call(service.get_claim, db, investigation_id, claim_id, user)
    if claim is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return claim


@router.get("/claims/{claim_id}/evidence-candidates")
def evidence_candidates(claim_id: int, investigation_id: int = Query(...), limit: int = Query(default=10, ge=1, le=50),
                        user: User = Depends(require_api_user),
                        db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.suggest_evidence_candidates, db, investigation_id, claim_id, user, limit=limit)


@router.post("/claims/{claim_id}/evidence")
def link_claim_evidence(claim_id: int, body: ClaimEvidenceRequest, investigation_id: int = Query(...),
                        user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "link evidence to a claim")
    return _call(service.link_claim_evidence, db, investigation_id, claim_id, user,
                 relation=body.relation, document_id=body.document_id, evidence_token=body.evidence_token,
                 external_reference=body.external_reference, independence_key=body.independence_key,
                 note=body.note)


@router.post("/claims/{claim_id}/review")
def review_claim(claim_id: int, body: ClaimReviewRequest, investigation_id: int = Query(...),
                 user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "review a claim")
    return _call(service.review_claim, db, investigation_id, claim_id, user,
                 verification_status=body.verification_status, confidence=body.confidence,
                 rationale=body.rationale)


# ---------------------------------------------------------------------------
# Framing
# ---------------------------------------------------------------------------


@router.get("/framing/taxonomy")
def framing_taxonomy(user: User = Depends(require_api_user)) -> List[Dict[str, Any]]:
    return service.taxonomy()


@router.get("/investigations/{investigation_id}/frames")
def list_frames(investigation_id: int, category: Optional[str] = None, document_id: Optional[int] = None,
                review_status: Optional[str] = None, language: Optional[str] = None,
                limit: int = Query(default=500, ge=1, le=2000), user: User = Depends(require_api_user),
                db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.list_frames, db, investigation_id, user, category=category, document_id=document_id,
                 review_status=review_status, language=language, limit=limit)


@router.post("/frames/{frame_id}/review")
def review_frame(frame_id: int, body: FrameReviewRequest, investigation_id: int = Query(...),
                 user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "review a framing observation")
    return _call(service.review_frame, db, investigation_id, frame_id, user,
                 review_status=body.review_status, note=body.note)


@router.get("/investigations/{investigation_id}/repetition")
def repetition(investigation_id: int, min_sources: int = Query(default=3, ge=2, le=20),
               user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.repetition_report, db, investigation_id, user, min_sources=min_sources)


# ---------------------------------------------------------------------------
# Cross-language claim clusters
# ---------------------------------------------------------------------------


@router.post("/investigations/{investigation_id}/clusters/build")
def build_clusters(investigation_id: int, user: User = Depends(require_api_user),
                   db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "build cross-language claim clusters")
    return _call(service.build_claim_clusters, db, investigation_id, user)


@router.get("/investigations/{investigation_id}/clusters")
def list_clusters(investigation_id: int, review_status: Optional[str] = None,
                  limit: int = Query(default=200, ge=1, le=1000), user: User = Depends(require_api_user),
                  db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.list_clusters, db, investigation_id, user, review_status=review_status, limit=limit)


@router.post("/clusters/{cluster_id}/review")
def review_cluster(cluster_id: int, body: ClusterReviewRequest, investigation_id: int = Query(...),
                   user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "review a claim cluster")
    return _call(service.review_cluster, db, investigation_id, cluster_id, user,
                 review_status=body.review_status, note=body.note)


@router.post("/clusters/{cluster_id}/promote")
def promote_cluster(cluster_id: int, body: ClusterPromoteRequest, investigation_id: int = Query(...),
                    user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "promote a claim cluster to a narrative")
    return _call(service.promote_cluster_to_narrative, db, investigation_id, cluster_id, user,
                 name=body.name, description=body.description)


# ---------------------------------------------------------------------------
# Provenance / origin
# ---------------------------------------------------------------------------


@router.post("/investigations/{investigation_id}/provenance/build")
def build_provenance(investigation_id: int, body: ProvenanceBuildRequest,
                     user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "build provenance relationships")
    return _call(service.build_provenance_links, db, investigation_id, user, max_docs=body.max_docs,
                 min_sources=body.min_sources, include_translation=body.include_translation)


@router.get("/investigations/{investigation_id}/provenance")
def list_provenance(investigation_id: int, relation: Optional[str] = None,
                    limit: int = Query(default=500, ge=1, le=2000), user: User = Depends(require_api_user),
                    db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.list_provenance, db, investigation_id, user, relation=relation, limit=limit)


@router.post("/origin/compute")
def compute_origin(body: OriginComputeRequest, investigation_id: int = Query(...),
                   user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "assess provenance origin")
    return _call(service.compute_origin, db, investigation_id, body.subject_type, body.subject_id, user)


@router.get("/origin")
def get_origin(subject_type: str, subject_id: int, investigation_id: int = Query(...),
               user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    origin = _call(service.get_origin, db, investigation_id, subject_type, subject_id, user)
    if origin is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return origin


@router.post("/origin/research")
def record_origin_research(body: OriginResearchRequest, investigation_id: int = Query(...),
                           user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "record provenance research")
    return _call(service.record_origin_research, db, investigation_id, body.subject_type, body.subject_id, user,
                 earliest_known_reference=body.earliest_known_reference, earliest_known_at=body.earliest_known_at,
                 original_publisher=body.original_publisher, status=body.status, basis=body.basis)


# ---------------------------------------------------------------------------
# Attribution
# ---------------------------------------------------------------------------


@router.get("/attribution/relationship-types")
def attribution_types(user: User = Depends(require_api_user)) -> Dict[str, Any]:
    return service.attribution_relationship_types()


@router.get("/investigations/{investigation_id}/attribution")
def list_attribution(investigation_id: int, hypothesis_status: Optional[str] = None,
                     limit: int = Query(default=200, ge=1, le=1000), user: User = Depends(require_api_user),
                     db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.list_attribution, db, investigation_id, user, status=hypothesis_status, limit=limit)


@router.post("/investigations/{investigation_id}/attribution")
def create_attribution(investigation_id: int, body: AttributionCreateRequest,
                       user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "create an attribution hypothesis")
    return _call(service.create_attribution_hypothesis, db, investigation_id, user,
                 subject=body.subject, actor=body.actor, relationship_type=body.relationship_type,
                 statement=body.statement, evidence=[e.model_dump() for e in body.evidence],
                 methodology=body.methodology, unproven_links=body.unproven_links,
                 alternative_explanations=body.alternative_explanations, confidence=body.confidence)


@router.post("/attribution/{hypothesis_id}/evidence")
def add_attribution_evidence(hypothesis_id: int, body: AttributionEvidenceRequest,
                             investigation_id: int = Query(...), user: User = Depends(require_api_user),
                             db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "add attribution evidence")
    return _call(service.add_attribution_evidence, db, investigation_id, hypothesis_id, user, body.model_dump())


@router.post("/attribution/{hypothesis_id}/reassess")
def reassess_attribution(hypothesis_id: int, investigation_id: int = Query(...),
                         user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "reassess an attribution hypothesis")
    return _call(service.reassess_attribution, db, investigation_id, hypothesis_id, user)


@router.post("/attribution/{hypothesis_id}/review")
def review_attribution(hypothesis_id: int, body: AttributionReviewRequest,
                       investigation_id: int = Query(...), user: User = Depends(require_api_user),
                       db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "review an attribution hypothesis")
    return _call(service.review_attribution, db, investigation_id, hypothesis_id, user,
                 status=body.status, confidence=body.confidence, rationale=body.rationale,
                 alternative_explanations=body.alternative_explanations, unproven_links=body.unproven_links)


# ---------------------------------------------------------------------------
# Audience (aggregate only)
# ---------------------------------------------------------------------------


@router.get("/investigations/{investigation_id}/audience/distribution")
def observed_distribution(investigation_id: int, user: User = Depends(require_api_user),
                          db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    return _call(service.observed_distribution_summary, db, investigation_id, user)


@router.get("/investigations/{investigation_id}/audience")
def list_audience(investigation_id: int, kind: Optional[str] = None,
                  limit: int = Query(default=200, ge=1, le=1000), user: User = Depends(require_api_user),
                  db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.list_audience, db, investigation_id, user, kind=kind, limit=limit)


@router.post("/investigations/{investigation_id}/audience")
def create_audience(investigation_id: int, body: AudienceCreateRequest,
                    user: User = Depends(require_api_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _case(db, user, investigation_id)
    _write(user, investigation_id, "record an audience assessment")
    if body.subject_type in ("person", "user", "individual"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Audience analysis is aggregate only; individuals are not valid subjects.")
    return _call(service.create_audience_assessment, db, investigation_id, user,
                 kind=body.kind, subject_type=body.subject_type, statement=body.statement,
                 subject_id=body.subject_id, confidence=body.confidence, metric_name=body.metric_name,
                 metric_value=body.metric_value, metric_definition=body.metric_definition,
                 metric_source=body.metric_source, period_start=body.period_start,
                 period_end=body.period_end, research_method=body.research_method,
                 limitations=body.limitations, evidence=body.evidence)


# ---------------------------------------------------------------------------
# Revision history
# ---------------------------------------------------------------------------


@router.get("/investigations/{investigation_id}/revisions")
def list_revisions(investigation_id: int, object_type: Optional[str] = None,
                   limit: int = Query(default=200, ge=1, le=1000), user: User = Depends(require_api_user),
                   db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    _case(db, user, investigation_id)
    return _call(service.list_revisions, db, investigation_id, user, object_type=object_type, limit=limit)
