"""
SQLAlchemy Relational Data Models for ODIN Operations.
Implements the 12 core entities specified in the architecture.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import json

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    Index,
    Table,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Source(Base):
    __tablename__ = "sources"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False, index=True)
    platform = Column(String(64), nullable=False, index=True)
    url = Column(String(1024), nullable=True)
    source_type = Column(String(64), nullable=False, default="public_web")
    collection_timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    publication_timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    language = Column(String(16), default="en")
    reliability_note = Column(Text, nullable=True)
    extra_metadata = Column("metadata", Text, default="{}")  # JSON encoded string

    documents = relationship("Document", back_populates="source", cascade="all, delete-orphan")
    evidence_items = relationship("Evidence", back_populates="source")
    document_appearances = relationship("DocumentAppearance", back_populates="source")

    def get_metadata(self) -> Dict[str, Any]:
        try:
            return json.loads(self.extra_metadata or "{}")
        except Exception:
            return {}

    def set_metadata(self, data: Dict[str, Any]) -> None:
        self.extra_metadata = json.dumps(data)


class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_id = Column(Integer, ForeignKey("sources.id", ondelete="SET NULL"), nullable=True)
    title = Column(String(512), nullable=True)
    text = Column(Text, nullable=False)
    author = Column(String(255), nullable=False, index=True, default="unknown")
    platform = Column(String(64), nullable=False, index=True)
    url = Column(String(1024), nullable=True)
    publication_timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    collection_timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    language = Column(String(16), default="en")
    content_hash = Column(String(64), unique=True, nullable=False, index=True)

    source = relationship("Source", back_populates="documents")

    @property
    def declared_source_type(self):
        """The Source's declared type (e.g. 'news'), or None when unknown. Used by the coordination detector."""
        src = self.source
        return (src.source_type or None) if src is not None else None
    entity_mentions = relationship("EntityMention", back_populates="document", cascade="all, delete-orphan")
    narrative_associations = relationship("NarrativeDocument", back_populates="document", cascade="all, delete-orphan")
    evidence_records = relationship("Evidence", back_populates="document")
    appearances = relationship("DocumentAppearance", back_populates="document", cascade="all, delete-orphan")
    translations = relationship("DocumentTranslation", back_populates="document", cascade="all, delete-orphan")

    def get_appearances_summary(self) -> Dict[str, Any]:
        app_list = list(self.appearances) if self.appearances else []
        total = len(app_list) or 1
        platforms = sorted(list({a.platform for a in app_list})) if app_list else [self.platform]
        sources = sorted(list({a.source.name if a.source else a.platform for a in app_list})) if app_list else ([self.source.name] if self.source else [self.platform])
        return {
            "document_id": self.id,
            "appearance_count": total,
            "unique_platforms": platforms,
            "unique_sources": sources,
            "originating_platform": self.platform,
            "originating_timestamp": self.publication_timestamp.isoformat() if self.publication_timestamp else None,
        }

    def get_translation(self, target_language: str = "en") -> Optional["DocumentTranslation"]:
        if not self.translations:
            return None
        for t in self.translations:
            if t.target_language == target_language:
                return t
        return None


class DocumentAppearance(Base):
    """
    Individual publisher or platform appearance of a canonical Document.
    Decouples Content Identity (canonical text hash) from Source Appearance
    (republished wire releases, multi-channel syndication, copy-paste propagation)
    without altering existing Document IDs or Evidence foreign keys.
    """
    __tablename__ = "document_appearances"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    source_id = Column(Integer, ForeignKey("sources.id", ondelete="SET NULL"), nullable=True, index=True)
    url = Column(String(1024), nullable=True, index=True)
    author = Column(String(255), nullable=False, index=True, default="unknown")
    platform = Column(String(64), nullable=False, index=True)
    headline = Column(String(512), nullable=True)
    publication_timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    collection_timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    raw_metadata = Column("metadata", Text, default="{}")  # JSON encoded string

    document = relationship("Document", back_populates="appearances")
    source = relationship("Source", back_populates="document_appearances")

    __table_args__ = (
        Index("ix_doc_appearances_doc_source", "document_id", "source_id"),
    )

    def get_metadata(self) -> Dict[str, Any]:
        try:
            return json.loads(self.raw_metadata or "{}")
        except Exception:
            return {}

    def set_metadata(self, data: Dict[str, Any]) -> None:
        self.raw_metadata = json.dumps(data)


