"""
AI Provider Gateway & Multi-Provider Manager.
Coordinates execution across multiple simultaneous AI synthesis providers:
- Google Gemini API
- OpenRouter API
- Ollama Cloud / Remote Ollama
- Generic OpenAI-Compatible endpoints
- MockProvider (100% offline air-gapped fallback)

Supports Specific, Automatic, and Priority Fallback routing modes.
Enforces zero-crash resilience against timeouts, rate limits (429), and HTTP errors.
Zero credential disclosure: API keys are never returned in metadata or logged.
"""

from typing import Dict, List, Any, Optional
import time

from app.core.config import settings
from app.core.logging import get_logger
from app.ai.base import AIProvider
from app.ai.mock import MockProvider
from app.ai.gemini import GeminiProvider
from app.ai.openai_compatible import OpenAICompatibleProvider
from app.ai.nvidia import NvidiaProvider
from app.ai.routing.router import MultiProviderRouter
from app.ai.routing.health import ProviderHealthRegistry
from app.ai.routing.capabilities import CapabilityRegistry

logger = get_logger("ai.gateway")


class AIProviderGateway:
    """
    Central gateway managing provider lifecycle, independent connection verification,
    and resilient failover routing across Specific, Automatic, and Fallback policies.
    """

    def __init__(self):
        self._providers: Dict[str, AIProvider] = {}
        self._mock_fallback = MockProvider()
        self._initialize_providers()
        self.health_registry = ProviderHealthRegistry()
        self.capability_registry = CapabilityRegistry()
        self.router = MultiProviderRouter(
            gateway=self,
            health_registry=self.health_registry,
            capability_registry=self.capability_registry,
        )

    def _initialize_providers(self) -> None:
        """Instantiate configured providers based on active settings."""
        # 1. Mock Provider
        self._providers["mock"] = self._mock_fallback

        # 2. Google Gemini
        self._providers["gemini"] = GeminiProvider(
            api_key=settings.GEMINI_API_KEY,
            model=settings.GEMINI_MODEL,
            base_url=settings.GEMINI_BASE_URL,
            temperature=settings.GEMINI_TEMPERATURE,
            max_output_tokens=settings.GEMINI_MAX_TOKENS,
            timeout=settings.GEMINI_TIMEOUT,
        )

        # 3. OpenRouter
        self._providers["openrouter"] = OpenAICompatibleProvider(
            base_url=settings.OPENROUTER_BASE_URL,
            api_key=settings.OPENROUTER_API_KEY,
            model=settings.OPENROUTER_MODEL,
            temperature=settings.OPENROUTER_TEMPERATURE,
            max_tokens=settings.OPENROUTER_MAX_TOKENS,
            timeout=settings.OPENROUTER_TIMEOUT,
            extra_headers={"X-Title": "ODIN Operations"},
            provider_name="OpenRouter",
        )

        # 4. Ollama Cloud
        self._providers["ollama_cloud"] = OpenAICompatibleProvider(
            base_url=settings.OLLAMA_CLOUD_BASE_URL,
            api_key=settings.OLLAMA_CLOUD_API_KEY,
            model=settings.OLLAMA_CLOUD_MODEL,
            temperature=settings.OLLAMA_CLOUD_TEMPERATURE,
            max_tokens=settings.OLLAMA_CLOUD_MAX_TOKENS,
            timeout=settings.OLLAMA_CLOUD_TIMEOUT,
            provider_name="Ollama Cloud",
        )

        # 5. Generic OpenAI-Compatible
        self._providers["openai_compatible"] = OpenAICompatibleProvider(
            base_url=settings.OPENAI_COMPAT_BASE_URL,
            api_key=settings.OPENAI_COMPAT_API_KEY,
            model=settings.OPENAI_COMPAT_MODEL,
            temperature=settings.OPENAI_COMPAT_TEMPERATURE,
            max_tokens=settings.OPENAI_COMPAT_MAX_TOKENS,
            timeout=settings.OPENAI_COMPAT_TIMEOUT,
            provider_name="Generic OpenAI-Compatible",
        )

        # 6. NVIDIA NIM / API (Official OpenAI-Compatible)
        self._providers["nvidia"] = NvidiaProvider(
            base_url=settings.NVIDIA_BASE_URL,
            api_key=settings.NVIDIA_API_KEY,
            model=settings.NVIDIA_MODEL,
            temperature=settings.NVIDIA_TEMPERATURE,
            max_tokens=settings.NVIDIA_MAX_TOKENS,
            timeout=settings.NVIDIA_TIMEOUT,
        )

    def get_provider(self, key: str) -> Optional[AIProvider]:
        """Retrieve a specific provider by key."""
        return self._providers.get(key)

    def get_provider_manifest(self) -> List[Dict[str, Any]]:
        """Return safe manifest of all registered providers and their current status."""
        return [
            {
                "key": "gemini",
                "name": "Google Gemini",
                "enabled": settings.GEMINI_ENABLED,
                "priority": settings.GEMINI_PRIORITY,
                "base_url": settings.GEMINI_BASE_URL,
                "model": settings.GEMINI_MODEL,
                "has_api_key": bool(settings.GEMINI_API_KEY),
                "timeout": settings.GEMINI_TIMEOUT,
            },
            {
                "key": "openrouter",
                "name": "OpenRouter",
                "enabled": settings.OPENROUTER_ENABLED,
                "priority": settings.OPENROUTER_PRIORITY,
                "base_url": settings.OPENROUTER_BASE_URL,
                "model": settings.OPENROUTER_MODEL,
                "has_api_key": bool(settings.OPENROUTER_API_KEY),
                "timeout": settings.OPENROUTER_TIMEOUT,
            },
            {
                "key": "ollama_cloud",
                "name": "Ollama Cloud",
                "enabled": settings.OLLAMA_CLOUD_ENABLED,
                "priority": settings.OLLAMA_CLOUD_PRIORITY,
                "base_url": settings.OLLAMA_CLOUD_BASE_URL,
                "model": settings.OLLAMA_CLOUD_MODEL,
                "has_api_key": bool(settings.OLLAMA_CLOUD_API_KEY),
                "timeout": settings.OLLAMA_CLOUD_TIMEOUT,
            },
            {
                "key": "openai_compatible",
                "name": "Generic OpenAI-Compatible",
                "enabled": settings.OPENAI_COMPAT_ENABLED,
                "priority": settings.OPENAI_COMPAT_PRIORITY,
                "base_url": settings.OPENAI_COMPAT_BASE_URL,
                "model": settings.OPENAI_COMPAT_MODEL,
                "has_api_key": bool(settings.OPENAI_COMPAT_API_KEY),
                "timeout": settings.OPENAI_COMPAT_TIMEOUT,
            },
            {
                "key": "nvidia",
                "name": "NVIDIA",
                "enabled": settings.NVIDIA_ENABLED,
                "priority": settings.NVIDIA_PRIORITY,
                "base_url": settings.NVIDIA_BASE_URL,
                "model": settings.NVIDIA_MODEL,
                "has_api_key": bool(settings.NVIDIA_API_KEY),
                "timeout": settings.NVIDIA_TIMEOUT,
            },
            {
                "key": "mock",
                "name": "Mock Provider (Offline Demo)",
                "enabled": settings.MOCK_ENABLED,
                "priority": settings.MOCK_PRIORITY,
                "base_url": "N/A (Local In-Memory)",
                "model": "offline-deterministic-mock",
                "has_api_key": True,
                "timeout": 0.0,
            },
        ]

    def test_provider(self, key: str) -> Dict[str, Any]:
        """Test a single provider independently."""
        provider = self.get_provider(key)
        if not provider:
            return {
                "success": False,
                "latency_ms": 0.0,
                "message": f"Provider '{key}' not registered.",
                "model": None,
            }
        return provider.connection_test()

    @property
    def providers(self) -> Dict[str, AIProvider]:
        return self._providers

    @providers.setter
    def providers(self, val: Dict[str, AIProvider]):
        self._providers = val

    def test_all_providers(self) -> Dict[str, Dict[str, Any]]:
        """Run connectivity tests across all registered providers."""
        results = {}
        for item in self.get_provider_manifest():
            key = item["key"]
            results[key] = self.test_provider(key)
        return results

    def test_all_connections(self) -> Dict[str, Dict[str, Any]]:
        """Run connectivity tests across all registered providers."""
        return self.test_all_providers()

    def list_models(self, provider_key: str = "openrouter") -> Dict[str, Any]:
        """Fetch available models for a registered provider."""
        provider = self.get_provider(provider_key)
        if not provider:
            return {
                "success": False,
                "models": [],
                "total": 0,
                "error": f"Provider '{provider_key}' not registered.",
            }
        if hasattr(provider, "list_models"):
            return provider.list_models()
        return {
            "success": False,
            "models": [],
            "total": 0,
            "error": f"Provider '{provider_key}' does not support model discovery.",
        }

    def get_candidate_chain(
        self,
        mode: str,
        specific_key: Optional[str] = None,
        specific_model: Optional[str] = None,
        required_capability: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Determine candidate provider chain ordered by policy."""
        return self.router.get_candidate_chain(
            mode=mode,
            specific_key=specific_key,
            specific_model=specific_model,
            required_capability=required_capability,
        )

    def _get_candidate_chain(
        self,
        mode: str,
        specific_key: Optional[str] = None,
        specific_model: Optional[str] = None,
        required_capability: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Determine candidate provider chain ordered by policy."""
        return self.get_candidate_chain(
            mode=mode,
            specific_key=specific_key,
            specific_model=specific_model,
            required_capability=required_capability,
        )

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
        Synthesize response using the configured provider routing policy.
        Guarantees resilient routing across Specific, Automatic, and Fallback modes.
        """
        return self.router.synthesize(
            query_or_context=query_or_context,
            prompt=prompt,
            mode=mode,
            specific_provider=specific_provider,
            specific_model=specific_model,
            required_capability=required_capability,
        )

    def get_health_registry(self) -> ProviderHealthRegistry:
        """Retrieve gateway provider health registry."""
        return self.health_registry

    def get_health_state(self, provider_key: str, model: Optional[str] = None) -> Dict[str, Any]:
        """Retrieve operational health state for a provider target."""
        return self.health_registry.get_health_state(provider_key, model)


# Global singleton instance
_gateway_instance: Optional[AIProviderGateway] = None


def get_ai_gateway() -> AIProviderGateway:
    """Retrieve global AI Provider Gateway instance."""
    global _gateway_instance
    if _gateway_instance is None:
        _gateway_instance = AIProviderGateway()
    return _gateway_instance


def reload_ai_gateway() -> AIProviderGateway:
    """Reinitialize gateway following configuration changes."""
    global _gateway_instance
    _gateway_instance = AIProviderGateway()
    return _gateway_instance
