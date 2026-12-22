"""
Matching-only text normalization, transliteration and cross-script name keys.

Everything here produces *derived keys* for comparing strings (claim matching, narrative clustering,
entity matching). It must NEVER be used to replace or store over the original text: all functions are
pure, return new strings and never mutate their input.

Honest limits
-------------
* Folding is lossy by design (diacritics, Arabic letter variants, Urdu heh variants, Chinese variants
  are merged), so two different words can collide. Use the keys for candidate retrieval, then verify.
* Traditional->Simplified Chinese mapping uses the small built-in pair table from ``language.py`` plus
  a handful of extra one-way mappings (~150 characters total). A full converter such as OpenCC is NOT
  used; characters outside the table are left unchanged. No word segmentation is performed.
* Transliteration is approximate and rule-based: Arabic-script output is a consonant skeleton with
  long vowels guessed from matres lectionis (و ي ا); Devanagari uses a rough inherent-vowel rule;
  Cyrillic uses a simple BGN-like table. Chinese is returned unchanged (pinyin is NOT supported).
* ``name_skeleton`` is a blocking key, not an identity decision. It deliberately merges some sounds
  (see its docstring) and will both over-merge and miss some spellings.
"""

from __future__ import annotations

import re
import unicodedata

from app.integrity.language import ZH_PAIRS, _char_script

METHOD_VERSION = "norm-v1"

# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

_ZERO_WIDTH = dict.fromkeys(
    map(ord, "\u200b\u200d\u2060\ufeff\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u00ad\u180e"),
    None,
)
_ZWNJ = "\u200c"

_DIGITS: dict[int, str] = {}
for _zero in (0x0660, 0x06F0, 0x0966):  # Arabic-Indic, Extended Arabic-Indic (Persian/Urdu), Devanagari
    for _i in range(10):
        _DIGITS[_zero + _i] = str(_i)

_ARABIC_PUNCT = {ord("،"): ",", ord("؛"): ";", ord("؟"): "?", ord("۔"): "."}

# Arabic-script folds by language family. Alef/hamza seats are handled by NFD + mark removal.
_ARABIC_COMMON = {ord("\u0671"): "\u0627", ord("\u0672"): "\u0627", ord("\u0673"): "\u0627", ord("\u0640"): None}
_ARABIC_TARGET_CHARS = {
    "ar": {"\u06cc": "\u064a", "\u0649": "\u064a", "\u06d2": "\u064a", "\u06d3": "\u064a", "\u06a9": "\u0643",
           "\u0629": "\u0647", "\u06c1": "\u0647", "\u06c2": "\u0647", "\u06c3": "\u0647", "\u06be": "\u0647", "\u06c0": "\u0647"},
    "fa": {"\u064a": "\u06cc", "\u0649": "\u06cc", "\u06d2": "\u06cc", "\u06d3": "\u06cc", "\u0643": "\u06a9",
           "\u0629": "\u0647", "\u06c1": "\u0647", "\u06c2": "\u0647", "\u06c3": "\u0647", "\u06be": "\u0647", "\u06c0": "\u0647"},
    "ur": {"\u064a": "\u06cc", "\u0649": "\u06cc", "\u0643": "\u06a9", "\u06d3": "\u06d2",
           "\u0647": "\u06c1", "\u0629": "\u06c1", "\u06c2": "\u06c1", "\u06c3": "\u06c1", "\u06be": "\u06c1", "\u06c0": "\u06c1"},
}
_ARABIC_TARGET: dict[str, dict[int, str]] = {
    k: {ord(a): b for a, b in v.items()} for k, v in _ARABIC_TARGET_CHARS.items()
}

_LATIN_SPECIAL = {ord("ı"): "i", ord("ø"): "o", ord("æ"): "ae", ord("œ"): "oe", ord("ł"): "l", ord("đ"): "d",
                  ord("ð"): "d", ord("þ"): "th", ord("ħ"): "h"}

