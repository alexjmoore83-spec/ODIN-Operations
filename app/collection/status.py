"""
Source Health Registry for Public Collection Layer.
Tracks availability, latency, rate limits, and error categories across providers.
"""

from datetime import datetime, timezone
from typing import Dict, Any, Optional, List
from threading import Lock

from app.collection.models import ProviderStatus, ProviderHealth
from app.collection.policies import scrub_secrets
from app.core.logging import get_logger

logger = get_logger("collection.status")


class SourceHealthRegistry:
    """
    Thread-safe in-memory registry of health state for all collection providers.
    """

    def __init__(self):
        self._registry: Dict[str, ProviderHealth] = {}
        self._failure_counts: Dict[str, int] = {}
        self._lock = Lock()

    def register_provider(
        self,
        provider_key: str,
        provider_name: str,
        unauthenticated_capable: bool = True,
        initial_status: ProviderStatus = ProviderStatus.AVAILABLE,
    ) -> None:
        with self._lock:
            if provider_key not in self._registry:
                self._registry[provider_key] = ProviderHealth(
                    provider_key=provider_key,
                    provider_name=provider_name,
                    status=initial_status,
                    unauthenticated_capable=unauthenticated_capable,
                    message="Initialized",
                )
                self._failure_counts[provider_key] = 0

    def record_success(self, provider_key: str, latency_ms: float = 0.0) -> None:
        with self._lock:
            health = self._registry.get(provider_key)
            if health:
                health.status = ProviderStatus.AVAILABLE
                health.last_success = datetime.now(timezone.utc)
                health.latency_ms = latency_ms
                health.error_category = None
                health.message = "Operational"
                self._failure_counts[provider_key] = 0

    def record_failure(
        self,
        provider_key: str,
        error_message: str,
        category: str = "ERROR",
        latency_ms: float = 0.0,
    ) -> None:
        with self._lock:
            health = self._registry.get(provider_key)
            if not health:
                return

            self._failure_counts[provider_key] = self._failure_counts.get(provider_key, 0) + 1
            sanitized_msg = scrub_secrets(error_message)

            cat_upper = category.upper()
            if "RATE_LIMIT" in cat_upper or "429" in sanitized_msg:
                health.status = ProviderStatus.RATE_LIMITED
            elif "AUTH" in cat_upper or "401" in sanitized_msg or "403" in sanitized_msg:
                health.status = ProviderStatus.AUTH_REQUIRED
            elif "TIMEOUT" in cat_upper:
                health.status = ProviderStatus.DEGRADED
            elif self._failure_counts[provider_key] >= 3:
                health.status = ProviderStatus.NOT_AVAILABLE
            else:
                health.status = ProviderStatus.ERROR

            health.last_failure = datetime.now(timezone.utc)
            health.latency_ms = latency_ms
            health.error_category = category
            health.message = sanitized_msg[:255]

    def get_health(self, provider_key: str) -> Optional[ProviderHealth]:
        with self._lock:
            return self._registry.get(provider_key)

    def get_all_health(self) -> List[ProviderHealth]:
        with self._lock:
            return list(self._registry.values())

    def reset(self) -> None:
        with self._lock:
            for health in self._registry.values():
                health.status = ProviderStatus.AVAILABLE
                health.last_failure = None
                health.error_category = None
                health.message = "Reset"
            self._failure_counts.clear()


# Global default health registry
global_health_registry = SourceHealthRegistry()
