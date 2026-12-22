"""
Multilingual OSINT Data Models & Enums.
Defines supported languages, translation statuses, and cryptographic audit records.
"""

from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any


class TranslationStatus(str, Enum):
    """Authoritative lifecycle status of a machine translation record."""
    TRANSLATED = "TRANSLATED"
    TRANSLATION_UNAVAILABLE = "TRANSLATION_UNAVAILABLE"
    TRANSLATION_FAILED = "TRANSLATION_FAILED"
    NOT_REQUIRED = "NOT_REQUIRED"


class SupportedLanguage(str, Enum):
    """
    Explicitly supported languages for ODIN Operations.
    Target languages:
    1. Russian (ru)
    2. Simplified Chinese (zh)
    3. Arabic (ar)
    4. Persian / Farsi (fa)
    5. Dari (prs) / Undifferentiated Persian-Dari (fa/prs)
    6. Turkish (tr)
    Target/pivot language: English (en)
    """
    RUSSIAN = "ru"
    CHINESE = "zh"
    ARABIC = "ar"
    PERSIAN = "fa"
    DARI = "prs"
    PERSIAN_DARI = "fa/prs"
    TURKISH = "tr"
    ENGLISH = "en"
    UNKNOWN = "unknown"


@dataclass
class LanguageDetectionResult:
    """Lightweight deterministic language identification result."""
    language: str
    confidence: float
    script: str
    is_supported: bool
    notes: Optional[str] = None


@dataclass
class TranslationResult:
    """
    Cryptographically grounded machine translation result.
    Derived representation: original text remains authoritative.
    """
    source_language: str
    target_language: str
    original_text: str
    original_text_hash: str
    translated_text: Optional[str]
    translated_text_hash: Optional[str]
    provider: str
    model: Optional[str]
    status: str
    error_message: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