_T2S = {t: s for s, t in ZH_PAIRS}
# One-way extras: these Simplified forms also occur in Traditional text, so they are excluded from the
# language-ID table but are still safe targets for matching.
_T2S.update({"後": "后", "裡": "里", "裏": "里", "臺": "台", "颱": "台", "雲": "云", "髮": "发", "佈": "布",
             "乾": "干", "幹": "干", "準": "准", "餘": "余", "係": "系", "繫": "系", "鬆": "松", "範": "范",
             "鬥": "斗", "衝": "冲", "誌": "志", "徵": "征", "隻": "只", "麵": "面", "劃": "划"})
_T2S_TABLE = {ord(t): s for t, s in _T2S.items()}

_NUKTA = "\u093c"


def _base(language: str) -> str:
    return (language or "und").split("-")[0].lower()


def _is_arabic_letter(ch: str) -> bool:
    return _char_script(ch) == "Arabic"


# ---------------------------------------------------------------------------
# normalize_for_matching
# ---------------------------------------------------------------------------


def normalize_for_matching(text: str, language: str) -> str:
    """Return a folded matching key for ``text``; the input string is never modified.

    All languages: NFKC, zero-width/bidi controls removed, ZWNJ -> space next to Arabic-script letters
    (Persian/Urdu morpheme boundary) and removed elsewhere, casefold, Arabic-Indic/Persian/Devanagari
    digits -> ASCII, Arabic punctuation -> ASCII, whitespace collapsed.
    Script-specific folds are applied to characters of that script whatever ``language`` says (text is
    often mixed); ``language`` only selects the Arabic-script target letters (ar vs fa vs ur).
    """
    if text is None:
        return ""
    s = unicodedata.normalize("NFKC", str(text))
    if _ZWNJ in s:
        out = []
        for i, ch in enumerate(s):
            if ch == _ZWNJ:
                prev = s[i - 1] if i else ""
                nxt = s[i + 1] if i + 1 < len(s) else ""
                out.append(" " if (_is_arabic_letter(prev) or _is_arabic_letter(nxt)) else "")
            else:
                out.append(ch)
        s = "".join(out)
    s = s.translate(_ZERO_WIDTH).casefold().translate(_DIGITS).translate(_ARABIC_PUNCT)

    # Decompose; drop Latin/Greek diacritics, Devanagari nukta, Arabic tashkeel and hamza/madda marks.
    kept = []
    prev_script = None
    for ch in unicodedata.normalize("NFD", s):
        o = ord(ch)
        if ch == _NUKTA or 0x064B <= o <= 0x065F or o == 0x0670 or 0x06D6 <= o <= 0x06ED:
            continue
        if unicodedata.combining(ch):
            if prev_script in ("Latin", "Greek"):
                continue
            kept.append(ch)
            continue
        prev_script = _char_script(ch)
        kept.append(ch)
    s = unicodedata.normalize("NFC", "".join(kept))

    s = s.translate(_LATIN_SPECIAL)
    s = s.replace("ё", "е")
    s = s.replace("\u0901", "\u0902")  # chandrabindu -> anusvara
    if any(_is_arabic_letter(ch) for ch in s):
        target = _ARABIC_TARGET.get(_base(language), _ARABIC_TARGET["ar"])
        s = s.translate(_ARABIC_COMMON).translate(target)
    s = s.translate(_T2S_TABLE)
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------
# Transliteration
# ---------------------------------------------------------------------------

_CYR_RU = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya", "і": "i", "ї": "yi", "є": "ye", "ґ": "g", "'": "", "’": "",
}
_CYR_UK = {**_CYR_RU, "г": "h", "и": "y", "і": "i", "ї": "yi", "є": "ye", "ґ": "g"}

_GREEK = {
    "α": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th", "ι": "i", "κ": "k",
    "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p", "ρ": "r", "σ": "s", "ς": "s", "τ": "t",
    "υ": "y", "φ": "f", "χ": "ch", "ψ": "ps", "ω": "o",
}

