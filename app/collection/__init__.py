"""
Autonomous Public Collection Layer Package.
Discovers and ingests open public web, government, archive, and scientific sources.
"""

from app.collection.models import (
    CollectionItem,
    CollectionResult,
    ProviderHealth,
    ProviderStatus,
)
from app.collection.base import CollectionProvider
from app.collection.orchestrator import (
    CollectionOrchestrator,
    DEFAULT_MAX_NEW_DOCUMENTS,
    MAX_ALLOWED_NEW_DOCUMENTS,
    InvalidCollectionLimitError,
    validate_max_new_documents,
)
from app.collection.scheduler import CollectionScheduler
from app.collection.registry import CollectionProviderRegistry, get_collection_registry
from app.collection.deduplication import ingest_collected_item, is_new_canonical_document, extract_canonical_text

__all__ = [
    "CollectionItem",
    "CollectionResult",
    "ProviderHealth",
    "ProviderStatus",
    "CollectionProvider",
    "CollectionOrchestrator",
    "CollectionScheduler",
    "CollectionProviderRegistry",
    "get_collection_registry",
    "ingest_collected_item",
    "is_new_canonical_document",
    "extract_canonical_text",
    "DEFAULT_MAX_NEW_DOCUMENTS",
    "MAX_ALLOWED_NEW_DOCUMENTS",
    "InvalidCollectionLimitError",
    "validate_max_new_documents",
]
