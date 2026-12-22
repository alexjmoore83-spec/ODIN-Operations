"""
Provider and Model Health Registry for Multi-Provider AI Gateway.
Tracks operational health, consecutive failures, rate limits (HTTP 429),
latencies, and adaptive cooldown states in bounded memory.
"""

from typing import Dict, Any, Optional, Tuple, List
import time
import re
from dataclasses import dataclass, field
import httpx

from app.core.logging import get_logger

logger = get_logger("ai.routing.health")


@dataclass
class TargetHealthState:
    """Operational health metrics and cooldown tracking for a specific provider/model target."""
    provider_key: str
    model: str = "default"
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    total_requests: int = 0
    total_failures: int = 0
    last_success_timestamp: Optional[float] = None
    last_failure_timestamp: Optional[float] = None
    last_failure_category: Optional[str] = None
    last_http_status: Optional[int] = None
    last_error_message: Optional[str] = None
    cooldown_until: Optional[float] = None
    recent_latencies: List[float] = field(default_factory=list)
    recent_latency_ms: Optional[float] = None
    recent_429_count: int = 0

    @property
    def is_in_cooldown(self) -> bool:
        if self.cooldown_until is not None:
            return time.time() < self.cooldown_until
        return False

    @property
    def cooldown_remaining_sec(self) -> float:
        if self.cooldown_until is not None:
            rem = self.cooldown_until - time.time()
            return max(0.0, round(rem, 1))
        return 0.0

    @property
    def is_healthy(self) -> bool:
        if self.is_in_cooldown:
            return False
        return self.consecutive_failures < 3

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_key": self.provider_key,
            "model": self.model,
            "is_healthy": self.is_healthy,
            "is_in_cooldown": self.is_in_cooldown,
            "cooldown_remaining_sec": self.cooldown_remaining_sec,
            "consecutive_failures": self.consecutive_failures,
            "consecutive_successes": self.consecutive_successes,
            "total_requests": self.total_requests,
            "total_failures": self.total_failures,
            "last_failure_category": self.last_failure_category,
            "last_http_status": self.last_http_status,
            "recent_latency_ms": self.recent_latency_ms,
            "recent_429_count": self.recent_429_count,
            "last_success_timestamp": self.last_success_timestamp,
            "last_failure_timestamp": self.last_failure_timestamp,
        }


def parse_retry_duration(error_str: str) -> Optional[float]:
    """Extract retry-after seconds from error text if present."""
    if not error_str:
        return None
    m = re.search(r"try again in ([\d.]+)\s*s", error_str, re.IGNORECASE)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    m_sec = re.search(r"retry[-_\s]after:?\s*([\d.]+)", error_str, re.IGNORECASE)
    if m_sec:
        try:
            return float(m_sec.group(1))
        except ValueError:
            pass
    return None


def categorize_error(error: Any, http_status: Optional[int] = None) -> Tuple[str, Optional[int]]:
    """
    Classify error into canonical category:
    'rate_limit', 'timeout', 'server_error', 'connection_error',
    'model_not_found', 'auth_error', 'operational_error'.
    """
    status = http_status
    err_str = str(error).lower()

    if status is None:
        if hasattr(error, "response") and getattr(error, "response", None) is not None:
            status = getattr(error.response, "status_code", None)
        elif "429" in err_str:
            status = 429
        elif "404" in err_str:
            status = 404
        elif "401" in err_str:
            status = 401
        elif "403" in err_str:
            status = 403
        elif any(code in err_str for code in ["500", "502", "503", "504"]):
            m = re.search(r"\b(500|502|503|504)\b", err_str)
            if m:
                status = int(m.group(1))

    if status == 429 or any(k in err_str for k in ["rate limit", "quota", "too many requests", "tpm", "rpm", "throttled"]):
        return "rate_limit", 429 or status
    if isinstance(error, (httpx.TimeoutException, TimeoutError)) or any(k in err_str for k in ["timeout", "timed out", "deadline exceeded"]):
        return "timeout", status
    if status and 500 <= status <= 599 or any(k in err_str for k in ["internal server error", "bad gateway", "service unavailable", "gateway timeout"]):
        return "server_error", status or 500
    if status == 404 or any(k in err_str for k in ["not found", "function not found", "unentitled"]):
        return "model_not_found", 404
    if status in (401, 403) or any(k in err_str for k in ["unauthorized", "invalid api key", "forbidden", "permission"]):
        return "auth_error", status or 401
    if isinstance(error, (httpx.ConnectError, httpx.NetworkError)) or any(k in err_str for k in ["connection refused", "connect error", "failed to connect", "dns"]):
        return "connection_error", status

    return "operational_error", status