class Entity(Base):
    __tablename__ = "entities"

    id = Column(Integer, primary_key=True, autoincrement=True)
    entity_type = Column(String(64), nullable=False, index=True)  # PERSON, ORG, GPE, HASHTAG, ACCOUNT, DOMAIN
    canonical_name = Column(String(255), nullable=False, index=True)
    aliases_json = Column(Text, default="[]")
    extra_metadata = Column("metadata", Text, default="{}")

    mentions = relationship("EntityMention", back_populates="entity", cascade="all, delete-orphan")
    outgoing_relationships = relationship(
        "Relationship", foreign_keys="Relationship.source_entity_id", back_populates="source_entity"
    )
    incoming_relationships = relationship(
        "Relationship", foreign_keys="Relationship.target_entity_id", back_populates="target_entity"
    )
    network_nodes = relationship("NetworkNode", back_populates="entity")

    def get_aliases(self) -> List[str]:
        try:
            return json.loads(self.aliases_json or "[]")
        except Exception:
            return []

    def set_aliases(self, aliases: List[str]) -> None:
        self.aliases_json = json.dumps(aliases)


class EntityMention(Base):
    __tablename__ = "entity_mentions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False, index=True)
    start_position = Column(Integer, default=0)
    end_position = Column(Integer, default=0)
    confidence = Column(Float, default=1.0)

    document = relationship("Document", back_populates="entity_mentions")
    entity = relationship("Entity", back_populates="mentions")


class Narrative(Base):
    __tablename__ = "narratives"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False, index=True)
    description = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    status = Column(String(32), default="ACTIVE", index=True)  # ACTIVE, DORMANT, MONITORING
    confidence = Column(Float, default=0.85)

    document_associations = relationship(
        "NarrativeDocument", back_populates="narrative", cascade="all, delete-orphan"
    )


class NarrativeDocument(Base):
    __tablename__ = "narrative_documents"

    narrative_id = Column(Integer, ForeignKey("narratives.id", ondelete="CASCADE"), primary_key=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    similarity_score = Column(Float, default=1.0)

    narrative = relationship("Narrative", back_populates="document_associations")
    document = relationship("Document", back_populates="narrative_associations")


class Relationship(Base):
    __tablename__ = "relationships"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False, index=True)
    target_entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False, index=True)
    relationship_type = Column(String(64), nullable=False, index=True)  # mentions, replies, reposts, co_occurs
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    confidence = Column(Float, default=1.0)

    source_entity = relationship("Entity", foreign_keys=[source_entity_id], back_populates="outgoing_relationships")
    target_entity = relationship("Entity", foreign_keys=[target_entity_id], back_populates="incoming_relationships")


class NetworkNode(Base):
    __tablename__ = "network_nodes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    entity_id = Column(Integer, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False, index=True)
    network_id = Column(String(64), default="default", index=True)

    entity = relationship("Entity", back_populates="network_nodes")


class NetworkEdge(Base):
    __tablename__ = "network_edges"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_node = Column(Integer, nullable=False, index=True)
    target_node = Column(Integer, nullable=False, index=True)
    relationship = Column(String(64), nullable=False)
    weight = Column(Float, default=1.0)
    timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Investigation(Base):
    __tablename__ = "investigations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(255), nullable=False)
    research_question = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    status = Column(String(32), default="OPEN", index=True)  # OPEN, IN_PROGRESS, CONCLUDED

    evidence_items = relationship("Evidence", back_populates="investigation", cascade="all, delete-orphan")
    findings = relationship("AnalyticFinding", back_populates="investigation", cascade="all, delete-orphan")
    hypotheses = relationship("Hypothesis", back_populates="investigation", cascade="all, delete-orphan")
    collection_jobs = relationship("CollectionJob", back_populates="investigation", cascade="all, delete-orphan")
    watchlists = relationship("Watchlist", back_populates="investigation", cascade="all, delete-orphan")
    detections = relationship("Detection", back_populates="investigation", cascade="all, delete-orphan")


class Evidence(Base):
    __tablename__ = "evidence"

    id = Column(Integer, primary_key=True, autoincrement=True)
    evidence_id = Column(String(32), unique=True, nullable=False, index=True)  # e.g. EVID-000143
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="SET NULL"), nullable=True)
    source_id = Column(Integer, ForeignKey("sources.id", ondelete="SET NULL"), nullable=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    excerpt = Column(Text, nullable=False)
    evidence_type = Column(String(64), default="text_excerpt")  # text_excerpt, metadata, network_metric, etc.
    collected_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    analyst_notes = Column(Text, nullable=True)

    investigation = relationship("Investigation", back_populates="evidence_items")
    source = relationship("Source", back_populates="evidence_items")
    document = relationship("Document", back_populates="evidence_records")

    @classmethod
    def format_evidence_id(cls, pk: int) -> str:
        return f"EVID-{pk:06d}"


class AnalyticFinding(Base):
    __tablename__ = "analytic_findings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False)
    finding = Column(Text, nullable=False)
    evidence_ids_json = Column(Text, default="[]")  # e.g. ["EVID-000143", "EVID-000147"]
    confidence = Column(String(32), default="Moderate")  # Low, Moderate, High
    methodology = Column(Text, nullable=True)
    analyst_validated = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    investigation = relationship("Investigation", back_populates="findings")

    def get_evidence_ids(self) -> List[str]:
        try:
            return json.loads(self.evidence_ids_json or "[]")
        except Exception:
            return []

    def set_evidence_ids(self, ids: List[str]) -> None:
        self.evidence_ids_json = json.dumps(ids)


class Hypothesis(Base):
    __tablename__ = "hypotheses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(
        Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=False)
    status = Column(String(32), default="ACTIVE", index=True)  # ACTIVE, ACCEPTED, REFUTED, INCONCLUSIVE
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    investigation = relationship("Investigation", back_populates="hypotheses")
    evaluations = relationship(
        "EvidenceHypothesisEvaluation", back_populates="hypothesis", cascade="all, delete-orphan"
    )


