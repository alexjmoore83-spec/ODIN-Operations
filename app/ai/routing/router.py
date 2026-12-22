"""
Multi-Provider Router for AI Provider Gateway.
Coordinates resilient routing across:
1. SPECIFIC: Strictly executes requested provider/model without silent substitution.
2. AUTOMATIC: Selects optimal healthy candidate matching priority, capability, health, and latency.
3. FALLBACK: Sequentially executes prioritized fallback chain upon legitimate operational failures.
"""

from typing import Dict, List, Any, Optional
import time

from app.core.config import settings
from app.core.logging import get_logger
from app.ai.routing.health import ProviderHealthRegistry, categorize_error
from app.ai.routing.capabilities import CapabilityRegistry
from app.ai.telemetry import create_authoritative_telemetry, resolve_runtime

logger = get_logger("ai.routing.router")


class MultiProviderRouter:
    """
    Intelligent, provider-agnostic router implementing Specific, Automatic,
    and Fallback policies with in-memory health tracking and task capabilities.
    """

    def __init__(
        self,
        gateway: Any,
        health_registry: Optional[ProviderHealthRegistry] = None,
        capability_registry: Optional[CapabilityRegistry] = None,
    ):
        self.gateway = gateway
        self.health_registry = health_registry or ProviderHealthRegistry()
        self.capabilities = capability_registry or CapabilityRegistry()

    def _sanitize_error_text(self, error_text: str) -> str:
        """Strip raw API secrets from error text."""
        sanitized = str(error_text)
        keys = [
            getattr(settings, "GEMINI_API_KEY", ""),
            getattr(settings, "OPENROUTER_API_KEY", ""),
            getattr(settings, "OLLAMA_CLOUD_API_KEY", ""),
            getattr(settings, "OPENAI_COMPAT_API_KEY", ""),
            getattr(settings, "NVIDIA_API_KEY", ""),
        ]
        for k in keys:
            if k and len(k) > 5 and k in sanitized:
                sanitized = sanitized.replace(k, "[REDACTED]")
        return sanitized

    def get_candidate_chain(
        self,
        mode: str,
        specific_key: Optional[str] = None,
        specific_model: Optional[str] = None,
        required_capability: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Build candidate chain according to routing policy.
        Preserves backwards-compatibility with gateway._get_candidate_chain().
        """
        manifest = list(self.gateway.get_provider_manifest())
        manifest_keys = {m["key"] for m in manifest}

        # Include dynamically added custom providers
        for k, p in getattr(self.gateway, "_providers", {}).items():
            if k not in manifest_keys:
                manifest.append({
                    "key": k,
                    "name": getattr(p, "provider_name", k),
                    "enabled": True,
                    "priority": 1,
                    "base_url": getattr(p, "base_url", "custom"),
                    "model": getattr(p, "model", "custom"),
                    "has_api_key": bool(getattr(p, "api_key", True)),
                    "timeout": getattr(p, "timeout", 30.0),
                })

        mock_item = next(
            (m for m in manifest if m["key"] == "mock"),
            {"key": "mock", "name": "Mock Provider (Offline Demo)", "model": "offline-deterministic-mock"}
        )

        norm_mode = (mode or settings.AI_ROUTING_MODE).lower().strip()

        # -----------------------------------------------------------
        # MODE 1: SPECIFIC
        # -----------------------------------------------------------
        if norm_mode == "specific":
            chosen_key = specific_key or settings.AI_ACTIVE_PROVIDER or "mock"
            chosen_item = next((m for m in manifest if m["key"] == chosen_key), None)
            if not chosen_item:
                # Target not found in manifest
                return [{
                    "key": chosen_key,
                    "name": chosen_key.title(),
                    "model": specific_model or "unknown",
                    "enabled": False,
                    "has_api_key": False,
                    "priority": 99,
                    "not_registered": True,
                }]
            item = dict(chosen_item)
            if specific_model:
                item["model"] = specific_model
            # Specific mode strictly contains ONLY the target provider (never silent mock failover)
            return [item]

        # -----------------------------------------------------------
        # MODE 2: AUTOMATIC
        # -----------------------------------------------------------
        elif norm_mode == "automatic":
            # Eligible candidates: enabled, with API key (or mock)
            eligible = []
            for m in manifest:
                if not m.get("enabled", True):
                    continue
                # NVIDIA is excluded unless explicitly enabled
                if m["key"] == "nvidia" and not getattr(settings, "NVIDIA_ENABLED", False):
                    continue
                if not m.get("has_api_key", False) and m["key"] != "mock":
                    continue
                eligible.append(dict(m))

            # Filter out providers currently in cooldown
            healthy_candidates = [
                c for c in eligible
                if not self.health_registry.is_in_cooldown(c["key"], c.get("model"))
            ]

            pool = healthy_candidates if healthy_candidates else eligible

            # Score each candidate
            def score_candidate(cand: Dict[str, Any]) -> float:
                score = 100.0 - cand.get("priority", 10) * 10
                # Capability bonus
                score += self.capabilities.score_capability(
                    cand["key"],
                    cand.get("model"),
                    required_capability,
                )
                # Health penalties
                h_state = self.health_registry.get_health_state(cand["key"], cand.get("model"))
                if h_state.get("is_in_cooldown"):
                    score -= 100.0
                score -= h_state.get("consecutive_failures", 0) * 10.0
                score -= h_state.get("recent_429_count", 0) * 15.0
                lat = h_state.get("recent_latency_ms")
                if lat and lat > 0:
                    score -= (lat / 1000.0) * 2.0
                # Prefer real external providers over mock when healthy
                if cand["key"] == "mock":
                    score -= 50.0
                return score

            pool.sort(key=score_candidate, reverse=True)

            if not any(c["key"] == "mock" for c in pool):
                pool.append(mock_item)
            return pool

        # -----------------------------------------------------------
        # MODE 3: FALLBACK (Default)
        # -----------------------------------------------------------
        else:
            candidates = []
            for m in manifest:
                if not m.get("enabled", True):
                    continue
                # NVIDIA is excluded from fallback chain until enabled
                if m["key"] == "nvidia" and not getattr(settings, "NVIDIA_ENABLED", False):
                    continue
                if not m.get("has_api_key", False) and m["key"] != "mock":
                    continue
                candidates.append(dict(m))

            if specific_key:
                first = next((c for c in candidates if c["key"] == specific_key), None)
                if first:
                    candidates.remove(first)
                    candidates.sort(key=lambda x: x.get("priority", 10))
                    candidates.insert(0, first)
                else:
                    candidates.sort(key=lambda x: x.get("priority", 10))
            else:
                candidates.sort(key=lambda x: x.get("priority", 10))

            if not any(c["key"] == "mock" for c in candidates):
                candidates.append(mock_item)
            return candidates

    def synthesize(
        self,
        query_or_context: Any,
        prompt: Optional[str] = None,
        mode: Optional[str] = None,
        specific_provider: Optional[str] = None,
        specific_model: Optional[str] = None,
        required_capability: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute request using the selected routing mode.
        Returns synthesis, telemetry, provider info, and error status.
        """
        routing_mode = (mode or settings.AI_ROUTING_MODE).lower().strip()

        # -----------------------------------------------------------
        # 1. SPECIFIC MODE
        # -----------------------------------------------------------
        if routing_mode == "specific":
            chain = self.get_candidate_chain("specific", specific_key=specific_provider, specific_model=specific_model)
            target = chain[0]
            key = target["key"]
            model = specific_model or target.get("model", "default")
            provider = self.gateway.get_provider(key)

            # Failure Check 1: Provider not registered
            if not provider or target.get("not_registered"):
                err_msg = f"Specific provider '{key}' is not registered in the AI gateway."
                logger.error(err_msg)
                return self._build_result(
                    synthesis=f"Error: {err_msg}",
                    provider_name=target.get("name", key),
                    provider_key=key,
                    model=model,
                    latency_ms=0.0,
                    success=False,
                    error=err_msg,
                    failure_category="not_registered",
                    routing_mode="specific",
                    fallback_used=False,
                    fallback_history=[],
                )

            # Failure Check 2: Missing API credentials (unless mock or localhost)
            base_url = target.get("base_url", "")
            if not target.get("has_api_key", False) and key != "mock" and "localhost" not in base_url and "127.0.0.1" not in base_url:
                err_msg = f"Specific provider '{target['name']}' has no API key configured."
                logger.warning(err_msg)
                return self._build_result(
                    synthesis=f"Error: {err_msg}",
                    provider_name=target["name"],
                    provider_key=key,
                    model=model,
                    latency_ms=0.0,
                    success=False,
                    error=err_msg,
                    failure_category="auth_error",
                    routing_mode="specific",
                    fallback_used=False,
                    fallback_history=[],
                )

            # Execution without silent substitution
            t0 = time.perf_counter()
            try:
                logger.info(f"Specific Mode: Invoking [{target['name']} ({key})] with model [{model}]")
                orig_model = getattr(provider, "model", None)
                if specific_model and hasattr(provider, "model"):
                    provider.model = specific_model

                try:
                    synthesis = provider.analyze(query_or_context, prompt)
                finally:
                    if specific_model and orig_model is not None and hasattr(provider, "model"):
                        provider.model = orig_model

                latency = round((time.perf_counter() - t0) * 1000, 1)
                self.health_registry.record_success(key, model, latency)

                return self._build_result(
                    synthesis=synthesis,
                    provider_name=target["name"],
                    provider_key=key,
                    model=model,
                    latency_ms=latency,
                    success=True,
                    error=None,
                    failure_category=None,
                    routing_mode="specific",
                    fallback_used=False,
                    fallback_history=[],
                )

            except Exception as e:
                latency = round((time.perf_counter() - t0) * 1000, 1)
                err_clean = self._sanitize_error_text(str(e))
                cat, status = categorize_error(e)
                self.health_registry.record_failure(
                    key, model, err_clean, latency, http_status=status, category=cat
                )
                logger.warning(
                    f"Specific Mode Failure on [{key}]: {err_clean[:120]}. Refusing silent substitution."
                )
                return self._build_result(
                    synthesis=f"Error: Specific provider '{target['name']}' ({model}) failed: {err_clean}",
                    provider_name=target["name"],
                    provider_key=key,
                    model=model,
                    latency_ms=latency,
                    success=False,
                    error=err_clean,
                    failure_category=cat,
                    routing_mode="specific",
                    fallback_used=False,
                    fallback_history=[],
                )

        # -----------------------------------------------------------
        # 2. AUTOMATIC MODE
        # -----------------------------------------------------------
        elif routing_mode == "automatic":
            candidates = self.get_candidate_chain("automatic", required_capability=required_capability)
            fallback_history = []
            last_error = None
            last_cat = None

            for attempt_idx, candidate in enumerate(candidates):
                key = candidate["key"]
                model = candidate.get("model", "default")
                provider = self.gateway.get_provider(key)
                if not provider:
                    continue

                # Skip if in cooldown unless mock or only candidate
                if self.health_registry.is_in_cooldown(key, model) and key != "mock" and len(candidates) > 1:
                    logger.info(f"Automatic Mode: Skipping [{key}] due to active cooldown.")
                    continue

                t0 = time.perf_counter()
                try:
                    logger.info(f"Automatic Mode: Routing to [{candidate['name']} ({key})]")
                    synthesis = provider.analyze(query_or_context, prompt)
                    latency = round((time.perf_counter() - t0) * 1000, 1)
                    self.health_registry.record_success(key, model, latency)

                    is_fallback = attempt_idx > 0
                    return self._build_result(
                        synthesis=synthesis,
                        provider_name=candidate["name"],
                        provider_key=key,
                        model=model,
                        latency_ms=latency,
                        success=True,
                        error=None,
                        failure_category=None,
                        routing_mode="automatic",
                        fallback_used=is_fallback,
                        fallback_history=fallback_history,
                    )

                except Exception as e:
                    latency = round((time.perf_counter() - t0) * 1000, 1)
                    err_clean = self._sanitize_error_text(str(e))
                    cat, status = categorize_error(e)
                    self.health_registry.record_failure(
                        key, model, err_clean, latency, http_status=status, category=cat
                    )
                    logger.warning(
                        f"Automatic Mode candidate [{key}] failed after {latency}ms: {err_clean[:120]}. "
                        f"Selecting next healthy candidate..."
                    )
                    fallback_history.append({
                        "provider": candidate["name"],
                        "provider_key": key,
                        "model": model,
                        "status_code": status,
                        "error": err_clean[:150],
                        "latency_ms": latency,
                        "category": cat,
                    })
                    last_error = err_clean
                    last_cat = cat

            # Final safety fallback to MockProvider if all candidates failed
            logger.info("Automatic Mode: All candidates failed; invoking MockProvider safety fallback.")
            t0 = time.perf_counter()
            mock_synthesis = self.gateway._mock_fallback.analyze(query_or_context, prompt)
            latency = round((time.perf_counter() - t0) * 1000, 1)

            return self._build_result(
                synthesis=mock_synthesis,
                provider_name="Mock Provider (Offline Fallback)",
                provider_key="mock",
                model="offline-deterministic-mock",
                latency_ms=latency,
                success=True,
                error=last_error,
                failure_category=last_cat,
                routing_mode="automatic",
                fallback_used=True,
                fallback_history=fallback_history,
            )

        # -----------------------------------------------------------
        # 3. FALLBACK MODE
        # -----------------------------------------------------------
        else:
            chain = self.get_candidate_chain("fallback", specific_key=specific_provider)
            fallback_history = []
            last_error = None
            last_cat = None

            for idx, candidate in enumerate(chain):
                key = candidate["key"]
                model = candidate.get("model", "default")
                provider = self.gateway.get_provider(key)
                if not provider:
                    continue

                # Respect rate limits and cooldown: skip candidate if currently throttled/in cooldown
                # unless it is the only remaining option before mock
                is_cooldown = self.health_registry.is_in_cooldown(key, model)
                has_next = idx < len(chain) - 1
                if is_cooldown and key != "mock" and has_next:
                    rem_sec = self.health_registry.get_or_create(key, model).cooldown_remaining_sec
                    logger.info(
                        f"Fallback Mode: Skipping [{key}] ({model}) in active cooldown ({rem_sec:.1f}s remaining)."
                    )
                    fallback_history.append({
                        "provider": candidate["name"],
                        "error": f"Skipped: Provider in active cooldown for {rem_sec:.1f}s",
                        "latency_ms": 0.0,
                        "category": "cooldown_skipped",
                    })
                    continue

                t0 = time.perf_counter()
                try:
                    logger.info(f"Fallback Mode: Attempting [{candidate['name']} ({key})]")
                    synthesis = provider.analyze(query_or_context, prompt)
                    latency = round((time.perf_counter() - t0) * 1000, 1)
                    self.health_registry.record_success(key, model, latency)

                    is_fallback = idx > 0 or len(fallback_history) > 0
                    return self._build_result(
                        synthesis=synthesis,
                        provider_name=candidate["name"],
                        provider_key=key,
                        model=model,
                        latency_ms=latency,
                        success=True,
                        error=None,
                        failure_category=None,
                        routing_mode="fallback",
                        fallback_used=is_fallback,
                        fallback_history=fallback_history,
                    )

                except Exception as e:
                    latency = round((time.perf_counter() - t0) * 1000, 1)
                    err_clean = self._sanitize_error_text(str(e))
                    cat, status = categorize_error(e)
                    self.health_registry.record_failure(
                        key, model, err_clean, latency, http_status=status, category=cat
                    )
                    logger.warning(
                        f"Fallback Mode candidate [{key}] failed after {latency}ms: {err_clean[:120]}. "
                        f"Failing over to next candidate in chain..."
                    )
                    fallback_history.append({
                        "provider": candidate["name"],
                        "provider_key": key,
                        "model": model,
                        "status_code": status,
                        "error": err_clean[:150],
                        "latency_ms": latency,
                        "category": cat,
                    })
                    last_error = err_clean
                    last_cat = cat

            # Safety baseline: MockProvider if every candidate failed
            logger.info("Fallback Mode: All chain candidates failed; invoking direct MockProvider fallback.")
            t0 = time.perf_counter()
            mock_synthesis = self.gateway._mock_fallback.analyze(query_or_context, prompt)
            latency = round((time.perf_counter() - t0) * 1000, 1)

            return self._build_result(
                synthesis=mock_synthesis,
                provider_name="Mock Provider (Offline Fallback)",
                provider_key="mock",
                model="offline-deterministic-mock",
                latency_ms=latency,
                success=True,
                error=last_error,
                failure_category=last_cat,
                routing_mode="fallback",
                fallback_used=True,
                fallback_history=fallback_history,
            )

    def _build_result(
        self,
        synthesis: str,
        provider_name: str,
        provider_key: str,
        model: str,
        latency_ms: float,
        success: bool,
        error: Optional[str],
        failure_category: Optional[str],
        routing_mode: str,
        fallback_used: bool,
        fallback_history: List[Dict[str, Any]],
        runtime: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Format consistent synthesis and structured authoritative telemetry response."""
        h_state = self.health_registry.get_health_state(provider_key, model)
        provider_status = "success" if success else (failure_category or ("cooldown" if h_state.get("is_in_cooldown") else "failed"))

        # Determine actual execution environment
        prov_obj = self.gateway.get_provider(provider_key) if hasattr(self.gateway, "get_provider") else None
        actual_runtime = runtime or resolve_runtime(provider=prov_obj, provider_key=provider_key, provider_name=provider_name)

        tel = create_authoritative_telemetry(
            provider_name=provider_name,
            provider_key=provider_key,
            model=model,
            routing_mode=routing_mode,
            runtime=actual_runtime,
            status=provider_status,
            latency_ms=latency_ms,
            fallback_used=fallback_used,
            fallback_history=fallback_history,
            error=error,
            failure_category=failure_category,
            health_state=h_state,
        )

        return {
            "synthesis": synthesis,
            "provider_name": tel["service"],
            "provider_key": provider_key,
            "service": tel["service"],
            "model": tel["model"],
            "model_used": model,
            "latency_ms": latency_ms,
            "success": success,
            "error": error,
            "runtime": actual_runtime,
            "route": tel["route"],
            "route_badge": tel["route_badge"],
            "fallback_used": fallback_used,
            "fallback_history": fallback_history,
            "fallback_sequence": tel["fallback_sequence"],
            "routing_telemetry": tel,
        }
