"""Analyst Investigation Workspace module."""
from app.investigations.workflow import save_synthesis_as_finding, record_analyst_finding
from app.investigations.access import (
    InvestigationAccessDenied,
    accessible_investigation_ids,
    can_view_investigation,
    get_accessible_investigations,
    require_investigation_access,
)
from app.investigations.scoping import (
    get_investigation_document_ids,
    get_investigation_documents,
    get_investigation_publishers,
    get_investigation_narratives,
    get_investigation_scope_summary,
    get_operational_catalog_documents,
    get_operational_narratives,
    is_synthetic_document,
    is_synthetic_investigation,
    is_synthetic_narrative,
    clean_text_for_nlp,
)

__all__ = [
    "save_synthesis_as_finding",
    "record_analyst_finding",
    "InvestigationAccessDenied",
    "accessible_investigation_ids",
    "can_view_investigation",
    "get_accessible_investigations",
    "require_investigation_access",
    "get_investigation_document_ids",
    "get_investigation_documents",
    "get_investigation_publishers",
    "get_investigation_narratives",
    "get_investigation_scope_summary",
    "get_operational_catalog_documents",
    "get_operational_narratives",
    "is_synthetic_document",
    "is_synthetic_investigation",
    "is_synthetic_narrative",
    "clean_text_for_nlp",
]