class EvidenceHypothesisEvaluation(Base):
    __tablename__ = "evidence_hypothesis_evaluations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    hypothesis_id = Column(
        Integer, ForeignKey("hypotheses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    evidence_id = Column(
        String(32), ForeignKey("evidence.evidence_id", ondelete="CASCADE"), nullable=False, index=True
    )
    assessment = Column(
        String(32), nullable=False
    )  # CONSISTENT, INCONSISTENT, NEUTRAL, NOT_ESTABLISHED
    diagnostic_weight = Column(Float, default=1.0, nullable=False)
    analyst_note = Column(Text, nullable=True)
    is_ai_suggested = Column(Boolean, default=False, nullable=False)
    analyst_validated = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    hypothesis = relationship("Hypothesis", back_populates="evaluations")
    evidence = relationship(
        "Evidence",
        foreign_keys=[evidence_id],
        primaryjoin="EvidenceHypothesisEvaluation.evidence_id==Evidence.evidence_id",
    )

    __table_args__ = (
        UniqueConstraint("hypothesis_id", "evidence_id", name="uq_hyp_ev_eval"),
        Index("ix_eval_hyp_assessment", "hypothesis_id", "assessment"),
    )


class CollectionJob(Base):
    """
    Autonomous collection job defining target queries, active providers,
    schedule parameters, and optional investigation scoping.
    """
    __tablename__ = "collection_jobs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False, index=True)
    investigation_id = Column(
        Integer, ForeignKey("investigations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    queries_json = Column(Text, default="[]", nullable=False)
    providers_json = Column(Text, default="[]", nullable=False)
    schedule = Column(String(64), default="manual", nullable=False)  # manual, hourly, daily, custom
    enabled = Column(Boolean, default=False, nullable=False)  # Recurring jobs disabled by default
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    next_run_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(32), default="IDLE", index=True)  # IDLE, RUNNING, COMPLETED, FAILED, DISABLED

    investigation = relationship("Investigation", back_populates="collection_jobs")
    runs = relationship("CollectionRun", back_populates="job", cascade="all, delete-orphan")

    def get_queries(self) -> List[str]:
        try:
            return json.loads(self.queries_json or "[]")
        except Exception:
            return []

    def set_queries(self, queries: List[str]) -> None:
        self.queries_json = json.dumps(queries)

    def get_providers(self) -> List[str]:
        try:
            return json.loads(self.providers_json or "[]")
        except Exception:
            return []

    def set_providers(self, providers: List[str]) -> None:
        self.providers_json = json.dumps(providers)


class CollectionRun(Base):
    """
    Immutable audit record of a single collection execution run across providers.
    Never stores API keys, credentials, or secret tokens.
    """
    __tablename__ = "collection_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String(64), unique=True, nullable=False, index=True)
    job_id = Column(Integer, ForeignKey("collection_jobs.id", ondelete="CASCADE"), nullable=True, index=True)
    started_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(32), default="RUNNING", index=True)  # RUNNING, SUCCESS, PARTIAL_SUCCESS, FAILED
    providers_attempted_json = Column(Text, default="[]", nullable=False)
    items_discovered = Column(Integer, default=0, nullable=False)
    items_new = Column(Integer, default=0, nullable=False)
    items_duplicate = Column(Integer, default=0, nullable=False)
    items_failed = Column(Integer, default=0, nullable=False)
    errors_json = Column(Text, default="[]", nullable=False)  # Sanitized error summaries
    duration_seconds = Column(Float, default=0.0, nullable=False)

    job = relationship("CollectionJob", back_populates="runs")

    def get_providers_attempted(self) -> List[str]:
        try:
            return json.loads(self.providers_attempted_json or "[]")
        except Exception:
            return []

    def set_providers_attempted(self, provs: List[str]) -> None:
        self.providers_attempted_json = json.dumps(provs)

    def get_errors(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.errors_json or "[]")
            if isinstance(data, list):
                return data
            elif isinstance(data, dict):
                return data.get("errors", [])
            return []
        except Exception:
            return []

    def set_errors(self, errs: List[Dict[str, Any]]) -> None:
        self.errors_json = json.dumps(errs)

    def set_audit_data(self, errors: List[Dict[str, Any]], audit_metadata: Dict[str, Any]) -> None:
        """Store both sanitized error logs and rich auditable collection run metadata."""
        payload = {
            "errors": errors,
            "audit_metadata": audit_metadata,
        }
        self.errors_json = json.dumps(payload)

    def get_audit_metadata(self) -> Dict[str, Any]:
        """Retrieve auditable collection run metadata safely."""
        try:
            data = json.loads(self.errors_json or "[]")
            if isinstance(data, dict):
                return data.get("audit_metadata", {})
            return {}
        except Exception:
            return {}

    @property
    def target_investigation_id(self) -> Optional[int]:
        """Resolve investigation id from associated CollectionJob or audit metadata."""
        if self.job and self.job.investigation_id:
            return self.job.investigation_id
        meta = self.get_audit_metadata()
        return meta.get("investigation_id")

    @property
    def operator(self) -> str:
        """Resolve initiating operator from audit metadata or job name."""
        meta = self.get_audit_metadata()
        return meta.get("initiated_by") or (self.job.name if self.job else "analyst")

    @property
    def limit_reached(self) -> bool:
        """Indicate whether this run reached its configured max_new_documents limit."""
        meta = self.get_audit_metadata()
        return bool(meta.get("limit_reached", False))

    @property
    def max_new_documents(self) -> Optional[int]:
        """Configured ceiling on newly created canonical documents for this run."""
        meta = self.get_audit_metadata()
        return meta.get("max_new_documents")

    @property
    def records_unprocessed_due_to_limit(self) -> int:
        """Count of discovered feed items left unprocessed when the limit was reached."""
        meta = self.get_audit_metadata()
        return int(meta.get("records_unprocessed_due_to_limit", 0))