_AR_CONS = {
    "ء": "'", "أ": "a", "إ": "i", "آ": "a", "ٱ": "a", "ؤ": "'", "ئ": "'", "ب": "b", "پ": "p", "ت": "t",
    "ٹ": "t", "ث": "th", "ج": "j", "چ": "ch", "ح": "h", "خ": "kh", "د": "d", "ڈ": "d", "ذ": "dh", "ر": "r",
    "ڑ": "r", "ز": "z", "ژ": "zh", "س": "s", "ش": "sh", "ص": "s", "ض": "d", "ط": "t", "ظ": "z", "ع": "'",
    "غ": "gh", "ف": "f", "ق": "q", "ك": "k", "ک": "k", "گ": "g", "ل": "l", "م": "m", "ن": "n", "ں": "n",
    "ه": "h", "ہ": "h", "ھ": "h", "ة": "a", "ۀ": "e", "ے": "e", "ۓ": "e", "ى": "a",
    "\u064e": "a", "\u0650": "i", "\u064f": "u",  # fatha, kasra, damma when present
}
# Persian/Urdu pronounce these Arabic letters differently.
_AR_CONS_FA = {"ث": "s", "ذ": "z", "ض": "z", "ظ": "z", "ص": "s", "ط": "t", "ق": "gh"}

