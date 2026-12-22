"""
Ollama Translation Provider.
Supports local Ollama or Ollama Cloud endpoints via OpenAI-compatible /v1/chat/completions or /api/chat.
Preserves cryptographic hashes and handles errors safely.
"""

from typing import Optional
import httpx
from app.core.config import settings
from app.core.logging import get_logger
from app.translation.base import BaseTranslationProvider, compute_sha256
from app.translation.models import TranslationResult, TranslationStatus

logger = get_logger("translation.ollama")

TRANSLATION_SYSTEM_PROMPT = (
    "You are a professional intelligence linguist and translator. "
    "Translate the provided source text accurately and faithfully into English. "
    "Output ONLY the English translation without preamble, commentary, explanations, "
    "or markdown quotation marks."
)


class OllamaTranslationProvider(BaseTranslationProvider):
    """Translation provider using local Ollama or Ollama Cloud."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 20.0,
    ):
        self.base_url = (base_url or settings.OLLAMA_CLOUD_BASE_URL or "http://localhost:11434/v1").rstrip("/")
        self.model = model or settings.OLLAMA_CLOUD_MODEL or "llama3.2"
        self.api_key = api_key if api_key is not None else settings.OLLAMA_CLOUD_API_KEY
        self.timeout = timeout

    @property
    def provider_name(self) -> str:
        return "Ollama"

    @property
    def model_name(self) -> str:
        return self.model

    def is_available(self) -> bool:
        return bool(self.base_url)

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
                error_message="Ollama endpoint is unconfigured.",
            )

        endpoint = f"{self.base_url}/chat/completions" if "/v1" in self.base_url else f"{self.base_url}/v1/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        prompt = f"Source Language: {source_language}\nTarget Language: {target_language}\n\nText to translate:\n{text}"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": TRANSLATION_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
            "stream": False,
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

            err_msg = f"Ollama returned HTTP {resp.status_code}"
            logger.warning(f"Ollama translation failed: {err_msg}")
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
            logger.warning(f"Ollama translation exception: {e}")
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
                error_message=str(e),
            )