class Watchlist(Base):
    """
    Persistent analyst-defined monitoring configuration.
    Scopes exact search queries, target providers, domain/entity filters,
    and conservative scheduling to an Investigation or global catalog.
    """
    __tablename__ = "watchlists"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(
        Integer, ForeignKey("investigations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name = Column(String(255), nullable=False, index=True)
    description = Column(Text, default="", nullable=False)
    enabled = Column(Boolean, default=False, nullable=False)  # Conservative default: disabled
    queries_json = Column(Text, default="[]", nullable=False)  # Exact queries
    providers_json = Column(Text, default="[]", nullable=False)
    domains_json = Column(Text, default="[]", nullable=False)
    platforms_json = Column(Text, default="[]", nullable=False)
    entities_json = Column(Text, default="[]", nullable=False)
    narratives_json = Column(Text, default="[]", nullable=False)
    schedule = Column(String(64), default="manual", nullable=False)  # manual, hourly, daily, interval_N
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    next_run_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String(255), default="analyst", nullable=False)
    status = Column(String(32), default="NEVER_RUN", index=True)  # NEVER_RUN, IDLE, RUNNING, SUCCESS, PARTIAL, ERROR, DISABLED

    investigation = relationship("Investigation", back_populates="watchlists")
    runs = relationship("WatchlistRun", back_populates="watchlist", cascade="all, delete-orphan")
    matches = relationship("WatchlistMatch", back_populates="watchlist", cascade="all, delete-orphan")
    detections = relationship("Detection", back_populates="watchlist", cascade="all, delete-orphan")

    def get_queries(self) -> List[str]:
        try:
            return json.loads(self.queries_json or "[]")
        except Exception:
            return []

    def set_queries(self, queries: List[str]) -> None:
        self.queries_json = json.dumps(queries)

    def get_providers(self) -> List[str]:
        try:
            return json.loads(self.providers_json or "[]")
        except Exception:
            return []

    def set_providers(self, providers: List[str]) -> None:
        self.providers_json = json.dumps(providers)

    def get_domains(self) -> List[str]:
        try:
            return json.loads(self.domains_json or "[]")
        except Exception:
            return []

    def set_domains(self, domains: List[str]) -> None:
        self.domains_json = json.dumps(domains)

    def get_platforms(self) -> List[str]:
        try:
            return json.loads(self.platforms_json or "[]")
        except Exception:
            return []

    def set_platforms(self, platforms: List[str]) -> None:
        self.platforms_json = json.dumps(platforms)

    def get_entities(self) -> List[str]:
        try:
            return json.loads(self.entities_json or "[]")
        except Exception:
            return []

    def set_entities(self, entities: List[str]) -> None:
        self.entities_json = json.dumps(entities)

    def get_narratives(self) -> List[str]:
        try:
            return json.loads(self.narratives_json or "[]")
        except Exception:
            return []

    def set_narratives(self, narratives: List[str]) -> None:
        self.narratives_json = json.dumps(narratives)


class WatchlistRun(Base):
    """
    Auditable log of a single Watchlist execution.
    Tracks NEW vs PREVIOUSLY_SEEN vs UPDATED item counts without secret leakage.
    """
    __tablename__ = "watchlist_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String(64), unique=True, nullable=False, index=True)
    watchlist_id = Column(Integer, ForeignKey("watchlists.id", ondelete="CASCADE"), nullable=False, index=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="SET NULL"), nullable=True, index=True)
    started_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(32), default="RUNNING", index=True)  # RUNNING, SUCCESS, PARTIAL, ERROR
    providers_attempted_json = Column(Text, default="[]", nullable=False)
    items_discovered = Column(Integer, default=0, nullable=False)
    items_new = Column(Integer, default=0, nullable=False)
    items_seen = Column(Integer, default=0, nullable=False)
    items_updated = Column(Integer, default=0, nullable=False)
    items_failed = Column(Integer, default=0, nullable=False)
    errors_json = Column(Text, default="[]", nullable=False)  # Sanitized error summaries
    duration_seconds = Column(Float, default=0.0, nullable=False)

    watchlist = relationship("Watchlist", back_populates="runs")
    investigation = relationship("Investigation")

    def get_providers_attempted(self) -> List[str]:
        try:
            return json.loads(self.providers_attempted_json or "[]")
        except Exception:
            return []

    def set_providers_attempted(self, provs: List[str]) -> None:
        self.providers_attempted_json = json.dumps(provs)

    def get_errors(self) -> List[Dict[str, Any]]:
        try:
            return json.loads(self.errors_json or "[]")
        except Exception:
            return []

    def set_errors(self, errs: List[Dict[str, Any]]) -> None:
        self.errors_json = json.dumps(errs)


