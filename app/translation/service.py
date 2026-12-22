"""
Translation Service.
Coordinates language identification, cryptographic audit records, and translation persistence.
Strictly preserves immutable source documents: translations are stored separately as COMPUTED representations.
"""

from typing import Optional
from sqlalchemy.orm import Session

from app.database.models import Document, DocumentTranslation, utcnow
from app.core.logging import get_logger
from app.translation.models import (
    SupportedLanguage,
    TranslationStatus,
    LanguageDetectionResult,
    TranslationResult,
)
from app.translation.detector import detect_language
from app.translation.base import compute_sha256
from app.translation.registry import get_translation_registry

logger = get_logger("translation.service")


class TranslationService:
    """Core translation orchestration service."""

    def __init__(self, registry=None):
        self.registry = registry or get_translation_registry()

    def detect_language(self, text: Optional[str]) -> LanguageDetectionResult:
        """Identify language of given text."""
        return detect_language(text)

    def translate_text(
        self,
        text: str,
        source_language: Optional[str] = None,
        target_language: str = "en",
        provider_key: Optional[str] = None,
    ) -> TranslationResult:
        """
        Translate arbitrary text while guaranteeing cryptographic provenance.
        Never throws unhandled exceptions.
        """
        orig_hash = compute_sha256(text)

        # Detect source language if omitted
        if not source_language or source_language == SupportedLanguage.UNKNOWN.value:
            det = self.detect_language(text)
            source_language = det.language

        # If already in target language, translation is not required
        if source_language == target_language:
            return TranslationResult(
                source_language=source_language,
                target_language=target_language,
                original_text=text,
                original_text_hash=orig_hash,
                translated_text=text,
                translated_text_hash=orig_hash,
                provider="identity",
                model=None,
                status=TranslationStatus.NOT_REQUIRED.value,
                error_message=None,
            )

        # Resolve provider
        if provider_key:
            provider = self.registry.get_provider(provider_key)
            if not provider:
                return TranslationResult(
                    source_language=source_language,
                    target_language=target_language,
                    original_text=text,
                    original_text_hash=orig_hash,
                    translated_text=None,
                    translated_text_hash=None,
                    provider=provider_key,
                    model=None,
                    status=TranslationStatus.TRANSLATION_UNAVAILABLE.value,
                    error_message=f"Requested translation provider '{provider_key}' is not available.",
                )
        else:
            provider = self.registry.get_active_provider()

        try:
            return provider.translate(
                text=text,
                source_language=source_language,
                target_language=target_language,
            )
        except Exception as e:
            logger.warning(f"Unexpected provider error during translate: {e}")
            return TranslationResult(
                source_language=source_language,
                target_language=target_language,
                original_text=text,
                original_text_hash=orig_hash,
                translated_text=None,
                translated_text_hash=None,
                provider=provider.provider_name if provider else "unknown",
                model=provider.model_name if provider else None,
                status=TranslationStatus.TRANSLATION_FAILED.value,
                error_message=str(e),
            )

    def translate_document(
        self,
        session: Session,
        document: Document,
        force: bool = False,
        provider_key: Optional[str] = None,
        target_language: str = "en",
    ) -> Optional[DocumentTranslation]:
        """
        Translate a canonical Document and persist a DocumentTranslation record.
        Enforces:
        - Original document text is NEVER overwritten.
        - No new Evidence tokens or raw evidence records are created.
        - Existing records are updated (idempotent, no duplicate rows).
        """
        if not document or not document.text:
            return None

        doc_hash = document.content_hash or compute_sha256(document.text)

        # Detect language
        det = self.detect_language(document.text)
        src_lang = det.language

        # Update document language field if it was defaulted or unknown
        if src_lang != SupportedLanguage.UNKNOWN.value and document.language != src_lang:
            document.language = src_lang

        # If source language is English, translation to English is not required
        if src_lang == target_language:
            return None

        # Check for existing translation record
        existing = (
            session.query(DocumentTranslation)
            .filter_by(document_id=document.id, target_language=target_language)
            .first()
        )

        if existing and not force:
            # If text has not changed, reuse existing translation
            if existing.original_text_hash == doc_hash and existing.translation_status == TranslationStatus.TRANSLATED.value:
                return existing

        # Execute translation
        res = self.translate_text(
            text=document.text,
            source_language=src_lang,
            target_language=target_language,
            provider_key=provider_key,
        )

        # Update or create record
        if existing:
            existing.source_language = res.source_language
            existing.original_text_hash = res.original_text_hash
            existing.translated_text = res.translated_text
            existing.translated_text_hash = res.translated_text_hash
            existing.translation_provider = res.provider
            existing.translation_model = res.model
            existing.translation_status = res.status
            existing.error_message = res.error_message
            existing.updated_at = utcnow()
            record = existing
        else:
            record = DocumentTranslation(
                document_id=document.id,
                source_language=res.source_language,
                target_language=res.target_language,
                original_text_hash=res.original_text_hash,
                translated_text=res.translated_text,
                translated_text_hash=res.translated_text_hash,
                translation_provider=res.provider,
                translation_model=res.model,
                translation_status=res.status,
                error_message=res.error_message,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            session.add(record)

        try:
            session.flush()
        except Exception as e:
            logger.warning(f"Failed to flush translation record for doc #{document.id}: {e}")
            session.rollback()
            return None

        return record

    def process_document_on_ingest(
        self,
        session: Session,
        document: Document,
    ) -> Optional[DocumentTranslation]:
        """
        Safe non-blocking ingestion hook.
        Detects language and executes background translation if document is non-English.
        Zero-failure guarantee: any translation error or unavailability is caught safely.
        """
        try:
            if not document or not document.text:
                return None

            det = self.detect_language(document.text)
            if det.language != SupportedLanguage.ENGLISH.value and det.language != SupportedLanguage.UNKNOWN.value:
                document.language = det.language
                return self.translate_document(session=session, document=document, force=False)
            return None
        except Exception as e:
            logger.warning(f"Safe translation ingest hook caught exception for doc #{document.id if document else 'N/A'}: {e}")
            return None


_global_service: Optional[TranslationService] = None


def get_translation_service() -> TranslationService:
    """Retrieve global singleton TranslationService."""
    global _global_service
    if _global_service is None:
        _global_service = TranslationService()
    return _global_service