class ProviderHealthRegistry:
    """
    Thread-safe, in-memory bounded health registry tracking operational statistics
    and managing adaptive cooldowns per provider and model.
    """

    def __init__(self, max_entries: int = 100):
        self._states: Dict[Tuple[str, str], TargetHealthState] = {}
        self.max_entries = max_entries

    def _get_key(self, provider_key: str, model: Optional[str]) -> Tuple[str, str]:
        return (provider_key.lower().strip(), (model or "default").strip())

    def get_or_create(self, provider_key: str, model: Optional[str] = None) -> TargetHealthState:
        k = self._get_key(provider_key, model)
        if k not in self._states:
            # Bound dictionary size
            if len(self._states) >= self.max_entries:
                # Remove oldest entry
                oldest_k = next(iter(self._states))
                del self._states[oldest_k]
            self._states[k] = TargetHealthState(provider_key=k[0], model=k[1])
        return self._states[k]

    def record_success(self, provider_key: str, model: Optional[str] = None, latency_ms: float = 0.0) -> TargetHealthState:
        """
        Record a successful provider invocation.
        Gradually restores health, decrements consecutive failures, and clears cooldown.
        """
        state = self.get_or_create(provider_key, model)
        state.total_requests += 1
        state.consecutive_successes += 1
        state.last_success_timestamp = time.time()

        # Gradual recovery: decrement consecutive failure count
        if state.consecutive_failures > 0:
            state.consecutive_failures -= 1

        # Clear cooldown once health recovers
        if state.consecutive_failures == 0:
            state.cooldown_until = None
            if state.recent_429_count > 0:
                state.recent_429_count -= 1

        # Track recent latencies
        if latency_ms > 0:
            state.recent_latencies.append(latency_ms)
            if len(state.recent_latencies) > 10:
                state.recent_latencies.pop(0)
            state.recent_latency_ms = round(sum(state.recent_latencies) / len(state.recent_latencies), 1)

        logger.debug(
            f"Health success recorded for [{provider_key}/{model or 'default'}]: "
            f"consec_fail={state.consecutive_failures}, lat={state.recent_latency_ms}ms"
        )
        return state

    def record_failure(
        self,
        provider_key: str,
        model: Optional[str] = None,
        error: Any = "",
        latency_ms: float = 0.0,
        http_status: Optional[int] = None,
        category: Optional[str] = None,
        retry_after: Optional[float] = None,
    ) -> TargetHealthState:
        """
        Record an operational provider failure.
        Updates consecutive failures and triggers sensible cooldown without permanent lockout.
        """
        state = self.get_or_create(provider_key, model)
        state.total_requests += 1
        state.total_failures += 1
        state.consecutive_failures += 1
        state.consecutive_successes = 0
        state.last_failure_timestamp = time.time()
        state.last_error_message = str(error)[:200]

        cat, status = categorize_error(error, http_status)
        state.last_failure_category = category or cat
        state.last_http_status = status

        if state.last_failure_category == "rate_limit":
            state.recent_429_count += 1
            # Cooldown duration for 429
            dur_detected = retry_after or parse_retry_duration(str(error))
            if dur_detected and dur_detected > 0:
                cooldown_sec = dur_detected + 2.0
            else:
                # Exponential backoff base 30s
                multiplier = min(state.consecutive_failures, 4)
                cooldown_sec = 30.0 * multiplier
            state.cooldown_until = time.time() + cooldown_sec
            logger.warning(
                f"Rate limit 429 on [{provider_key}/{model or 'default'}]: "
                f"cooldown for {cooldown_sec:.1f}s (recent 429 count: {state.recent_429_count})"
            )

        elif state.last_failure_category == "timeout":
            multiplier = min(state.consecutive_failures, 4)
            cooldown_sec = 15.0 * multiplier
            state.cooldown_until = time.time() + cooldown_sec
            logger.warning(
                f"Timeout on [{provider_key}/{model or 'default'}]: cooldown for {cooldown_sec:.1f}s"
            )

        elif state.last_failure_category == "server_error":
            multiplier = min(state.consecutive_failures, 4)
            cooldown_sec = 10.0 * multiplier
            state.cooldown_until = time.time() + cooldown_sec
            logger.warning(
                f"Server error on [{provider_key}/{model or 'default'}]: cooldown for {cooldown_sec:.1f}s"
            )

        elif state.last_failure_category in ("model_not_found", "auth_error"):
            cooldown_sec = 60.0
            state.cooldown_until = time.time() + cooldown_sec
            logger.warning(
                f"{state.last_failure_category} on [{provider_key}/{model or 'default'}]: cooldown for 60s"
            )

        else:
            multiplier = min(state.consecutive_failures, 3)
            cooldown_sec = 5.0 * multiplier
            state.cooldown_until = time.time() + cooldown_sec

        return state

    def is_in_cooldown(self, provider_key: str, model: Optional[str] = None) -> bool:
        """Check if target (or general provider) is currently in cooldown."""
        k = self._get_key(provider_key, model)
        state = self._states.get(k)
        if state and state.is_in_cooldown:
            return True
        # Also check default entry for provider
        if model and model != "default":
            k_def = self._get_key(provider_key, "default")
            state_def = self._states.get(k_def)
            if state_def and state_def.is_in_cooldown:
                return True
        return False

    def is_healthy(self, provider_key: str, model: Optional[str] = None) -> bool:
        """Check if target is healthy and not in cooldown."""
        if self.is_in_cooldown(provider_key, model):
            return False
        k = self._get_key(provider_key, model)
        state = self._states.get(k)
        if state:
            return state.is_healthy
        return True

    def get_health_state(self, provider_key: str, model: Optional[str] = None) -> Dict[str, Any]:
        """Retrieve serializable health state dictionary for telemetry."""
        state = self.get_or_create(provider_key, model)
        return state.to_dict()

    def reset(self, provider_key: Optional[str] = None, model: Optional[str] = None) -> None:
        """Clear health states for testing or reinitialization."""
        if provider_key:
            k = self._get_key(provider_key, model)
            self._states.pop(k, None)
            if not model:
                # Remove all models for provider
                for existing_k in list(self._states.keys()):
                    if existing_k[0] == provider_key.lower().strip():
                        self._states.pop(existing_k, None)
        else:
            self._states.clear()