class WatchlistMatch(Base):
    """
    Persistent state linking discovered documents/appearances to a Watchlist.
    Tracks NEW vs PREVIOUSLY_SEEN vs UPDATED state and observed frequencies.
    """
    __tablename__ = "watchlist_matches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    watchlist_id = Column(Integer, ForeignKey("watchlists.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    appearance_id = Column(Integer, ForeignKey("document_appearances.id", ondelete="SET NULL"), nullable=True, index=True)
    external_id = Column(String(512), nullable=True, index=True)
    content_hash = Column(String(64), nullable=False, index=True)
    first_seen_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    seen_count = Column(Integer, default=1, nullable=False)
    match_state = Column(String(32), default="NEW", nullable=False, index=True)  # NEW, PREVIOUSLY_SEEN, UPDATED
    matched_query = Column(String(512), nullable=False)
    matched_provider = Column(String(64), nullable=False)

    watchlist = relationship("Watchlist", back_populates="matches")
    document = relationship("Document")
    appearance = relationship("DocumentAppearance")

    __table_args__ = (
        Index("ix_watchlist_match_unique_seen", "watchlist_id", "content_hash", "appearance_id"),
        Index("ix_watchlist_match_state", "watchlist_id", "match_state"),
    )


class Detection(Base):
    """
    Deterministic change detection signal generated from Watchlist baseline comparisons.
    Strictly COMPUTED: never automatically infers intent, coordination, attribution, or causality.
    """
    __tablename__ = "detections"

    id = Column(Integer, primary_key=True, autoincrement=True)
    watchlist_id = Column(Integer, ForeignKey("watchlists.id", ondelete="CASCADE"), nullable=False, index=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="SET NULL"), nullable=True, index=True)
    detection_type = Column(String(64), nullable=False, index=True)  # VOLUME_SPIKE, NEW_SOURCE, NEW_ENTITY, PLATFORM_SHIFT, NARRATIVE_ACTIVITY, CONTENT_UPDATE
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=False)
    baseline_value = Column(String(255), nullable=False)
    current_value = Column(String(255), nullable=False)
    change_value = Column(String(255), nullable=False)
    change_percent = Column(Float, nullable=True)
    window_start = Column(DateTime(timezone=True), nullable=True)
    window_end = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    status = Column(String(32), default="NEW", nullable=False, index=True)  # NEW, REVIEWED, DISMISSED
    evidence_ids_json = Column(Text, default="[]", nullable=False)
    metadata_json = Column(Text, default="{}", nullable=False)

    watchlist = relationship("Watchlist", back_populates="detections")
    investigation = relationship("Investigation", back_populates="detections")

    def get_evidence_ids(self) -> List[str]:
        try:
            return json.loads(self.evidence_ids_json or "[]")
        except Exception:
            return []

    def set_evidence_ids(self, ids: List[str]) -> None:
        self.evidence_ids_json = json.dumps(ids)

    def get_metadata(self) -> Dict[str, Any]:
        try:
            return json.loads(self.metadata_json or "{}")
        except Exception:
            return {}

    def set_metadata(self, data: Dict[str, Any]) -> None:
        self.metadata_json = json.dumps(data)


