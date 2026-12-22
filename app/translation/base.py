"""
Abstract Base Class for Multilingual Translation Providers.
Enforces standard translation signature, provenance hashing, and safe fallbacks.
"""

from abc import ABC, abstractmethod
import hashlib
from typing import Optional
from app.translation.models import TranslationResult, TranslationStatus


def compute_sha256(text: Optional[str]) -> str:
    """Deterministic SHA-256 hash computation."""
    if text is None:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class BaseTranslationProvider(ABC):
    """Abstract interface for all translation engines."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Identifying name of the translation provider."""
        pass

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Model identifier used for translation."""
        pass

    @abstractmethod
    def is_available(self) -> bool:
        """Check if provider is configured and operational."""
        pass

    @abstractmethod
    def translate(
        self,
        text: str,
        source_language: str,
        target_language: str = "en",
    ) -> TranslationResult:
        """
        Translate input text from source_language to target_language.
        Must preserve original text and generate SHA-256 provenance hashes.
        Never throws unhandled exceptions: returns failed/unavailable TranslationResult on errors.
        """
        pass
