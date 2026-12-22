"""
Translation Provider Registry.
Manages provider lifecycle, runtime selection, and graceful fallback to offline MockProvider.
"""

from typing import Dict, Optional
from app.core.config import settings
from app.core.logging import get_logger
from app.translation.base import BaseTranslationProvider
from app.translation.providers.mock import MockTranslationProvider
from app.translation.providers.gemini import GeminiTranslationProvider
from app.translation.providers.openai_compatible import OpenAICompatibleTranslationProvider
from app.translation.providers.ollama import OllamaTranslationProvider

logger = get_logger("translation.registry")


class TranslationRegistry:
    """Registry coordinating available translation providers and active engine selection."""

    def __init__(self):
        self._providers: Dict[str, BaseTranslationProvider] = {}
        self._active_key: Optional[str] = None
        self._mock_fallback = MockTranslationProvider()
        self._initialize_default_providers()

    def _initialize_default_providers(self) -> None:
        """Instantiate translation providers using existing platform credentials."""
        # 1. Offline Mock Provider
        self._providers["mock"] = self._mock_fallback

        # 2. Google Gemini
        self._providers["gemini"] = GeminiTranslationProvider(
            api_key=settings.GEMINI_API_KEY,
            model=settings.GEMINI_MODEL,
            base_url=settings.GEMINI_BASE_URL,
            timeout=getattr(settings, "GEMINI_TIMEOUT", 15.0),
        )

        # 3. OpenRouter
        self._providers["openrouter"] = OpenAICompatibleTranslationProvider(
            base_url=settings.OPENROUTER_BASE_URL,
            api_key=settings.OPENROUTER_API_KEY,
            model=settings.OPENROUTER_MODEL,
            provider_name="OpenRouter",
            timeout=getattr(settings, "OPENROUTER_TIMEOUT", 15.0),
            extra_headers={"X-Title": "ODIN Operations"},
        )

        # 4. Generic OpenAI-Compatible
        self._providers["openai_compatible"] = OpenAICompatibleTranslationProvider(
            base_url=settings.OPENAI_COMPAT_BASE_URL,
            api_key=settings.OPENAI_COMPAT_API_KEY,
            model=settings.OPENAI_COMPAT_MODEL,
            provider_name="Generic OpenAI-Compatible",
            timeout=getattr(settings, "OPENAI_COMPAT_TIMEOUT", 15.0),
        )

        # 5. Ollama
        self._providers["ollama"] = OllamaTranslationProvider(
            base_url=settings.OLLAMA_CLOUD_BASE_URL,
            api_key=settings.OLLAMA_CLOUD_API_KEY,
            model=settings.OLLAMA_CLOUD_MODEL,
            timeout=getattr(settings, "OLLAMA_CLOUD_TIMEOUT", 20.0),
        )

    def register_provider(self, key: str, provider: BaseTranslationProvider) -> None:
        """Register or override a translation provider instance."""
        self._providers[key] = provider

    def get_provider(self, key: str) -> Optional[BaseTranslationProvider]:
        """Fetch provider by registration key."""
        return self._providers.get(key)

    def set_active_provider(self, key: str) -> None:
        """Explicitly set active provider key."""
        if key in self._providers:
            self._active_key = key
        else:
            raise KeyError(f"Translation provider '{key}' is not registered.")

    def reset_active_provider(self) -> None:
        """Reset manual override, reverting to dynamic resolution."""
        self._active_key = None

    def get_active_provider(self) -> BaseTranslationProvider:
        """
        Resolve the active translation provider:
        1. Explicitly set active key
        2. Configured settings key (TRANSLATION_PROVIDER)
        3. Configured live AI provider (Gemini, OpenRouter, OpenAI-compat) ONLY when
           settings.TRANSLATION_EXTERNAL_ENABLED is true (default false)
        4. Offline MockProvider fallback
        """
        if self._active_key and self._active_key in self._providers:
            return self._providers[self._active_key]

        conf_key = getattr(settings, "TRANSLATION_PROVIDER", None)
        if conf_key and conf_key in self._providers:
            prov = self._providers[conf_key]
            if prov.is_available():
                return prov

        # Dynamic selection of a LIVE provider from configured AI credentials is an external data transfer
        # (document text leaves this machine), so it requires explicit opt-in. A key being present for AI
        # synthesis is not consent to send ingested documents to a third party.
        if getattr(settings, "TRANSLATION_EXTERNAL_ENABLED", False):
            if settings.GEMINI_ENABLED and settings.GEMINI_API_KEY:
                gem = self._providers.get("gemini")
                if gem and gem.is_available():
                    return gem

            if settings.OPENROUTER_API_KEY:
                opr = self._providers.get("openrouter")
                if opr and opr.is_available():
                    return opr

            if settings.OPENAI_COMPAT_API_KEY:
                oac = self._providers.get("openai_compatible")
                if oac and oac.is_available():
                    return oac

        # Default air-gapped mock fallback
        return self._providers["mock"]


_global_registry: Optional[TranslationRegistry] = None


def get_translation_registry() -> TranslationRegistry:
    """Retrieve global singleton TranslationRegistry."""
    global _global_registry
    if _global_registry is None:
        _global_registry = TranslationRegistry()
    return _global_registry