class DocumentTranslation(Base):
    """
    Derived / computed machine translation of a canonical Document.
    Original Document.text is authoritative; translations are strictly derived representations.
    Retains full cryptographic provenance (original_text_hash, translated_text_hash).
    """
    __tablename__ = "document_translations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    source_language = Column(String(16), nullable=False, index=True)
    target_language = Column(String(16), nullable=False, default="en", index=True)
    original_text_hash = Column(String(64), nullable=False, index=True)
    translated_text = Column(Text, nullable=True)
    translated_text_hash = Column(String(64), nullable=True)
    translation_provider = Column(String(64), nullable=False, default="mock")
    translation_model = Column(String(128), nullable=True)
    translation_status = Column(String(32), nullable=False, default="TRANSLATED", index=True)  # TRANSLATED, TRANSLATION_UNAVAILABLE, TRANSLATION_FAILED, NOT_REQUIRED
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    document = relationship("Document", back_populates="translations")

    __table_args__ = (
        UniqueConstraint("document_id", "target_language", name="uq_document_translation_doc_target"),
    )


class AuditEvent(Base):
    """
    Append-only, hash-chained audit record (see app/core/audit.py). Rows are written ONLY through ``audit.record``;
    SQLite triggers installed by the migration reject UPDATE and DELETE.
    """
    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    seq = Column(Integer, nullable=False, unique=True, index=True)
    ts = Column(String(40), nullable=False, index=True)
    actor = Column(String(128), nullable=False, index=True)
    action = Column(String(96), nullable=False, index=True)
    target = Column(String(255), nullable=False, default="")
    outcome = Column(String(32), nullable=False, default="ok")
    details = Column(Text, nullable=False, default="{}")
    prev_hash = Column(String(64), nullable=False)
    entry_hash = Column(String(64), nullable=False, unique=True)


# =====================================================================================================================
# Information-integrity analysis (claims, verification, framing, cross-language narratives, provenance, attribution,
# audience). Everything below is DERIVED analysis stored separately from original evidence (documents / evidence rows are
# never rewritten). Every row is case-scoped (investigation_id) and carries method + version + review status.
# Revision history lives in ``analysis_revisions`` (append-only by convention; material changes are also audited).
# =====================================================================================================================

class Claim(Base):
    """A potentially verifiable statement extracted from a document, tied to its exact source passage."""
    __tablename__ = "claims"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    passage_start = Column(Integer, nullable=True)  # offsets into documents.text (original, never normalized)
    passage_end = Column(Integer, nullable=True)
    original_text = Column(Text, nullable=False)  # exact passage text at extraction time
    passage_sha256 = Column(String(64), nullable=False)
    language = Column(String(16), nullable=False, default="und", index=True)
    language_confidence = Column(Float, nullable=True)
    statement_type = Column(String(32), nullable=False, index=True)  # factual_claim, opinion, prediction, ...
    checkworthiness = Column(Float, nullable=False, default=0.0)
    verification_status = Column(String(32), nullable=False, default="requires_review", index=True)
    verification_rationale = Column(Text, nullable=True)
    confidence = Column(String(16), nullable=False, default="insufficient")  # insufficient | low | moderate | high
    origin = Column(String(16), nullable=False, default="automated")  # automated | analyst
    method = Column(String(64), nullable=False)
    method_version = Column(String(32), nullable=False)
    review_status = Column(String(16), nullable=False, default="unreviewed", index=True)
    reviewed_by = Column(String(128), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String(128), nullable=False, default="system")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    version = Column(Integer, nullable=False, default=1)

    evidence_links = relationship("ClaimEvidenceLink", back_populates="claim", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("investigation_id", "document_id", "passage_start", "passage_end", name="uq_claim_passage"),
    )


