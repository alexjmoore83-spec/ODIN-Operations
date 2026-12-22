"""
Data Models and Enums for Autonomous Public Collection Layer.
Standardized representations for discovered items, provider health, and collection results.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, Any, List, Optional
import json


class ProviderStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    DEGRADED = "DEGRADED"
    RATE_LIMITED = "RATE_LIMITED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    NOT_AVAILABLE = "NOT_AVAILABLE"
    ERROR = "ERROR"


@dataclass
class ProviderHealth:
    provider_key: str
    provider_name: str
    status: ProviderStatus
    last_success: Optional[datetime] = None
    last_failure: Optional[datetime] = None
    latency_ms: float = 0.0
    error_category: Optional[str] = None
    message: str = "Operational"
    unauthenticated_capable: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_key": self.provider_key,
            "provider_name": self.provider_name,
            "status": self.status.value,
            "last_success": self.last_success.isoformat() if self.last_success else None,
            "last_failure": self.last_failure.isoformat() if self.last_failure else None,
            "latency_ms": round(self.latency_ms, 2),
            "error_category": self.error_category,
            "message": self.message,
            "unauthenticated_capable": self.unauthenticated_capable,
        }


@dataclass
class CollectionItem:
    """
    Standardized discovered item across all public collection sources.
    If full article/record text is unavailable, content is None (never invent text).
    """
    source: str
    source_type: str
    platform: str
    collection_provider: str
    collected_at: datetime
    source_url: Optional[str] = None
    item_url: Optional[str] = None
    title: Optional[str] = None
    author: str = "unknown"
    published_at: Optional[datetime] = None
    content: Optional[str] = None
    snippet: Optional[str] = None
    raw_metadata: Dict[str, Any] = field(default_factory=dict)
    collection_method: str = "api_discovery"
    external_id: Optional[str] = None
    query: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "source_type": self.source_type,
            "platform": self.platform,
            "collection_provider": self.collection_provider,
            "collected_at": self.collected_at.isoformat() if self.collected_at else None,
            "source_url": self.source_url,
            "item_url": self.item_url,
            "title": self.title,
            "author": self.author,
            "published_at": self.published_at.isoformat() if self.published_at else None,
            "content": self.content,
            "snippet": self.snippet,
            "raw_metadata": self.raw_metadata,
            "collection_method": self.collection_method,
            "external_id": self.external_id,
            "query": self.query,
        }


@dataclass
class CollectionResult:
    """
    Structured outcome of querying a specific collection provider.
    """
    provider_key: str
    provider_name: str
    query: str
    items: List[CollectionItem] = field(default_factory=list)
    status: ProviderStatus = ProviderStatus.AVAILABLE
    error: Optional[str] = None
    latency_ms: float = 0.0

    @property
    def discovered_count(self) -> int:
        return len(self.items)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_key": self.provider_key,
            "provider_name": self.provider_name,
            "query": self.query,
            "items_count": len(self.items),
            "status": self.status.value,
            "error": self.error,
            "latency_ms": round(self.latency_ms, 2),
        }
