"""
Deterministic Mock Translation Provider.
Operates 100% offline without external network or API keys.
Guarantees reproducible translation records, cryptographic hashes, and configurable failure modes.
"""

from typing import Optional, Dict
from app.translation.base import BaseTranslationProvider, compute_sha256
from app.translation.models import TranslationResult, TranslationStatus


# Deterministic test phrase dictionary
KNOWN_TRANSLATIONS: Dict[str, str] = {
    # Russian
    "Министерство иностранных дел РФ сделало заявление о безопасности.": (
        "The foreign ministry made a statement on security."
    ),
    "Министерство иностранных дел РФ сделало заявление.": (
        "The foreign ministry made a statement."
    ),
    "Российские исследователи опубликовали отчет по кибербезопасности.": (
        "Russian researchers published a cybersecurity report."
    ),
    # Chinese
    "外交部发言人就有关问题答记者问并阐述中方立场。": (
        "Foreign Ministry spokesperson answers journalists' questions regarding relevant issues and elaborates China's position."
    ),
    "外交部发言人就有关问题答记者问": (
        "Foreign Ministry spokesperson answers journalists' questions regarding relevant issues."
    ),
    # Arabic
    "أعلنت وزارة الخارجية عن بيان رسمي اليوم بشأن التطورات.": (
        "The foreign ministry announced an official statement today regarding the developments."
    ),
    "أعلنت وزارة الخارجية عن بيان رسمي اليوم": (
        "The foreign ministry announced an official statement today."
    ),
    # Persian
    "وزارت امور خارجه ایران در تهران بیانیه ای درباره مذاکرات هسته ای صادر کرد.": (
        "The foreign ministry in Tehran issued a statement regarding the nuclear negotiations."
    ),
    "وزارت امور خارجه ایران در تهران بیانیه ای صادر کرد": (
        "The foreign ministry in Tehran issued a statement."
    ),
    # Dari
    "وزارت امور خارجه افغانستان در کابل در مورد امنیت ولسوالی های سرحدی گزارش داد.": (
        "The foreign ministry in Kabul reported on the security of border districts."
    ),
    "وزارت امور خارجه افغانستان در کابل ولسوالی پوهنتون": (
        "The foreign ministry in Kabul university district."
    ),
    # Undifferentiated Persian-Dari
    "گزارش جدید درباره تحولات اخیر و پیشرفت های حاصل شده منتشر گردید.": (
        "A new report regarding recent developments and achieved progress was published."
    ),
    # Turkish
    "Dışişleri Bakanlığı tarafından yapılan açıklamada görüşmelerin devam ettiği belirtildi.": (
        "In the statement made by the foreign ministry, it was stated that negotiations were continuing."
    ),
    "Dışişleri Bakanlığı tarafından yapılan açıklamada, görüşmelerin devam ettiği belirtildi": (
        "In a statement made by the foreign ministry, it was stated that negotiations were continuing."
    ),
}


class MockTranslationProvider(BaseTranslationProvider):
    """
    Offline deterministic translation provider for testing and air-gapped environments.
    """

    def __init__(
        self,
        simulate_failure: bool = False,
        simulate_unavailable: bool = False,
        custom_dictionary: Optional[Dict[str, str]] = None,
    ):
        self.simulate_failure = simulate_failure
        self.simulate_unavailable = simulate_unavailable
        self.custom_dictionary = custom_dictionary or {}

    @property
    def provider_name(self) -> str:
        return "MockProvider"

    @property
    def model_name(self) -> str:
        return "offline-deterministic-mock-v1"

    def is_available(self) -> bool:
        return not self.simulate_unavailable

    def translate(
        self,
        text: str,
        source_language: str,
        target_language: str = "en",
    ) -> TranslationResult:
        orig_hash = compute_sha256(text)

        # 1. Simulate unavailable provider
        if self.simulate_unavailable:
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
                error_message="Translation provider is offline or unconfigured.",
            )

        # 2. Simulate translation failure
        if self.simulate_failure:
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
                error_message="Simulated translation failure in MockProvider.",
            )

        # 3. Successful deterministic translation
        translated: Optional[str] = None
        clean_text = text.strip()

        if clean_text in self.custom_dictionary:
            translated = self.custom_dictionary[clean_text]
        elif clean_text in KNOWN_TRANSLATIONS:
            translated = KNOWN_TRANSLATIONS[clean_text]
        else:
            # Fallback deterministic transformation
            translated = f"[Translated from {source_language}]: {clean_text}"

        trans_hash = compute_sha256(translated)

        return TranslationResult(
            source_language=source_language,
            target_language=target_language,
            original_text=text,
            original_text_hash=orig_hash,
            translated_text=translated,
            translated_text_hash=trans_hash,
            provider=self.provider_name,
            model=self.model_name,
            status=TranslationStatus.TRANSLATED.value,
            error_message=None,
            metadata={"deterministic_mock": True},
        )