class ClaimEvidenceLink(Base):
    """Evidence an analyst (or method) linked to a claim, with its relation and independence group."""
    __tablename__ = "claim_evidence_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    claim_id = Column(Integer, ForeignKey("claims.id", ondelete="CASCADE"), nullable=False, index=True)
    evidence_token = Column(String(32), nullable=True, index=True)  # EVID-nnnnnn (registered evidence)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    external_reference = Column(Text, nullable=True)  # e.g. an official primary document not yet ingested (URL + title)
    relation = Column(String(16), nullable=False)  # supports | contradicts | context | mentions
    independence_key = Column(String(128), nullable=True)  # links sharing a key are NOT independent corroboration
    note = Column(Text, nullable=True)
    added_by = Column(String(128), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    claim = relationship("Claim", back_populates="evidence_links")


class FrameObservation(Base):
    """A CANDIDATE persuasive-framing technique observed in a passage (never proof of propaganda, falsity or intent)."""
    __tablename__ = "frame_observations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    category = Column(String(64), nullable=False, index=True)
    passage_start = Column(Integer, nullable=True)
    passage_end = Column(Integer, nullable=True)
    excerpt = Column(Text, nullable=False)
    cues_json = Column(Text, nullable=False, default="[]")
    reason = Column(Text, nullable=False)
    alternatives_json = Column(Text, nullable=False, default="[]")
    requires_context = Column(Boolean, nullable=False, default=False)
    language = Column(String(16), nullable=False, default="und")
    confidence = Column(String(16), nullable=False, default="low")
    method = Column(String(64), nullable=False)
    method_version = Column(String(32), nullable=False)
    review_status = Column(String(16), nullable=False, default="unreviewed", index=True)  # unreviewed|accepted|disputed|rejected
    analyst_note = Column(Text, nullable=True)
    reviewed_by = Column(String(128), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("investigation_id", "document_id", "category", "passage_start", name="uq_frame_obs"),
    )


class ClaimCluster(Base):
    """Cross-language group of claims suggested to express the same claim. A candidate until an analyst accepts it."""
    __tablename__ = "claim_clusters"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(255), nullable=False)  # neutral, generated from shared concepts/names; editable
    description = Column(Text, nullable=True)
    languages_json = Column(Text, nullable=False, default="[]")
    core_concepts_json = Column(Text, nullable=False, default="[]")
    core_names_json = Column(Text, nullable=False, default="[]")
    pairwise_json = Column(Text, nullable=False, default="[]")  # matching evidence for every linked pair
    first_observed_document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    first_observed_at = Column(DateTime(timezone=True), nullable=True)
    narrative_id = Column(Integer, ForeignKey("narratives.id", ondelete="SET NULL"), nullable=True)  # set when promoted
    method = Column(String(64), nullable=False)
    method_version = Column(String(32), nullable=False)
    review_status = Column(String(16), nullable=False, default="unreviewed", index=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    members = relationship("ClaimClusterMember", back_populates="cluster", cascade="all, delete-orphan")


class ClaimClusterMember(Base):
    __tablename__ = "claim_cluster_members"

    cluster_id = Column(Integer, ForeignKey("claim_clusters.id", ondelete="CASCADE"), primary_key=True)
    claim_id = Column(Integer, ForeignKey("claims.id", ondelete="CASCADE"), primary_key=True)

    cluster = relationship("ClaimCluster", back_populates="members")


class ProvenanceLink(Base):
    """Relationship between two documents (republication, translation, quotation, link, near-duplicate, shared source)."""
    __tablename__ = "provenance_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    from_document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    to_document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    relation = Column(String(24), nullable=False)  # republication|translation|quotation|link|near_duplicate|shared_source
    basis = Column(String(12), nullable=False)  # observed | inferred
    direction_basis = Column(String(16), nullable=False, default="unknown")  # explicit | timestamp | unknown
    score = Column(Float, nullable=True)  # similarity heuristic; NOT a probability
    evidence_json = Column(Text, nullable=False, default="{}")
    method = Column(String(64), nullable=False)
    method_version = Column(String(32), nullable=False)
    review_status = Column(String(16), nullable=False, default="unreviewed")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("investigation_id", "from_document_id", "to_document_id", "relation", name="uq_prov_link"),
    )


class OriginAssessment(Base):
    """What is known about where a claim/cluster originated. Earliest OBSERVED is never assumed to be the origin."""
    __tablename__ = "origin_assessments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    subject_type = Column(String(16), nullable=False)  # claim | cluster
    subject_id = Column(Integer, nullable=False)
    earliest_observed_document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    earliest_observed_at = Column(DateTime(timezone=True), nullable=True)
    earliest_known_reference = Column(Text, nullable=True)  # analyst research (URL/citation) beyond the dataset
    earliest_known_at = Column(DateTime(timezone=True), nullable=True)
    original_publisher = Column(String(255), nullable=True)
    status = Column(String(24), nullable=False, default="unresolved")  # unresolved|earliest_observed_only|established|contradictory
    basis = Column(Text, nullable=True)
    updated_by = Column(String(128), nullable=False, default="system")
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("investigation_id", "subject_type", "subject_id", name="uq_origin_subject"),
    )


