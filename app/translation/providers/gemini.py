"""
Google Gemini Translation Provider.
Reuses existing GEMINI_API_KEY and model settings for neural machine translation.
Preserves cryptographic hashes and handles errors safely.
"""

from typing import Optional
import httpx
from app.core.config import settings
from app.core.logging import get_logger
from app.translation.base import BaseTranslationProvider, compute_sha256
from app.translation.models import TranslationResult, TranslationStatus

logger = get_logger("translation.gemini")

TRANSLATION_SYSTEM_PROMPT = (
    "You are a professional intelligence linguist and translator. "
    "Translate the provided source text accurately and faithfully into English. "
    "Output ONLY the English translation without preamble, commentary, explanations, "
    "or markdown quotation marks."
)


class GeminiTranslationProvider(BaseTranslationProvider):
    """Translation provider utilizing configured Google Gemini endpoint."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: float = 15.0,
    ):
        self.api_key = api_key if api_key is not None else settings.GEMINI_API_KEY
        self.model = model or settings.GEMINI_MODEL or "gemini-2.5-flash"
        self.base_url = (base_url or settings.GEMINI_BASE_URL or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        self.timeout = timeout

    @property
    def provider_name(self) -> str:
        return "Google Gemini"

    @property
    def model_name(self) -> str:
        return self.model

    def is_available(self) -> bool:
        return bool(self.api_key and settings.GEMINI_ENABLED)

    def translate(
        self,
        text: str,
        source_language: str,
        target_language: str = "en",
    ) -> TranslationResult:
        orig_hash = compute_sha256(text)

        if not self.is_available():
            return TranslationResult(
                source_language=source_language,
                target_language=target_language,
                original_text=text,
                original_text_hash=orig_hash,
                translated_text=None,
                translated_text_hash=None,
                provider=self.provider_name,
                model=self.model_name,
                status=TranslationStatus.TRANSLATION_UNAVAILABLE.value,
                error_message="Gemini translation provider is disabled or missing API key.",
            )

        model_path = self.model[7:] if self.model.startswith("models/") else self.model
        url = f"{self.base_url}/models/{model_path}:generateContent?key={self.api_key}"

        prompt = f"Source Language: {source_language}\nTarget Language: {target_language}\n\nText to translate:\n{text}"
        payload = {
            "systemInstruction": {"parts": [{"text": TRANSLATION_SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 2048,
            },
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=payload)

            if resp.status_code == 200:
                data = resp.json()
                candidates = data.get("candidates", [])
                if candidates and "content" in candidates[0]:
                    parts = candidates[0]["content"].get("parts", [])
                    if parts:
                        translated_text = parts[0].get("text", "").strip()
                        trans_hash = compute_sha256(translated_text)
                        return TranslationResult(
                            source_language=source_language,
                            target_language=target_language,
                            original_text=text,
                            original_text_hash=orig_hash,
                            translated_text=translated_text,
                            translated_text_hash=trans_hash,
                            provider=self.provider_name,
                            model=self.model_name,
                            status=TranslationStatus.TRANSLATED.value,
                            error_message=None,
                        )

            err_msg = f"Gemini returned HTTP {resp.status_code}"
            logger.warning(f"Translation failed: {err_msg}")
            return TranslationResult(
                source_language=source_language,
                target_language=target_language,
                original_text=text,
                original_text_hash=orig_hash,
                translated_text=None,
                translated_text_hash=None,
                provider=self.provider_name,
                model=self.model_name,
                status=TranslationStatus.TRANSLATION_FAILED.value,
                error_message=err_msg,
            )
        except Exception as e:
            safe_err = str(e)
            if self.api_key and self.api_key in safe_err:
                safe_err = safe_err.replace(self.api_key, "[REDACTED]")
            logger.warning(f"Gemini translation exception: {safe_err}")
            return TranslationResult(
                source_language=source_language,
                target_language=target_language,
                original_text=text,
                original_text_hash=orig_hash,
                translated_text=None,
                translated_text_hash=None,
                provider=self.provider_name,
                model=self.model_name,
                status=TranslationStatus.TRANSLATION_FAILED.value,
                error_message=safe_err,
            )
