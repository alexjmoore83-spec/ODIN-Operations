"""
Deterministic Language Detection Module for Multilingual OSINT.
Provides zero-dependency, deterministic script and lexical analysis for:
- Russian (ru)
- Simplified Chinese (zh)
- Arabic (ar)
- Persian / Farsi (fa)
- Dari (prs) / Undifferentiated Persian-Dari (fa/prs)
- Turkish (tr)
- English (en)

Enforces epistemic boundaries: avoids inventing distinctions between
mutually intelligible Persian varieties when regional markers are absent.
"""

import re
from typing import Optional, Tuple
from app.translation.models import SupportedLanguage, LanguageDetectionResult


# Unicode Ranges
RE_CYRILLIC = re.compile(r"[\u0400-\u04FF]")
RE_HAN = re.compile(r"[\u4E00-\u9FFF]")
RE_ARABIC_SCRIPT = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")
RE_LATIN = re.compile(r"[A-Za-z\u00C0-\u024F]")

# Specific Persian-only letters (absent in standard Arabic)
# پ (\u067E), چ (\u0686), ژ (\u0698), گ (\u06AF)
RE_PERSIAN_LETTERS = re.compile(r"[\u067E\u0686\u0698\u06AF]")
RE_FARSI_YEH_KAF = re.compile(r"[\u06CC\u06A9]")

# Specific Arabic markers (characteristic Arabic letters / definite article)
# ة (\u0629), ى (\u0649), standard Yeh with two dots ي (\u064A), Kaf ك (\u0643)
RE_ARABIC_CHARS = re.compile(r"[\u0629\u062B\u0630\u0636\u0638\u064A\u0643]")

# Lexical markers
DARI_LEXICAL_MARKERS = [
    "افغانستان", "کابل", "پوهنتون", "ولسوالی", "افغانی", "دری",
    "شاروالی", "هرات", "کندهار", "مزار شریف", "لوی درستیز", "ستره محکمه"
]

PERSIAN_IRAN_MARKERS = [
    "ایران", "تهران", "تومان", "ریال", "دانشگاه", "اصفهان", "شیراز",
    "جمهوری اسلامی", "سپاه", "بخشدار", "فرماندار", "مجلس شورای اسلامی"
]

PERSIAN_CORE_WORDS = [
    "است", "این", "برای", "با", "در", "که", "یک", "شد", "بود", "از",
    "کرد", "می", "خود", "وی", "ما", "آن", "بر", "تا", "باید", "هم"
]

ARABIC_CORE_WORDS = [
    "في", "من", "على", "إلى", "أن", "هذا", "التي", "الذي", "كان",
    "عن", "مع", "هذه", "قال", "تم", "بعد", "كل", "أو", "هو", "التي"
]

TURKISH_CHARS = re.compile(r"[ğĞıİşŞçÇöÖüÜ]")
TURKISH_EXCLUSIVE_CHARS = re.compile(r"[ğĞıİşŞ]")

TURKISH_WORDS = [
    "ve", "bir", "bu", "da", "de", "için", "ile", "ne", "gibi", "çok",
    "olan", "olarak", "tarafından", "bakanlığı", "türkiye", "açıklamada",
    "belirtildi", "etti", "ettiği", "ancak", "çünkü", "sonra", "kadar"
]

ENGLISH_COMMON_WORDS = [
    "the", "and", "of", "to", "in", "is", "that", "for", "it", "as",
    "was", "with", "be", "by", "on", "not", "he", "at", "this", "are"
]


def detect_language(text: Optional[str]) -> LanguageDetectionResult:
    """
    Lightweight deterministic language identification for target intelligence languages.
    Returns LanguageDetectionResult with ISO-639-1 code and explanatory notes where relevant.
    """
    if not text or not text.strip():
        return LanguageDetectionResult(
            language=SupportedLanguage.UNKNOWN.value,
            confidence=0.0,
            script="None",
            is_supported=False,
            notes="Empty or null text provided."
        )

    clean_text = text.strip()

    # Count script character occurrences
    cyrillic_count = len(RE_CYRILLIC.findall(clean_text))
    han_count = len(RE_HAN.findall(clean_text))
    arabic_script_count = len(RE_ARABIC_SCRIPT.findall(clean_text))
    latin_count = len(RE_LATIN.findall(clean_text))

    total_letters = cyrillic_count + han_count + arabic_script_count + latin_count
    if total_letters == 0:
        return LanguageDetectionResult(
            language=SupportedLanguage.UNKNOWN.value,
            confidence=0.0,
            script="Unknown",
            is_supported=False,
            notes="Text contains no recognizable alphabetical or ideographic characters."
        )

    # 1. Cyrillic -> Russian
    if cyrillic_count > 0 and (cyrillic_count / total_letters) >= 0.35:
        conf = min(0.99, 0.70 + (cyrillic_count / total_letters) * 0.29)
        return LanguageDetectionResult(
            language=SupportedLanguage.RUSSIAN.value,
            confidence=round(conf, 2),
            script="Cyrillic",
            is_supported=True,
            notes="Identified via Cyrillic script characteristics."
        )

    # 2. Han Ideographs -> Simplified Chinese
    if han_count > 0 and (han_count / total_letters) >= 0.25:
        conf = min(0.99, 0.75 + (han_count / total_letters) * 0.24)
        return LanguageDetectionResult(
            language=SupportedLanguage.CHINESE.value,
            confidence=round(conf, 2),
            script="Han",
            is_supported=True,
            notes="Identified via CJK Han ideographic script."
        )

    # 3. Arabic Script -> Arabic vs Persian (Farsi) vs Dari vs fa/prs
    if arabic_script_count > 0 and (arabic_script_count / total_letters) >= 0.35:
        return _classify_perso_arabic(clean_text, arabic_script_count, total_letters)

    # 4. Latin Script -> Turkish vs English vs Unknown Latin
    if latin_count > 0 and (latin_count / total_letters) >= 0.40:
        return _classify_latin(clean_text, latin_count, total_letters)

    return LanguageDetectionResult(
        language=SupportedLanguage.UNKNOWN.value,
        confidence=0.30,
        script="Mixed/Undetermined",
        is_supported=False,
        notes="Text did not meet decisive script thresholds for target languages."
    )


