"""
Abstract Base Class for Autonomous Public Collection Providers.
Enforces standard discovery contract, polite rate limiting, failure isolation,
and zero-account / zero-auth compliance.
"""

from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional, Set
import time

from app.collection.models import CollectionItem, ProviderHealth, ProviderStatus, CollectionResult
from app.collection.policies import global_rate_limiter, EthicalAccessPolicy, scrub_secrets
from app.collection.status import global_health_registry
from app.collection.security import (
    safe_http_get,
    sanitize_url,
    SSRFSecurityError,
    OversizedResponseError,
    RedirectSecurityError,
    HTTPStatusError,
)
from app.core.logging import get_logger

logger = get_logger("collection.base")


class CollectionProvider(ABC):
    """
    Contract for all public collection providers.
    Every collector must implement discover, normalize, health_check, and capabilities.
    """

    def __init__(
        self,
        provider_key: str,
        provider_name: str,
        source_type: str = "public_web",
        unauthenticated_capable: bool = True,
        rate_limit_interval_sec: float = 1.0,
        timeout_sec: float = 8.0,
        allowed_domains: Optional[Set[str]] = None,
    ):
        self.provider_key = provider_key
        self.provider_name = provider_name
        self.source_type = source_type
        self.unauthenticated_capable = unauthenticated_capable
        self.rate_limit_interval_sec = rate_limit_interval_sec
        self.timeout_sec = timeout_sec
        self.allowed_domains = allowed_domains

        # Register in global health registry
        global_health_registry.register_provider(
            provider_key=self.provider_key,
            provider_name=self.provider_name,
            unauthenticated_capable=self.unauthenticated_capable,
            initial_status=ProviderStatus.AVAILABLE if self.unauthenticated_capable else ProviderStatus.AUTH_REQUIRED,
        )

    @abstractmethod
    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        """
        Execute public discovery for a query (keyword, phrase, or topic).
        Returns a list of normalized CollectionItem instances.
        Must never hallucinate or invent articles/records.
        """
        pass

    def fetch(self, item: CollectionItem) -> CollectionItem:
        """
        Optional retrieval step if detailed text or metadata can be fetched publicly.
        Defaults to returning the item unchanged without fabricating data.
        """
        return item

    @abstractmethod
    def normalize(self, raw_record: Any, query: Optional[str] = None) -> CollectionItem:
        """
        Transform provider-specific record into a standardized CollectionItem.
        """
        pass

    @abstractmethod
    def capabilities(self) -> Dict[str, Any]:
        """
        Return structured dictionary describing supported filters, query types,
        and authentication requirements.
        """
        pass

    def health_check(self) -> ProviderHealth:
        """
        Perform or return health evaluation for this provider.
        """
        existing = global_health_registry.get_health(self.provider_key)
        if existing:
            return existing

        return ProviderHealth(
            provider_key=self.provider_key,
            provider_name=self.provider_name,
            status=ProviderStatus.AVAILABLE if self.unauthenticated_capable else ProviderStatus.AUTH_REQUIRED,
            unauthenticated_capable=self.unauthenticated_capable,
        )

    def _http_get(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> bytes:
        """
        Secure, polite HTTP GET request respecting rate limits, timeouts,
        SSRF guards, connection pinning, and response byte caps.
        """
        from app.core.config import settings

        if getattr(settings, "COLLECTION_KILL_SWITCH", False):
            msg = "Collection kill switch is engaged (COLLECTION_KILL_SWITCH=true); outbound fetch refused."
            global_health_registry.record_failure(self.provider_key, msg, "KILL_SWITCH", 0.0)
            raise ConnectionError(msg)

        global_rate_limiter.wait_if_needed(self.provider_key, self.rate_limit_interval_sec)

        req_headers = EthicalAccessPolicy.get_headers(self.provider_key)
        if headers:
            req_headers.update(headers)

        timeout_to_use = timeout or self.timeout_sec
        start_t = time.time()
        try:
            data = safe_http_get(
                url=url,
                headers=req_headers,
                timeout=timeout_to_use,
                allowed_domains=getattr(self, "allowed_domains", None),
                max_bytes=int(getattr(settings, "COLLECTION_MAX_RESPONSE_BYTES", 5 * 1024 * 1024)),
            )
            latency_ms = (time.time() - start_t) * 1000.0
            global_rate_limiter.record_success(self.provider_key)
            global_health_registry.record_success(self.provider_key, latency_ms)
            return data
        except SSRFSecurityError as se:
            latency_ms = (time.time() - start_t) * 1000.0
            clean_msg = scrub_secrets(str(se))
            global_health_registry.record_failure(self.provider_key, clean_msg, "SSRF_BLOCKED", latency_ms)
            raise
        except OversizedResponseError as oe:
            latency_ms = (time.time() - start_t) * 1000.0
            clean_msg = scrub_secrets(str(oe))
            global_health_registry.record_failure(self.provider_key, clean_msg, "PAYLOAD_TOO_LARGE", latency_ms)
            raise
        except RedirectSecurityError as re:
            latency_ms = (time.time() - start_t) * 1000.0
            clean_msg = scrub_secrets(str(re))
            global_health_registry.record_failure(self.provider_key, clean_msg, "REDIRECT_ERROR", latency_ms)
            raise
        except HTTPStatusError as he:
            latency_ms = (time.time() - start_t) * 1000.0
            if he.status == 429:
                # Polite exponential backoff for subsequent requests to this provider.
                global_rate_limiter.record_rate_limit(self.provider_key)
                global_health_registry.record_failure(self.provider_key, "HTTP 429 Rate Limit", "RATE_LIMIT", latency_ms)
            elif he.status in (401, 403):
                global_health_registry.record_failure(
                    self.provider_key, f"HTTP {he.status} Access Restricted", "AUTH_REQUIRED", latency_ms
                )
            else:
                global_health_registry.record_failure(
                    self.provider_key, f"HTTP {he.status} Error", "HTTP_ERROR", latency_ms
                )
            raise
        except ConnectionError as ce:
            latency_ms = (time.time() - start_t) * 1000.0
            clean_msg = scrub_secrets(str(ce))
            category = "TIMEOUT" if "timed out" in clean_msg.lower() else "NETWORK_ERROR"
            global_health_registry.record_failure(self.provider_key, clean_msg, category, latency_ms)
            raise
        except Exception as e:
            latency_ms = (time.time() - start_t) * 1000.0
            clean_msg = scrub_secrets(str(e))
            global_health_registry.record_failure(self.provider_key, clean_msg, "ERROR", latency_ms)
            raise