class AttributionHypothesis(Base):
    """A specific, typed attribution claim (e.g. FUNDING by X) with evidence for/against and an explicit confidence."""
    __tablename__ = "attribution_hypotheses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    subject = Column(String(512), nullable=False)  # the account/site/outlet/activity being assessed
    actor = Column(String(255), nullable=False)  # the organization/state/other actor hypothesised
    relationship_type = Column(String(32), nullable=False)  # see app/integrity/attribution.py RELATIONSHIP_TYPES
    statement = Column(Text, nullable=False)
    confidence = Column(String(16), nullable=False, default="insufficient")
    status = Column(String(16), nullable=False, default="proposed")  # proposed|accepted|modified|disputed|rejected
    methodology = Column(Text, nullable=True)
    unproven_links = Column(Text, nullable=True)
    alternative_explanations = Column(Text, nullable=True)
    assessment_json = Column(Text, nullable=False, default="{}")  # computed evidence assessment (rules), never a verdict
    created_by = Column(String(128), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    version = Column(Integer, nullable=False, default=1)

    evidence = relationship("AttributionEvidence", back_populates="hypothesis", cascade="all, delete-orphan")


class AttributionEvidence(Base):
    __tablename__ = "attribution_evidence"

    id = Column(Integer, primary_key=True, autoincrement=True)
    hypothesis_id = Column(Integer, ForeignKey("attribution_hypotheses.id", ondelete="CASCADE"), nullable=False, index=True)
    category = Column(String(24), nullable=False)  # technical|behavioral|content|contextual|organizational|documentary|financial
    stance = Column(String(12), nullable=False)  # supports | contradicts
    evidence_token = Column(String(32), nullable=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    external_reference = Column(Text, nullable=True)
    independence_key = Column(String(128), nullable=True)
    description = Column(Text, nullable=False)
    added_by = Column(String(128), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    hypothesis = relationship("AttributionHypothesis", back_populates="evidence")


class AudienceAssessment(Base):
    """AGGREGATE audience analysis. Kinds are never interchangeable; individuals are never profiled."""
    __tablename__ = "audience_assessments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    subject_type = Column(String(16), nullable=False)  # cluster | claim | narrative | document | source
    subject_id = Column(Integer, nullable=True)
    kind = Column(String(24), nullable=False, index=True)  # intended_audience|observed_distribution|measured_exposure|demonstrated_effect
    statement = Column(Text, nullable=False)
    evidence_json = Column(Text, nullable=False, default="[]")
    metric_name = Column(String(32), nullable=True)  # followers|impressions|views|shares|likes|comments|reach_estimate
    metric_value = Column(Float, nullable=True)
    metric_definition = Column(Text, nullable=True)
    metric_source = Column(Text, nullable=True)
    period_start = Column(DateTime(timezone=True), nullable=True)
    period_end = Column(DateTime(timezone=True), nullable=True)
    research_method = Column(Text, nullable=True)  # required for demonstrated_effect above "insufficient"
    limitations = Column(Text, nullable=True)
    confidence = Column(String(16), nullable=False, default="insufficient")
    origin = Column(String(16), nullable=False, default="analyst")  # automated | analyst
    created_by = Column(String(128), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class LanguageAnnotation(Base):
    """Detected language profile of a document (and any analyst correction). The document row is not modified."""
    __tablename__ = "language_annotations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    detected_language = Column(String(16), nullable=False)
    detected_confidence = Column(Float, nullable=False, default=0.0)
    is_multilingual = Column(Boolean, nullable=False, default=False)
    profile_json = Column(Text, nullable=False, default="{}")
    method_version = Column(String(32), nullable=False)
    corrected_language = Column(String(16), nullable=True)
    corrected_by = Column(String(128), nullable=True)
    correction_note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("document_id", name="uq_language_annotation_doc"),)


class TranslationRevision(Base):
    """Analyst-supplied or verified translation. The machine translation row and the original text are never overwritten."""
    __tablename__ = "translation_revisions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    target_language = Column(String(16), nullable=False, default="en")
    translated_text = Column(Text, nullable=False)
    translator_kind = Column(String(16), nullable=False)  # human | machine_corrected
    verified = Column(Boolean, nullable=False, default=False)
    based_on_translation_id = Column(Integer, ForeignKey("document_translations.id", ondelete="SET NULL"), nullable=True)
    note = Column(Text, nullable=True)
    author = Column(String(128), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class AnalysisRevision(Base):
    """Versioned history of analytical objects: who changed what, why, and the previous values."""
    __tablename__ = "analysis_revisions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    investigation_id = Column(Integer, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=True, index=True)
    object_type = Column(String(32), nullable=False, index=True)
    object_id = Column(Integer, nullable=False, index=True)
    version = Column(Integer, nullable=False)
    changes_json = Column(Text, nullable=False)  # {"field": [old, new], ...}
    reason = Column(Text, nullable=True)
    actor = Column(String(128), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