def _classify_perso_arabic(text: str, script_count: int, total_letters: int) -> LanguageDetectionResult:
    """
    Disambiguate Perso-Arabic text between Arabic, Persian (Farsi), Dari, and fa/prs.
    Preserves epistemic boundaries: avoids inventing distinctions if evidence is absent.
    """
    has_persian_letters = bool(RE_PERSIAN_LETTERS.search(text))
    has_farsi_yeh_kaf = bool(RE_FARSI_YEH_KAF.search(text))

    words = re.findall(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]+", text)
    word_set = set(words)

    dari_marker_hits = sum(1 for m in DARI_LEXICAL_MARKERS if m in text)
    iran_marker_hits = sum(1 for m in PERSIAN_IRAN_MARKERS if m in text)

    persian_word_hits = sum(1 for w in PERSIAN_CORE_WORDS if w in word_set)
    arabic_word_hits = sum(1 for w in ARABIC_CORE_WORDS if w in word_set)

    is_persian_branch = has_persian_letters or has_farsi_yeh_kaf or (persian_word_hits > arabic_word_hits)

    if not is_persian_branch and not dari_marker_hits and not iran_marker_hits:
        # Standard Arabic branch
        conf = 0.90 if arabic_word_hits > 0 else 0.80
        return LanguageDetectionResult(
            language=SupportedLanguage.ARABIC.value,
            confidence=conf,
            script="Arabic",
            is_supported=True,
            notes="Identified as Arabic script with standard Arabic orthography."
        )

    # Perso-Arabic Branch: Dari vs Persian vs fa/prs
    if dari_marker_hits > 0 and dari_marker_hits >= iran_marker_hits:
        return LanguageDetectionResult(
            language=SupportedLanguage.DARI.value,
            confidence=0.88,
            script="Arabic",
            is_supported=True,
            notes=f"Identified as Dari (Afghan Persian) via regional lexical markers ({dari_marker_hits} hits)."
        )

    if iran_marker_hits > 0:
        return LanguageDetectionResult(
            language=SupportedLanguage.PERSIAN.value,
            confidence=0.88,
            script="Arabic",
            is_supported=True,
            notes=f"Identified as Persian / Farsi via Iranian national/lexical markers ({iran_marker_hits} hits)."
        )

    if has_persian_letters or persian_word_hits > 0:
        # Undifferentiated Persian-Dari (fa/prs)
        return LanguageDetectionResult(
            language=SupportedLanguage.PERSIAN_DARI.value,
            confidence=0.85,
            script="Arabic",
            is_supported=True,
            notes=(
                "Persian-script / Dari-Persian undifferentiated (fa/prs). "
                "Text contains Perso-Arabic orthography without decisive Afghan or Iranian regional markers."
            )
        )

    # Fallback to Arabic if weak Persian indicators
    return LanguageDetectionResult(
        language=SupportedLanguage.ARABIC.value,
        confidence=0.75,
        script="Arabic",
        is_supported=True,
        notes="Defaulted to Arabic script."
    )


def _classify_latin(text: str, latin_count: int, total_letters: int) -> LanguageDetectionResult:
    """
    Disambiguate Latin text between Turkish, English, and undetermined Latin.
    """
    text_lower = text.lower()
    exclusive_turkish = len(TURKISH_EXCLUSIVE_CHARS.findall(text))
    all_turkish = len(TURKISH_CHARS.findall(text))

    words = re.findall(r"\b[a-zA-ZçÇğĞıİöÖşŞüÜ]+\b", text_lower)
    word_set = set(words)

    turkish_word_hits = sum(1 for w in TURKISH_WORDS if w in word_set)
    english_word_hits = sum(1 for w in ENGLISH_COMMON_WORDS if w in word_set)

    # Strong Turkish signal: exclusive Turkish letters (ğ, Ğ, ı, İ, ş, Ş) or high Turkish word hits
    if exclusive_turkish > 0 or (all_turkish >= 2 and turkish_word_hits > 0) or turkish_word_hits >= 2:
        return LanguageDetectionResult(
            language=SupportedLanguage.TURKISH.value,
            confidence=0.92 if exclusive_turkish > 0 else 0.82,
            script="Latin",
            is_supported=True,
            notes="Identified as Turkish via characteristic Turkish diacritics/lexicon."
        )

    # English signal: common English words or standard ASCII Latin
    if english_word_hits > 0 or (exclusive_turkish == 0 and all_turkish == 0):
        conf = 0.95 if english_word_hits > 0 else 0.75
        return LanguageDetectionResult(
            language=SupportedLanguage.ENGLISH.value,
            confidence=conf,
            script="Latin",
            is_supported=True,
            notes="Identified as English."
        )

    return LanguageDetectionResult(
        language=SupportedLanguage.UNKNOWN.value,
        confidence=0.50,
        script="Latin",
        is_supported=False,
        notes="Undetermined Latin script text."
    )
