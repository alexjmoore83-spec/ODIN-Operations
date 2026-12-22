"""
OpenAI-Compatible Translation Provider.
Supports OpenRouter, NVIDIA, and Generic OpenAI-compatible endpoints using standard /chat/completions.
Preserves cryptographic hashes and handles errors safely.
"""

from typing import Optional, Dict
import httpx
from app.core.config import settings
from app.core.logging import get_logger
from app.translation.base import BaseTranslationProvider, compute_sha256
from app.translation.models import TranslationResult, TranslationStatus

logger = get_logger("translation.openai_compat")

TRANSLATION_SYSTEM_PROMPT = (
    "You are a professional intelligence linguist and translator. "
    "Translate the provided source text accurately and faithfully into English. "
    "Output ONLY the English translation without preamble, commentary, explanations, "
    "or markdown quotation marks."
)


class OpenAICompatibleTranslationProvider(BaseTranslationProvider):
    """Translation provider using OpenAI-compatible /chat/completions endpoints."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        provider_name: str = "OpenAI-Compatible",
        timeout: float = 15.0,
        extra_headers: Optional[Dict[str, str]] = None,
    ):
        self.base_url = (base_url or settings.OPENROUTER_BASE_URL or "https://openrouter.ai/api/v1").rstrip("/")
        self.api_key = api_key if api_key is not None else settings.OPENROUTER_API_KEY
        self.model = model or settings.OPENROUTER_MODEL or "meta-llama/llama-3.3-70b-instruct"
        self._provider_name = provider_name
        self.timeout = timeout
        self.extra_headers = extra_headers or {}

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def model_name(self) -> str:
        return self.model

    def is_available(self) -> bool:
        return bool(self.api_key and self.base_url)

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
                error_message=f"{self.provider_name} translation provider is unconfigured or missing API key.",
            )

        endpoint = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        prompt = f"Source Language: {source_language}\nTarget Language: {target_language}\n\nText to translate:\n{text}"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": TRANSLATION_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 2048,
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(endpoint, json=payload, headers=headers)

            if resp.status_code == 200:
                data = resp.json()
                choices = data.get("choices", [])
                if choices and "message" in choices[0]:
                    translated_text = choices[0]["message"].get("content", "").strip()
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

            err_msg = f"{self.provider_name} returned HTTP {resp.status_code}"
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
            logger.warning(f"{self.provider_name} translation exception: {safe_err}")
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
