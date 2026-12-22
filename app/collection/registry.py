"""
Collection Provider Registry.
Central registry for instantiated collection providers and optional connectors.
"""

from typing import Dict, Any, List, Optional
from threading import Lock

from app.collection.base import CollectionProvider
from app.collection.models import ProviderHealth, ProviderStatus
from app.collection.status import global_health_registry

# Import all built-in providers
from app.collection.providers.google_news import GoogleNewsProvider
from app.collection.providers.gdelt import GDELTProvider
from app.collection.providers.rss import GenericRSSProvider
from app.collection.providers.govinfo import GovInfoProvider
from app.collection.providers.datagov import DataGovProvider
from app.collection.providers.sec import SECEdgarProvider
from app.collection.providers.wayback import WaybackProvider
from app.collection.providers.commoncrawl import CommonCrawlProvider
from app.collection.providers.noaa import NOAAProvider
from app.collection.providers.usgs import USGSProvider
from app.collection.providers.fred import FREDProvider
from app.collection.providers.worldbank import WorldBankProvider
from app.collection.providers.nasa import NASAProvider
from app.collection.providers.bluesky import BlueskyProvider
from app.collection.providers.optional_connectors import (
    XTwitterConnector,
    RedditConnector,
    TelegramConnector,
    FacebookConnector,
    InstagramConnector,
    LinkedInConnector,
    TikTokConnector,
)


class CollectionProviderRegistry:
    """
    Registry managing collection providers, capabilities, and health checks.
    """

    def __init__(self):
        self._providers: Dict[str, CollectionProvider] = {}
        self._lock = Lock()
        self._init_default_providers()

    def _init_default_providers(self) -> None:
        """Instantiate standard zero-auth collectors and optional connectors."""
        defaults = [
            GoogleNewsProvider(),
            GDELTProvider(),
            GenericRSSProvider(),
            GovInfoProvider(),
            DataGovProvider(),
            SECEdgarProvider(),
            WaybackProvider(),
            CommonCrawlProvider(),
            NOAAProvider(),
            USGSProvider(),
            FREDProvider(),
            WorldBankProvider(),
            NASAProvider(),
            BlueskyProvider(),
            # Optional / Future connectors
            XTwitterConnector(),
            RedditConnector(),
            TelegramConnector(),
            FacebookConnector(),
            InstagramConnector(),
            LinkedInConnector(),
            TikTokConnector(),
        ]
        for p in defaults:
            self._providers[p.provider_key] = p

    def get_provider(self, provider_key: str) -> Optional[CollectionProvider]:
        with self._lock:
            return self._providers.get(provider_key.lower().strip())

    def list_providers(self) -> List[Dict[str, Any]]:
        with self._lock:
            res = []
            for k, p in self._providers.items():
                health = p.health_check()
                res.append({
                    "provider_key": p.provider_key,
                    "provider_name": p.provider_name,
                    "source_type": p.source_type,
                    "unauthenticated_capable": p.unauthenticated_capable,
                    "status": health.status.value,
                    "latency_ms": health.latency_ms,
                    "message": health.message,
                    "capabilities": p.capabilities(),
                })
            return res

    def list_available_keys(self) -> List[str]:
        """Return list of zero-auth capable provider keys."""
        with self._lock:
            return [
                k for k, p in self._providers.items()
                if p.unauthenticated_capable
            ]

    def register(self, provider: CollectionProvider) -> None:
        with self._lock:
            self._providers[provider.provider_key] = provider

    def health_check_all(self) -> List[ProviderHealth]:
        with self._lock:
            results = []
            for p in self._providers.values():
                results.append(p.health_check())
            return results


_registry_instance: Optional[CollectionProviderRegistry] = None
_registry_lock = Lock()


def get_collection_registry() -> CollectionProviderRegistry:
    """Singleton getter for CollectionProviderRegistry."""
    global _registry_instance
    with _registry_lock:
        if _registry_instance is None:
            _registry_instance = CollectionProviderRegistry()
        return _registry_instance
