"""
Collection Policies: Rate Limiting, Ethical Boundaries, and Secret Scrubbing.
Enforces non-aggressive crawling, documented service request ceilings, and credential safety.
"""

import time
import re
from typing import Dict, Any, Optional
from threading import Lock
from app.core.logging import get_logger

logger = get_logger("collection.policies")


class RateLimiter:
    """
    Thread-safe per-provider rate limiter enforcing polite inter-request intervals
    and exponential backoff on HTTP 429 responses.
    """

    def __init__(self, default_interval_sec: float = 1.0):
        self.default_interval_sec = default_interval_sec
        self._last_request_times: Dict[str, float] = {}
        self._backoff_multipliers: Dict[str, float] = {}
        self._lock = Lock()

    def wait_if_needed(self, provider_key: str, custom_interval_sec: Optional[float] = None) -> float:
        interval = custom_interval_sec or self.default_interval_sec
        with self._lock:
            multiplier = self._backoff_multipliers.get(provider_key, 1.0)
            target_delay = interval * multiplier
            now = time.time()
            last_time = self._last_request_times.get(provider_key, 0.0)
            elapsed = now - last_time
            sleep_time = max(0.0, target_delay - elapsed)

        if sleep_time > 0:
            time.sleep(sleep_time)

        with self._lock:
            self._last_request_times[provider_key] = time.time()

        return sleep_time

    def record_success(self, provider_key: str) -> None:
        """Reset or decay backoff multiplier upon successful request."""
        with self._lock:
            if provider_key in self._backoff_multipliers:
                self._backoff_multipliers[provider_key] = max(
                    1.0, self._backoff_multipliers[provider_key] * 0.5
                )

    def record_rate_limit(self, provider_key: str) -> None:
        """Apply exponential backoff on HTTP 429 / Rate limit."""
        with self._lock:
            current = self._backoff_multipliers.get(provider_key, 1.0)
            self._backoff_multipliers[provider_key] = min(32.0, current * 2.0)
            logger.warning(
                f"Rate limit hit for provider '{provider_key}'. Backoff increased to {self._backoff_multipliers[provider_key]}x"
            )


# Global default rate limiter
global_rate_limiter = RateLimiter(default_interval_sec=1.0)


class EthicalAccessPolicy:
    """
    Standard HTTP headers and ethical access boundaries.
    Never bypasses CAPTCHAs, paywalls, or authentication.
    """
    DEFAULT_USER_AGENT = "ODINOperations/1.0 (OSINT Research Collection; contact: research@example.org)"
    SEC_EDGAR_USER_AGENT = "ODINOperations Research analyst@example.org"
    NOAA_USER_AGENT = "ODINOperations-WeatherAlerts (research@example.org)"

    @classmethod
    def get_headers(cls, provider_key: str) -> Dict[str, str]:
        key = provider_key.lower()
        if key == "sec":
            ua = cls.SEC_EDGAR_USER_AGENT
        elif key == "noaa":
            ua = cls.NOAA_USER_AGENT
        else:
            ua = cls.DEFAULT_USER_AGENT

        return {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
            "Accept-Language": "en-US,en;q=0.9",
        }


# Direct Arbitrary RSS/Atom Feed Collection Policy
# Default is False: direct arbitrary feed collection is disabled by default for security
# (hardened defused XML parsing dependencies are not installed; requests are constrained to approved collectors).
DIRECT_FEED_COLLECTION_ENABLED: bool = False


def scrub_secrets(text: Optional[str]) -> str:
    """
    Strip any API keys, bearer tokens, embedded URL credentials, or password-like strings from error texts or logs.
    """
    if not text:
        return ""
    sanitized = str(text)
    replacements = [
        (r"https?://([^:/@\s]+):([^@\s]+)@", r"https://[REDACTED_USER]:[REDACTED_PASS]@"),
        (r"Bearer\s+[A-Za-z0-9_\-\.]{8,}", "Bearer [REDACTED]"),
        (r"AIzaSy[A-Za-z0-9_\-]{33}", "[REDACTED]"),
        (r"nvapi-[A-Za-z0-9_\-]{8,}", "[REDACTED]"),
        (r"sk-[A-Za-z0-9_\-]{8,}", "[REDACTED]"),
        (r"api[_\-]?key=[A-Za-z0-9_\-]+", "api_key=[REDACTED]"),
        (r"password=[^\s&]+", "password=[REDACTED]"),
        (r"token=[A-Za-z0-9_\-]+", "token=[REDACTED]"),
    ]
    for pattern, repl in replacements:
        sanitized = re.sub(pattern, repl, sanitized, flags=re.IGNORECASE)
    return sanitized