_DEV_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h",
}
_DEV_NUKTA = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "फ": "f", "ड": "r", "ढ": "rh"}
_DEV_VOWELS = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ii", "उ": "u", "ऊ": "uu", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au"}
_DEV_MATRAS = {"ा": "aa", "ि": "i", "ी": "ii", "ु": "u", "ू": "uu", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au"}
_DEV_OTHER = {"ं": "n", "ँ": "n", "ः": "h", "ॐ": "om"}
_VIRAMA = "\u094d"


def _match_case(src: str, out: str) -> str:
    return out[:1].upper() + out[1:] if src.isupper() and out else out


def _translit_arabic_char(s: str, i: int, fa_like: bool) -> str:
    ch = s[i]
    prev_letter = i > 0 and _is_arabic_letter(s[i - 1])
    if ch in "اأآٱ":
        return "a"
    if ch == "و":
        return ("v" if fa_like else "w") if not prev_letter else "u"
    if ch in "يی":
        return "y" if not prev_letter else "i"
    if fa_like and ch in _AR_CONS_FA:
        return _AR_CONS_FA[ch]
    if ch in _AR_CONS:
        return _AR_CONS[ch]
    if ch == "\u0640" or ch == "\u0651" or ch == "\u0652" or 0x064B <= ord(ch) <= 0x065F:
        return ""
    return ch


def _translit_devanagari(s: str, i: int) -> tuple[str, int]:
    """Transliterate a run starting at s[i]; returns (latin, next_index)."""
    ch = s[i]
    if ch in _DEV_CONS:
        j = i + 1
        out = _DEV_CONS[ch]
        if j < len(s) and s[j] == _NUKTA:
            out = _DEV_NUKTA.get(ch, out)
            j += 1
        if j < len(s) and s[j] in _DEV_MATRAS:
            return out + _DEV_MATRAS[s[j]], j + 1
        if j < len(s) and s[j] == _VIRAMA:
            return out, j + 1
        # Inherent vowel, dropped at word end (rough Hindi schwa deletion).
        nxt = s[j] if j < len(s) else ""
        if nxt in _DEV_OTHER:
            return out + "a", j
        word_end = not nxt or _char_script(nxt) != "Devanagari"
        return out + ("" if word_end else "a"), j
    if ch in _DEV_VOWELS:
        return _DEV_VOWELS[ch], i + 1
    if ch in _DEV_MATRAS:
        return _DEV_MATRAS[ch], i + 1
    if ch in _DEV_OTHER:
        return _DEV_OTHER[ch], i + 1
    if ch in (_NUKTA, _VIRAMA):
        return "", i + 1
    return ch, i + 1


def _transliterate(text: str, language: str, skeleton: bool = False) -> str:
    base = _base(language)
    s = unicodedata.normalize("NFC", str(text)).translate(_ZERO_WIDTH).replace(_ZWNJ, "").translate(_DIGITS)
    cyr = _CYR_RU if (skeleton or base != "uk") else _CYR_UK
    fa_like = (not skeleton) and base in ("fa", "ur")
    out = []
    i = 0
    while i < len(s):
        ch = s[i]
        sc = _char_script(ch)
        if sc == "Cyrillic":
            out.append(_match_case(ch, cyr.get(ch.lower(), ch)))
        elif sc == "Arabic":
            out.append(_translit_arabic_char(s, i, fa_like))
        elif sc == "Devanagari":
            piece, i = _translit_devanagari(s, i)
            out.append(piece)
            continue
        elif sc == "Greek":
            stripped = "".join(c for c in unicodedata.normalize("NFD", ch) if not unicodedata.combining(c))
            out.append(_match_case(stripped, _GREEK.get(stripped.lower(), stripped)))
        elif ch in _ARABIC_PUNCT_CHARS:
            out.append(_ARABIC_PUNCT_CHARS[ch])
        else:
            out.append(ch)
        i += 1
    return "".join(out)


_ARABIC_PUNCT_CHARS = {"،": ",", "؛": ";", "؟": "?", "۔": "."}


def transliterate_to_latin(text: str, language: str) -> str:
    """Approximate romanization for matching and display hints (not a standard romanization).

    Cyrillic: simple BGN-like table (Ukrainian variants г->h, и->y when ``language`` is uk).
    Arabic/Persian/Urdu: consonant skeleton; long vowels from و/ي/ا (initial و -> w (ar) or v (fa/ur),
    medial -> u; initial ي -> y, medial -> i); short vowels only when tashkeel is written. Approximate.
    Devanagari: rough inherent-vowel transliteration with word-final schwa deletion. Approximate.
    Greek: basic modern table. Latin text is returned as-is. Chinese is returned unchanged: pinyin is
    NOT supported. Other scripts pass through unchanged.
    """
    if text is None:
        return ""
    return _transliterate(text, language)


# ---------------------------------------------------------------------------
# Name skeleton
# ---------------------------------------------------------------------------

_SKELETON_DIGRAPHS = [
    ("shch", "s"), ("tsch", "c"), ("sch", "s"), ("dzh", "j"), ("tch", "c"), ("sh", "s"), ("zh", "j"),
    ("dj", "j"), ("kh", "k"), ("gh", "g"), ("th", "t"), ("dh", "d"), ("ph", "f"), ("ck", "k"),
]
_SKELETON_MAP = str.maketrans({"p": "b", "f": "v", "w": "v", "q": "k", "x": "ks"})
_VOWELS = set("aeiouy")


def _skeleton_word(word: str) -> str:
    w = re.sub(r"c(?!h)", "k", word)
    for a, b in _SKELETON_DIGRAPHS:
        w = w.replace(a, b)
    w = w.replace("ch", "c")
    w = w.translate(_SKELETON_MAP)
    if not w:
        return ""
    first = w[0]
    if first in _VOWELS and first != "y":
        first = "a"
    rest = [c for c in w[1:] if c not in _VOWELS]
    out = [first]
    for c in rest:
        if c != out[-1]:
            out.append(c)
    return "".join(out)


def name_skeleton(text: str, language: str) -> str:
    """Language-independent key for matching person/organisation/place names across scripts.

    Steps: ``normalize_for_matching`` -> language-independent transliteration (Cyrillic always via the
    Russian table, so Ukrainian і ї є ґ fold to i/i/e/g; Arabic-script via the Arabic table) -> ASCII
    letters only -> per word: c/q/ck->k, sh/sch/shch->s, ch/tch->c, zh/dzh/dj->j, kh->k, gh->g, th->t,
    dh->d, ph->f, x->ks, then p->b (Arabic has no /p/: Putin is written بوتين) and f/v/w->v (Arabic
    writes /v/ as ف and Persian و is /v/). The first letter is kept (an initial vowel becomes "a"),
    later vowels (a e i o u y) are dropped and doubled letters collapsed. z and s are kept distinct;
    g and k are kept distinct (so Qaddafi/Gaddafi do NOT merge). Han characters pass through unchanged
    (no pinyin), so Chinese names do not match their Latin spellings.

    Example: "Putin", "Путин", "پوتین" and "بوتين" all give "btn".
    """
    if text is None:
        return ""
    norm = normalize_for_matching(text, language)
    lat = _transliterate(norm, language, skeleton=True).lower()
    lat = "".join(c for c in unicodedata.normalize("NFD", lat) if not unicodedata.combining(c))
    words = []
    for word in re.split(r"[^\w]+|_", lat):
        if not word:
            continue
        if re.fullmatch(r"[a-z]+", word):
            sk = _skeleton_word(word)
        else:
            ascii_part = re.sub(r"[^a-z]", "", word)
            other = re.sub(r"[a-z0-9]", "", word)
            sk = (_skeleton_word(ascii_part) if ascii_part else "") + other
        if sk:
            words.append(sk)
    return " ".join(words)


# ---------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------

_COMMON_NOTES = [
    "Matching key only; never replaces or overwrites the original text.",
    "Unicode NFKC, casefold, whitespace collapsed; zero-width and bidi control characters removed.",
    "ZWNJ next to Arabic-script letters becomes a space (Persian/Urdu morpheme boundary); removed elsewhere.",
    "Arabic-Indic, Persian and Devanagari digits converted to ASCII digits.",
    "Script folds apply to characters of each script regardless of the language argument (mixed text).",
]
_LANG_NOTES = {
    "ar": ["Arabic: tashkeel, Quranic marks and tatweel removed; alef variants (أ إ آ ٱ) -> ا; ى -> ي; ة -> ه; "
           "ؤ -> و; ئ -> ي; Persian ی/ک -> ي/ك."],
    "fa": ["Persian: tashkeel/tatweel removed; alef variants (including آ) -> ا; Arabic ي/ى -> ی and ك -> ک; "
           "ة and ۀ -> ه; ZWNJ -> space. Cross-script matching uses name_skeleton, which folds ar/fa letters together."],
    "ur": ["Urdu: tashkeel/tatweel removed; alef variants -> ا; ي/ى -> ی; ك -> ک; heh variants (ه ة ۂ ۃ ھ) -> ہ "
           "(lossy: aspiration ھ is merged); ۓ -> ے; ZWNJ -> space."],
    "zh": ["Chinese: Traditional -> Simplified with a small built-in table (~150 characters); OpenCC or another "
           "full converter is NOT used, so unlisted characters stay as written. No word segmentation."],
    "ru": ["Russian: ё -> е."],
    "uk": ["Ukrainian: ё -> е; і ї є ґ kept distinct here (folded only in name_skeleton)."],
    "hi": ["Hindi: nukta removed (क़ -> क etc.); chandrabindu -> anusvara."],
    "el": ["Greek: accents removed; final sigma folded by casefold."],
}
_LATIN_NOTE = ["Latin script: diacritics stripped (é->e, ñ->n, ü->u, ç->c, ş->s, ğ->g, ã->a); ß->ss; ı->i; "
               "æ->ae, œ->oe, ø->o, ł->l."]


def normalization_notes(language: str) -> list[str]:
    """Human-readable description of what normalization does for ``language``."""
    base = _base(language)
    notes = list(_COMMON_NOTES)
    if base in ("en", "fr", "es", "pt", "de", "tr") or language in ("ar-Latn", "ru-Latn"):
        notes += _LATIN_NOTE
    else:
        notes += _LANG_NOTES.get(base, [])
        notes += ["Latin-script characters in the text still have diacritics stripped."]
    return notes
