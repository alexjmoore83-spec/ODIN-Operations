"""Request schemas for the information-integrity REST API (``/api/integrity``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class AnalyzeDocumentRequest(BaseModel):
    include_frames: bool = True
    checkworthiness_threshold: float = Field(default=0.2, ge=0.0, le=1.0)
    max_claims: int = Field(default=200, ge=1, le=1000)


class AnalyzeInvestigationRequest(BaseModel):
    limit: int = Field(default=200, ge=1, le=2000)
    only_unanalyzed: bool = False
    include_frames: bool = True
    cluster: bool = True


class ClaimEvidenceRequest(BaseModel):
    relation: str = Field(description="supports | contradicts | context | mentions")
    document_id: Optional[int] = None
    evidence_token: Optional[str] = None
    external_reference: Optional[str] = None
    independence_key: Optional[str] = None
    note: Optional[str] = None


class ClaimReviewRequest(BaseModel):
    verification_status: str
    confidence: str = "insufficient"
    rationale: str = ""


class FrameReviewRequest(BaseModel):
    review_status: str
    note: Optional[str] = None


class ClusterReviewRequest(BaseModel):
    review_status: str
    note: Optional[str] = None


class ClusterPromoteRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None


class ProvenanceBuildRequest(BaseModel):
    max_docs: int = Field(default=300, ge=2, le=2000)
    min_sources: int = Field(default=2, ge=2, le=20)
    include_translation: bool = True


class OriginComputeRequest(BaseModel):
    subject_type: str = Field(description="claim | cluster")
    subject_id: int


class OriginResearchRequest(BaseModel):
    subject_type: str
    subject_id: int
    earliest_known_reference: Optional[str] = None
    earliest_known_at: Optional[datetime] = None
    original_publisher: Optional[str] = None
    status: Optional[str] = None
    basis: Optional[str] = None


class AttributionEvidenceItem(BaseModel):
    category: str
    stance: str
    description: str
    evidence_token: Optional[str] = None
    document_id: Optional[int] = None
    external_reference: Optional[str] = None
    independence_key: Optional[str] = None


class AttributionCreateRequest(BaseModel):
    subject: str
    actor: str
    relationship_type: str
    statement: str
    evidence: List[AttributionEvidenceItem] = Field(default_factory=list)
    methodology: Optional[str] = None
    unproven_links: Optional[str] = None
    alternative_explanations: Optional[str] = None
    confidence: Optional[str] = None


class AttributionEvidenceRequest(BaseModel):
    category: str
    stance: str
    description: str
    evidence_token: Optional[str] = None
    document_id: Optional[int] = None
    external_reference: Optional[str] = None
    independence_key: Optional[str] = None


class AttributionReviewRequest(BaseModel):
    status: str
    confidence: Optional[str] = None
    rationale: Optional[str] = None
    alternative_explanations: Optional[str] = None
    unproven_links: Optional[str] = None


class AudienceCreateRequest(BaseModel):
    kind: str
    subject_type: str
    statement: str
    subject_id: Optional[int] = None
    confidence: str = "insufficient"
    metric_name: Optional[str] = None
    metric_value: Optional[float] = None
    metric_definition: Optional[str] = None
    metric_source: Optional[str] = None
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    research_method: Optional[str] = None
    limitations: Optional[str] = None
    evidence: List[Any] = Field(default_factory=list)


class LanguageCorrectionRequest(BaseModel):
    language: str
    note: Optional[str] = None


class PayloadEnvelope(BaseModel):
    """Generic acknowledgement envelope (kept explicit so clients can rely on a stable shape)."""

    ok: bool = True
    data: Dict[str, Any] = Field(default_factory=dict)
