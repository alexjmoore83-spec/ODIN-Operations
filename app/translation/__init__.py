"""
Multilingual OSINT and Machine Translation Package.
Provides deterministic language detection, provider-agnostic translation,
cryptographic provenance tracking, and original-source preservation.
"""

from app.translation.models import (
    TranslationStatus,
    SupportedLanguage,
    LanguageDetectionResult,
    TranslationResult,
)
from app.translation.detector import detect_language
from app.translation.base import BaseTranslationProvider, compute_sha256
from app.translation.registry import TranslationRegistry, get_translation_registry
from app.translation.service import TranslationService, get_translation_service

__all__ = [
    "TranslationStatus",
    "SupportedLanguage",
    "LanguageDetectionResult",
    "TranslationResult",
    "detect_language",
    "BaseTranslationProvider",
    "compute_sha256",
    "TranslationRegistry",
    "get_translation_registry",
    "TranslationService",
    "get_translation_service",
]
