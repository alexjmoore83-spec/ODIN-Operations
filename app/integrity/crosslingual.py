"""
Cross-lingual claim / narrative matching CANDIDATES (deterministic, explainable, no neural model).

Purpose
-------
Suggest that two passages, possibly in different languages, express the same CLAIM (or belong to
the same narrative) and show the evidence. Output is a candidate for analyst review, never a
decision. The design goal is to NOT merge passages merely because they share a topic.

What it uses (all deterministic, standard library only)
------------------------------------------------------
* ``language.identify`` for the language when none is given.
* A developer-authored multilingual concept lexicon (``data/concepts.json``, ~120 concepts, 13
  lexicon languages: en fr es pt de tr ru uk ar fa ur hi zh). Terms and text are both passed through
  ``normalize_for_matching``; a ``*`` in a term matches any run of letters (``выбор*`` = prefix,
  ``*wahl`` = compound tail). Arabic terms also accept the proclitics و ف ب ل ك and the article ال.
  Chinese terms use substring matching (no word segmentation). Concepts carry a ``role``
  (event / topic / speech) and an optional ``family`` so that, e.g., "killed" and "died" compare equal.
  Organisation, country and person names are deliberately NOT in the lexicon.
* ``normalize.name_skeleton`` keys for name-like tokens (see "Names" below).
* Numerals: ASCII, Arabic-Indic, Persian and Devanagari digits (via normalization), basic Chinese
  numerals (一二三...十百千万亿), thousands/decimal separators, scale words (thousand, млн, مليون,
  लाख, 万 ...), percentages (%, ٪, "percent", درصد, 百分之...). 4-digit numbers 1900-2099 without a scale
  word become ``Y2024``. Number words in alphabetic languages ("three", "три") are NOT parsed.
* Negation cues (short per-language lists) and the ``deny`` concept set ``negated``.
* ``statements.classify_statement`` on each sentence; the most check-worthy sentence's type is used.

Scoring design (``match``)
--------------------------
1. Concept overlap: weighted Jaccard over concept keys (family if set, else id). Weights: event 1.5,
   topic 1.0, speech 0.5; in ``cluster_passages`` each weight is multiplied by ``1 + ln(N / df)``
   (rarity of the concept in the batch).
2. Shared name keys (strong anchor). A shared key is "strong" if at least one side is a strong name
   (capitalised, not sentence-initial, Latin/Cyrillic; acronym; long Chinese transliteration run), or
   if the two passages are in different, not closely related languages (a coincidental skeleton
   collision between common words of unrelated languages is unlikely). Keys of only 2 letters are
   strong only when both sides are strong. Otherwise a shared key is "weak".
3. Shared numbers (strong anchor: percentages, decimals and counts >= 10; counts < 10 are weak).
   Years never anchor. Unshared numbers of the same kind on both sides are reported as
   ``conflicting_numbers``; disjoint year sets block "likely_same_claim".
4. Statement-type compatibility (small weight; mismatches are reported).
5. Translation-assisted similarity: if a passage is English or carries an English ``translation``,
   English token Jaccard and character-trigram cosine are averaged and reported as a separate
   signal. It adds to the score and can stand in for the concept-overlap THRESHOLD (still requiring
   at least one shared concept), but it never supplies anchors: translation similarity alone can
   never yield "likely_same_claim" (a literal translation may not preserve framing).
6. Same-language pairs additionally get character-trigram (Chinese: bigram) cosine of the
   normalized texts, used the same way as (5).
7. Optional embedding provider (``register_embedding_provider``): its cosine is added to the score
   and recorded in ``signals``. It does not change verdict rules (uncalibrated).

``score = sum(w_i * x_i) / sum(w_i over available components)`` with weights concept 0.40,
anchor 0.40 (``1 - (1 - name_score) * (1 - number_score)``), statement type 0.05, surface 0.10,
translation 0.10, embedding 0.15; multiplied by 0.9 for conflicting numbers and by 0.9 for a
negation mismatch. It is a heuristic ranking value in 0..1, NOT a probability.

Verdict rules
-------------
* anchored = >= 1 strong shared name, or >= 1 strong shared number, or >= 2 weak anchors.
* concept_ok = >= 1 shared concept and (weighted Jaccard >= 0.30 or translation/surface similarity
  >= 0.50). If the only anchor is ONE shared name and only ONE concept key is shared, concept_ok is
  withdrawn unless the passages have a same-kind number conflict ("protests in Paris" is a topic).
* predicate_ok = if both sides have event concepts, event-key Jaccard >= 0.5 (same event, different
  claim -> "related_topic").
* anchored and concept_ok and predicate_ok and no disjoint years:
  "possible_contradiction" if negation mismatch or conflicting numbers, else "likely_same_claim".
* otherwise "related_topic" if concepts overlap (weighted Jaccard >= 0.15), a strong name or any name
  key of >= 4 letters is shared, or translation/surface similarity is >= 0.30 / 0.45; else "unrelated".

Names (conservative)
--------------------
* Latin/Cyrillic: capitalised tokens that are not stopwords, month/day names, negations or concept
  terms. Non-initial -> strong; sentence-initial -> weak. German capitalises all nouns, so German
  non-acronyms are weak (and a short common-noun stoplist is applied). Mostly-uppercase text -> weak.
* Caseless Arabic-script and Devanagari text: every remaining token of >= 3 letters that is not a
  stopword, concept term or listed common word is a WEAK name candidate (a lexicon-miss + length
  heuristic). These only become strong when they match a strong name or a different-script token of
  an unrelated language.
* Chinese: runs of >= 2 characters drawn from a list of common transliteration characters (普京,
  泽连斯基); runs of >= 3 characters are strong. Chinese names never match Latin spellings (no pinyin).
* Variant keys handle Russian/Ukrainian case endings, Arabic article/proclitics and final ة, a
  dropped "h" (Tehran/طهران), English demonyms (Israeli -> Israel) and a dropped initial vowel
  (Imran/عمران). Keys are blocking keys and can collide.

Honest limits
-------------
* No multilingual embedding model is available here; recall depends on lexicon coverage. Paraphrases
  using words outside the lexicon, metaphors, and claims whose difference lies in words the lexicon
  does not cover (e.g. "who" did something) are missed or over-merged.
* Lexicon translations were written by the developer and are not verified by native speakers.
* Negation is a boolean cue count: double negation, scope and incidental negations are not analysed.
* Evaluated only on a small developer-authored set (``data/eval/crosslingual_eval.json``).
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Protocol, runtime_checkable

from app.integrity.language import _char_script, _fold_token, get_stopwords, identify, split_sentences
from app.integrity.normalize import name_skeleton, normalize_for_matching
from app.integrity.statements import LEXICONS as _STATEMENT_LEXICONS
from app.integrity.statements import classify_statement

METHOD_VERSION = "xling-v1"
CONCEPTS_PATH = Path(__file__).resolve().parent / "data" / "concepts.json"
LEXICON_LANGUAGES = ("en", "fr", "es", "pt", "de", "tr", "ru", "uk", "ar", "fa", "ur", "hi", "zh")

VERDICTS = ("likely_same_claim", "possible_contradiction", "related_topic", "unrelated")

# Thresholds (documented in the module docstring).
CONCEPT_THRESHOLD = 0.30
RELATED_CONCEPT_THRESHOLD = 0.15
EVENT_JACCARD_THRESHOLD = 0.5
SUPPORT_SIM_THRESHOLD = 0.50
TRANSLATION_RELATED_THRESHOLD = 0.30
SURFACE_RELATED_THRESHOLD = 0.45
_ROLE_WEIGHT = {"event": 1.5, "topic": 1.0, "speech": 0.5}
_W_CONCEPT, _W_ANCHOR, _W_STYPE, _W_SURFACE, _W_TRANS, _W_EMB = 0.40, 0.40, 0.05, 0.10, 0.10, 0.15

_B = r"\w\u0900-\u097F"  # word characters incl. Devanagari marks (not all are \w)
_AR_PROCLITIC = "(?:[وف]?(?:[بك]?ال|لل|[بلك])?)"
_SIBLINGS = {"es": ("pt",), "pt": ("es",), "ru": ("uk",), "uk": ("ru",), "ar": ("fa", "ur"), "fa": ("ar", "ur"),
             "ur": ("fa", "ar")}
# Pairs whose shared vocabulary makes weak name collisions likely (treated as "close").
_CLOSE = {frozenset(p) for p in (("es", "pt"), ("ru", "uk"), ("ar", "fa"), ("ar", "ur"), ("fa", "ur"), ("hi", "ur"))}
_LANG_SCRIPT = {"en": "Latin", "fr": "Latin", "es": "Latin", "pt": "Latin", "de": "Latin", "tr": "Latin",
                "ru": "Cyrillic", "uk": "Cyrillic", "ar": "Arabic", "fa": "Arabic", "ur": "Arabic",
                "hi": "Devanagari", "zh": "Han"}


# ---------------------------------------------------------------------------
# Embedding provider plug-in
# ---------------------------------------------------------------------------


@runtime_checkable
class EmbeddingProvider(Protocol):
    """A multilingual sentence-embedding model can be plugged in here (none ships with the project)."""

    name: str
    version: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


_EMBEDDING_PROVIDER: EmbeddingProvider | None = None


def register_embedding_provider(p: EmbeddingProvider | None) -> None:
    """Set (or clear with ``None``) the optional embedding provider used as one extra score signal."""
    global _EMBEDDING_PROVIDER
    if p is not None and not callable(getattr(p, "embed", None)):
        raise TypeError("embedding provider must have an embed(texts) method")
    _EMBEDDING_PROVIDER = p


def get_embedding_provider() -> EmbeddingProvider | None:
    return _EMBEDDING_PROVIDER


# ---------------------------------------------------------------------------
# Concept lexicon
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def load_concepts() -> dict:
    with CONCEPTS_PATH.open(encoding="utf-8") as fh:
        data = json.load(fh)
    seen = set()
    for c in data["concepts"]:
        if c["id"] in seen:
            raise ValueError(f"duplicate concept id {c['id']}")
        seen.add(c["id"])
        c.setdefault("role", "topic")
        if c["role"] not in _ROLE_WEIGHT:
            raise ValueError(f"bad role for {c['id']}")
    return data


@lru_cache(maxsize=1)
def _concept_index() -> dict[str, dict]:
    return {c["id"]: c for c in load_concepts()["concepts"]}


def concept_key(cid: str) -> str:
    """Comparison key of a concept: its family if it has one, else its id."""
    c = _concept_index().get(cid)
    return (c.get("family") or cid) if c else cid


def _key_role(key: str) -> str:
    roles = [c["role"] for c in _concept_index().values() if (c.get("family") or c["id"]) == key]
    return max(roles, key=lambda r: _ROLE_WEIGHT[r]) if roles else "topic"


def _term_pattern(term: str, lang: str, proclitic: str | None = None) -> str | None:
    norm = normalize_for_matching(term, lang)
    if not norm.replace("*", "").strip():
        return None
    body = f"[{_B}]*".join(re.escape(p) for p in norm.split("*"))
    body = re.sub(r"(?:\\ )+", r"\\s+", body)
    if lang == "zh":
        return body
    lead = f"(?<![{_B}])"
    if lang == "ar":
        lead += proclitic if proclitic is not None else _AR_PROCLITIC
    return f"{lead}(?:{body})(?![{_B}])"


@lru_cache(maxsize=None)
def _concept_patterns(lang: str) -> tuple:
    out = []
    for c in load_concepts()["concepts"]:
        pats = [p for t in c["terms"].get(lang, []) if (p := _term_pattern(t, lang))]
        if pats:
            out.append((c["id"], re.compile("|".join(f"(?:{p})" for p in pats))))
    return tuple(out)


@lru_cache(maxsize=None)
def _any_concept_regex(lang: str) -> re.Pattern | None:
    pats = [p.pattern for _, p in _concept_patterns(lang)]
    return re.compile("|".join(f"(?:{p})" for p in pats)) if pats else None


# ---------------------------------------------------------------------------
# Negation cues
# ---------------------------------------------------------------------------

_NEGATION: dict[str, tuple] = {
    "en": ("not", "never", "no", "none", "nobody", "nothing", "neither", "nor", "cannot", "re:n['’]t(?![\\w])"),
    "fr": ("ne", "pas", "jamais", "aucun", "aucune", "nullement", "re:(?<![\\w])n['’]"),
    "es": ("no", "nunca", "jamás", "ningún", "ninguna", "ninguno", "tampoco"),
    "pt": ("não", "nunca", "jamais", "nenhum", "nenhuma"),
    "de": ("nicht", "kein*", "nie", "niemals"),
    "tr": ("değil", "yok", "hiç", "asla", "re:(?<![\\w])\\w{2,}(?:madi|medi|miyor|muyor|mayacak|meyecek|mamis|memis)\\w*"),
    "ru": ("не", "нет", "ни", "никогда", "ничего", "никто"),
    "uk": ("не", "ні", "ніколи", "нічого", "ніхто", "немає"),
    "ar": ("لا", "لم", "لن", "ليس", "ليست", "ليسوا", "غير صحيح"),
    "fa": ("نه", "نیست", "نیستند", "هیچ", "نمی",
           "re:(?<![\\w])ن(?:کرد|شد|دار|داشت|خواه|بود|یامد|گفت|زد|داد|رفت|کن|می)\\w*"),
    "ur": ("نہیں", "نہ", "مت"),
    "hi": ("नहीं", "न", "मत", "ना"),
    "zh": ("re:不(?!断|少|过|仅|但|论|管|久|同|满|安|足|利|良|法|得不|停|再|确定)", "re:没|沒", "re:未(?!来|來|成年|知)",
           "re:无(?!人|论|数|法|辜)|無(?!人|論|數|法|辜)", "re:并非|並非|绝非|絕非"),
}


@lru_cache(maxsize=None)
def _negation_patterns(lang: str) -> tuple:
    out = []
    for cue in _NEGATION.get(lang, ()):
        if cue.startswith("re:"):
            out.append((cue[3:], re.compile(cue[3:])))
        elif (p := _term_pattern(cue, lang, proclitic="(?:[وف])?")):
            out.append((cue, re.compile(p)))
    return tuple(out)


# ---------------------------------------------------------------------------
# Name heuristics
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"[^\W\d_](?:[\w\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0900-\u0903\u093a-\u094f\u0951-\u0957\u0962\u0963]|\u200c)*"
)
_INITIAL_PRECEDERS = set(".!?:;«“\"„(—–-…\n\r。！？؟۔।")

_NAME_STOP_RAW = {
    "en": """breaking update report reports officials official sources residents local state mr mrs ms dr prof sir
        today yesterday tomorrow earlier later meanwhile however now here some many several one two three four
        five six seven eight nine ten hundreds thousands dozens people new also video photo watch read live
        exclusive urgent according thursday""",
    "fr": "selon mardi lundi hier aujourd'hui plusieurs deux trois quatre cinq dix des centaines milliers m mme",
    "es": "según varios dos tres cuatro cinco diez cientos miles sr sra hoy ayer",
    "pt": "segundo vários duas dois três quatro cinco dez centenas milhares sr sra hoje ontem",
    "de": """menschen mensch stadt land jahr jahre jahren tag tage tagen woche wochen monat monate zeit leute bericht
        berichten angaben quellen sprecher sprecherin seite teil ende anfang region nacht morgen abend hauptstadt
        bürger bevölkerung lage frage fall zahl prozent millionen tausende hunderte dienstag montag laut
        zwei drei vier fünf zehn insgesamt sonntag samstag behörde polizei""",
    "tr": "bugün dün yarın iki üç dört beş on yüzlerce binlerce",
    "ru": "сегодня вчера два две три четыре пять десять сотни тысячи более около",
    "uk": "сьогодні вчора два дві три чотири п'ять десять сотні тисячі понад близько",
    "ar": """قال قالت وقال وقالت اكد أكد اليوم أمس مدينة المدينة البلاد الناس شخص أشخاص اشخاص عدد أكثر اكثر أقل
        خلال حيث مصادر مصدر رسمي رسمية الرسمية بيان تقرير تقارير الأسبوع الشهر العام سنة الماضي المقبل الجديد
        الجديدة الدولة دولة الوطنية المحلية منطقة المنطقة شمال جنوب شرق غرب وسط مسؤول مسؤولون المسؤولين
        الأحد السبت الاثنين الثلاثاء الأربعاء الخميس الجمعة يوم عن بأن وأن إن أن انه أنه وفق وفقا بحسب حسب
        نحو حوالي ما يقرب اثنين ثلاثة أربعة خمسة عشرة مئات آلاف الف ألف شخصا مواطن مواطنين الذي التي الذين
        عشرات تم جرى بشأن حول بسبب نتيجة كبير كبيرة جديد جديدة أخرى آخر الأخيرة الأخير""",
    "fa": """گفت گفته امروز دیروز شهر کشور مردم نفر تعداد بیش بیشتر کمتر هفته ماه سال گذشته آینده جدید گزارش
        منابع مقامات رسمی منطقه شمال جنوب شرق غرب اعلام کرد کردند شد شدند است بود اند دو سه چهار پنج ده صدها
        هزاران حدود براساس اساس طبق گفتند روز یکشنبه شنبه دوشنبه سه‌شنبه چهارشنبه پنجشنبه جمعه دیگر""",
    "ur": """کہا کہنا شہر ملک لوگ لوگوں افراد تعداد زیادہ کم ہفتے مہینے سال گزشتہ آئندہ نئے نئی رپورٹ ذرائع
        حکام سرکاری علاقے علاقہ شمالی جنوبی کیا گیا گئے دو تین چار پانچ دس سینکڑوں ہزاروں تقریباً روز
        اتوار پیر منگل بدھ جمعرات جمعہ ہفتہ دیگر بتایا مطابق""",
    "hi": """कहा शहर देश लोग लोगों संख्या ज्यादा ज़्यादा कम सप्ताह महीने साल पिछले अगले नए नई रिपोर्ट सूत्रों
        अधिकारियों अधिकारी सरकारी इलाके क्षेत्र गया गई गए दो तीन चार पांच दस सैकड़ों हजारों करीब लगभग दिन
        रविवार सोमवार मंगलवार बुधवार गुरुवार शुक्रवार शनिवार बताया अन्य बाद पहले बीच""",
}

# Characters commonly used in Chinese transliterations of foreign names (simplified forms).
_ZH_TRANSLIT = set(
    "阿埃艾爱奥澳巴拜班邦第保鲍贝比彼毕宾波伯博布查达戴丹德迪蒂丁杜多厄恩尔法菲斐费芬弗福伏盖冈戈格根古圭哈汉豪赫"
    "亨胡霍基吉加贾杰喀卡凯坎康柯科克肯库夸奎拉莱赖兰朗劳勒雷蕾里利莉连列琳隆卢鲁伦罗洛马玛迈麦曼梅蒙孟米莫"
    "默姆穆纳娜奈内尼涅宁纽努诺欧帕潘庞佩彭皮普奇齐乔切钦琼萨塞赛桑瑟森沙莎舍施什斯苏索塔泰坦汤唐陶特腾提汀"
    "图托瓦韦维温沃乌伍希锡谢辛雅亚扬耶伊尤约泽扎詹兹俄京登黑叙辅喀什茨"
)
_ZH_T2S_EXTRA = str.maketrans({
    "爾": "尔", "羅": "罗", "蘭": "兰", "烏": "乌", "亞": "亚", "賽": "赛", "納": "纳", "維": "维", "薩": "萨",
    "頓": "顿", "魯": "鲁", "達": "达", "倫": "伦", "傑": "杰", "澤": "泽", "連": "连", "寧": "宁", "敘": "叙",
    "輔": "辅", "貝": "贝", "畢": "毕", "鮑": "鲍", "費": "费", "蓋": "盖", "岡": "冈", "漢": "汉", "賈": "贾",
    "喬": "乔", "凱": "凯", "庫": "库", "誇": "夸", "萊": "莱", "賴": "赖", "勞": "劳", "盧": "卢", "馬": "马",
    "瑪": "玛", "邁": "迈", "麥": "麦", "內": "内", "紐": "纽", "諾": "诺", "歐": "欧", "龐": "庞", "齊": "齐",
    "欽": "钦", "瓊": "琼", "蘇": "苏", "湯": "汤", "騰": "腾", "圖": "图", "韋": "韦", "溫": "温", "錫": "锡",
    "謝": "谢", "揚": "扬", "約": "约", "紮": "扎", "茲": "兹", "愛": "爱", "奧": "奥", "鄧": "邓", "樂": "乐",
})

_RU_ENDINGS = re.compile(r"(?:ого|его|ому|ему|ыми|ими|ами|ями|ові|еві|єві|ым|им|ім|ом|ем|ой|ей|ах|ях|их|іх|ою|ею)$")
_AR_ARTICLES = ("وال", "بال", "فال", "كال", "لل", "ال", "و", "ب")


@lru_cache(maxsize=None)
def _name_stop(lang: str) -> frozenset:
    words = set()
    for w in _NAME_STOP_RAW.get(lang, "").split():
        words.add(normalize_for_matching(w, lang))
    lex = _STATEMENT_LEXICONS.get(lang, {})
    for w in lex.get("month", ()):
        if not w.startswith("re:"):
            words.add(normalize_for_matching(w, lang))
    return frozenset(words)


def _is_initial(text: str, start: int) -> bool:
    i = start - 1
    while i >= 0 and text[i] in " \t\u00a0\u200c'\"“”«»„‘’「」『』":
        if text[i] in "\"“«„‘「『":
            return True
        i -= 1
    return i < 0 or text[i] in _INITIAL_PRECEDERS


def _name_variants(tok: str, lang: str, script: str) -> list[str]:
    keys: list[str] = []

    def add(k: str) -> None:
        k = k.replace(" ", "")
        if len(k) >= 2 and k not in keys:
            keys.append(k)

    add(name_skeleton(tok, lang))
    low = normalize_for_matching(tok, lang)
    if script == "Cyrillic":
        stripped = _RU_ENDINGS.sub("", low)
        if stripped != low and len(stripped) >= 3:
            add(name_skeleton(stripped, lang))
    elif script == "Arabic":
        for art in _AR_ARTICLES:
            if low.startswith(art) and len(low) - len(art) >= 3:
                add(name_skeleton(low[len(art):], lang))
                break
        if low.endswith(("ه", "ة", "ہ")) and len(low) >= 4:
            add(name_skeleton(low[:-1], lang))
    elif script == "Devanagari" and keys:
        add(keys[0].replace("j", "z"))
    elif script == "Latin" and keys:
        # English demonyms (Iranian -> Iran, Israeli -> Israel) and an initial vowel that Arabic script often
        # writes with ain (Imran / عمران -> "mrn").
        if (lang or "").startswith("en"):
            stem = re.sub(r"(?:ian|ean|an|ese|i)$", "", low)
            if stem != low and len(stem) >= 4:
                add(name_skeleton(stem, lang))
        if keys[0][0] == "a" and len(keys[0]) >= 4:
            add(keys[0][1:])
    for k in list(keys):
        if len(k) > 2 and "h" in k[1:]:
            add(k[0] + k[1:].replace("h", ""))
    return keys


def _extract_names(text: str, langs: list[str], base: str | None, active_concepts: list[str]) -> list[dict]:
    details: list[dict] = []
    if not text:
        return details
    nfc = unicodedata.normalize("NFC", text)
    cased_letters = [c for c in nfc if c.isalpha() and c.lower() != c.upper()]
    shouting = len(cased_letters) >= 8 and sum(c.isupper() for c in cased_letters) / len(cased_letters) > 0.6
    stop_fold = set()
    for l in langs:
        stop_fold |= get_stopwords(l)
    seen: set[str] = set()

    def is_concept(tok: str, l: str) -> bool:
        for cl in active_concepts:
            rx = _any_concept_regex(cl)
            if rx and rx.search(normalize_for_matching(tok, cl)):
                return True
        return False

    def is_negation(tok: str, l: str) -> bool:
        return any(rx.fullmatch(normalize_for_matching(tok, l)) for _, rx in _negation_patterns(l))

    for m in _TOKEN_RE.finditer(nfc):
        tok = m.group().replace("\u200c", "")
        script = _char_script(tok[0])
        if script in ("Latin", "Cyrillic", "Greek"):
            if not tok[0].isupper():
                continue
            lang_for = base if (base and _LANG_SCRIPT.get(base) == script) else next(
                (l for l in langs if _LANG_SCRIPT.get(l) == script), base or "en")
            if _fold_token(tok) in stop_fold or len(tok) < 2:
                continue
            if normalize_for_matching(tok, lang_for) in _name_stop(lang_for) or normalize_for_matching(tok, "en") in _name_stop("en"):
                continue
            if is_concept(tok, lang_for) or is_negation(tok, lang_for):
                continue
            acronym = len(tok) >= 2 and tok.isupper()
            if shouting:
                strength = "weak"
            elif acronym:
                strength = "strong"
            elif lang_for == "de":
                strength = "weak"
            else:
                strength = "weak" if _is_initial(nfc, m.start()) else "strong"
        elif script in ("Arabic", "Devanagari"):
            lang_for = base if (base and _LANG_SCRIPT.get(base) == script) else next(
                (l for l in langs if _LANG_SCRIPT.get(l) == script), "ar" if script == "Arabic" else "hi")
            letters = sum(1 for c in tok if _char_script(c) == script and not unicodedata.combining(c))
            if letters < 3 or _fold_token(tok) in stop_fold:
                continue
            ntok = normalize_for_matching(tok, lang_for)
            if any(ntok in _name_stop(l) for l in {lang_for, *(l for l in langs if _LANG_SCRIPT.get(l) == script)}):
                continue
            if is_concept(tok, lang_for) or is_negation(tok, lang_for):
                continue
            strength = "weak"
        else:
            continue
        keys = _name_variants(tok, lang_for, script)
        if not keys or keys[0] in seen:
            continue
        seen.add(keys[0])
        details.append({"key": keys[0], "variants": keys, "surface": tok, "strength": strength, "script": script})

    # Chinese: runs of transliteration characters after removing concept-term matches.
    if any(_char_script(c) == "Han" for c in nfc):
        z = normalize_for_matching(nfc, "zh").translate(_ZH_T2S_EXTRA)
        for _, rx in _concept_patterns("zh"):
            z = rx.sub(lambda mm: " " * len(mm.group()), z)
        for run in re.findall("[" + "".join(sorted(_ZH_TRANSLIT)) + "]{2,8}", z):
            if run in seen:
                continue
            seen.add(run)
            details.append({"key": run, "variants": [run], "surface": run,
                            "strength": "strong" if len(run) >= 3 else "weak", "script": "Han"})
    return details


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})(?!\d)")
_TIME_RE = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?!\d)")
_NUM_RE = re.compile(
    r"(?<![\d.,\u066b\u066c])(\d{1,3}(?:[,.\u066c\u00a0\u202f ]\d{3})+(?!\d)(?:[.,\u066b]\d+)?|\d+(?:[.,\u066b]\d+)?)(?!\d)"
)
_SCALES_RAW = [
    (1e9, ("mil millones", "billion", "billions", "bn", "milliard", "milliards", "milliarde", "milliarden", "bilhão",
           "bilhões", "milyar", "млрд", "миллиард*", "мільярд*", "مليار", "مليارات", "میلیارد", "ارب", "अरब")),
    (1e8, ("亿",)),
    (1e7, ("crore", "crores", "करोड़", "کروڑ")),
    (1e6, ("million", "millions", "millionen", "millón", "millones", "milhão", "milhões", "milyon", "mn", "млн",
           "миллион*", "мільйон*", "مليون", "ملايين", "میلیون", "ملین", "百万")),
    (1e5, ("lakh", "lakhs", "लाख", "لاکھ")),
    (1e4, ("万",)),
    (1e3, ("thousand", "thousands", "mille", "tausend", "тыс", "тысяч*", "тысячи", "тис", "тисяч*", "тисячі", "ألف",
           "آلاف", "هزار", "ہزار", "हज़ार", "千")),
]
_SCALE_LANG = {"es": ((1e3, ("mil",)),), "pt": ((1e3, ("mil",)),), "tr": ((1e3, ("bin",)),)}
_PCT_AFTER_RAW = ("%", "٪", "percent", "per cent", "pour cent", "pourcent", "por ciento", "por cento", "prozent",
                  "процент*", "відсот*", "درصد", "فیصد", "प्रतिशत", "फीसदी", "في المئة", "في المائة", "بالمئة",
                  "بالمائة")
_PCT_BEFORE_RE = re.compile(r"(?:%|٪|yuzde|百分之)\s*$")
_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}
_CN_BIG = {"万": 10 ** 4, "亿": 10 ** 8}
_CN_RUN_RE = re.compile("[零〇一二两三四五六七八九十百千万亿]+(?:[点點][零〇一二三四五六七八九]+)?")
_CN_FOLLOW = set("名人个位架枚辆座起次岁天周艘颗户家所年月日吨元%％余多万亿")



@lru_cache(maxsize=None)
def _scale_regex(base: str | None) -> tuple:
    entries = list(_SCALES_RAW) + list(_SCALE_LANG.get(base or "", ()))
    out = []
    for mult, words in entries:
        for w in words:
            norm = normalize_for_matching(w, "ar")
            body = f"[{_B}]*".join(re.escape(p) for p in norm.split("*")).replace("\\ ", "\\s+")
            trail = "" if all(_char_script(c) == "Han" for c in norm) else f"(?![{_B}])"
            out.append((re.compile(r"\s*(?:" + body + ")" + trail), mult))
    return tuple(out)


@lru_cache(maxsize=1)
def _pct_after_regex() -> re.Pattern:
    alts = []
    for w in _PCT_AFTER_RAW:
        norm = normalize_for_matching(w, "ar")
        body = f"[{_B}]*".join(re.escape(p) for p in norm.split("*")).replace("\\ ", "\\s+")
        trail = "" if norm in ("%", "٪") else f"(?![{_B}])"
        alts.append(body + trail)
    return re.compile(r"\s*(?:" + "|".join(alts) + ")")


def _parse_num(s: str) -> float | None:
    s = s.replace("\u066b", ".").replace("\u066c", ",").replace("\u00a0", " ").replace("\u202f", " ")
    seps = [(i, c) for i, c in enumerate(s) if not c.isdigit()]
    try:
        if not seps:
            return float(s)
        kinds = [c for _, c in seps]
        groups = re.split(r"[ ,.]", s)
        if len(set(kinds)) > 1:
            last = seps[-1][0]
            return float(re.sub(r"\D", "", s[:last]) + "." + s[last + 1:])
        if kinds[0] == " ":
            return float(s.replace(" ", ""))
        if groups[0] != "0" and len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:]):
            return float("".join(groups))
        if len(seps) == 1:
            return float(groups[0] + "." + groups[1])
        return float("".join(groups))
    except ValueError:
        return None


def _fmt_num(v: float) -> str:
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.4f}".rstrip("0").rstrip(".")


def _parse_cn(s: str) -> float:
    for dot in "点點":
        if dot in s:
            whole, frac = s.split(dot, 1)
            return _parse_cn(whole) + float("0." + "".join(str(_CN_DIGIT[c]) for c in frac))
    if all(c in _CN_DIGIT for c in s):
        return int("".join(str(_CN_DIGIT[c]) for c in s))
    total = section = num = 0
    for c in s:
        if c in _CN_DIGIT:
            num = _CN_DIGIT[c]
        elif c in _CN_UNIT:
            section += (num or 1) * _CN_UNIT[c]
            num = 0
        elif c in _CN_BIG:
            section += num
            total += (section or 1) * _CN_BIG[c]
            section = num = 0
    return total + section + num


def _number_entry(value: float, kind: str, surface: str) -> dict:
    if kind == "year":
        key = f"Y{int(value)}"
    elif kind == "pct":
        key = _fmt_num(value) + "%"
    else:
        key = _fmt_num(value)
    return {"key": key, "kind": kind, "value": value, "surface": surface.strip()}


def _extract_numbers(text: str, base: str | None) -> list[dict]:
    if not text:
        return []
    norm = normalize_for_matching(text, "ar")
    out: list[dict] = []

    def blank(mm: re.Match) -> str:
        if len(mm.groups()) >= 3 and len(mm.group(3)) == 4 and 1900 <= int(mm.group(3)) <= 2099:
            out.append(_number_entry(int(mm.group(3)), "year", mm.group()))
        return " " * len(mm.group())

    norm = _DATE_RE.sub(blank, norm)
    norm = _TIME_RE.sub(lambda mm: " " * len(mm.group()), norm)
    scales = _scale_regex(base)
    pct_after = _pct_after_regex()
    for m in _NUM_RE.finditer(norm):
        start, end = m.span()
        prev = norm[start - 1] if start else ""
        prev2 = norm[start - 2] if start >= 2 else ""
        if prev and _char_script(prev) in ("Latin", "Cyrillic", "Greek"):
            continue
        if prev == "-" and prev2 and _char_script(prev2) in ("Latin", "Cyrillic", "Greek"):
            continue
        raw = m.group(1).strip()
        value = _parse_num(raw)
        if value is None:
            continue
        rest = norm[end:]
        if _PCT_BEFORE_RE.search(norm[max(0, start - 8):start]) or pct_after.match(rest):
            out.append(_number_entry(value, "pct", raw))
            continue
        mult = None
        for rx, mul in scales:
            sm = rx.match(rest)
            if sm:
                mult = mul
                break
        if mult:
            out.append(_number_entry(value * mult, "count", raw + " x" + _fmt_num(mult)))
            continue
        if re.fullmatch(r"\d{4}", raw) and 1900 <= value <= 2099:
            out.append(_number_entry(value, "year", raw))
            continue
        out.append(_number_entry(value, "count", raw))

    for m in _CN_RUN_RE.finditer(norm):
        run, start, end = m.group(), m.start(), m.end()
        prev = norm[start - 1] if start else ""
        nxt = norm[end] if end < len(norm) else ""
        if prev == "第" or prev.isdigit() or run in ("万一", "一一", "千万", "万万"):
            continue
        if run == "万" and nxt == "岁":
            continue
        if len(run) == 1 and nxt not in _CN_FOLLOW:
            continue

        value = _parse_cn(run)
        if value <= 1:
            continue
        if norm[max(0, start - 3):start] == "百分之":
            out.append(_number_entry(value, "pct", "百分之" + run))
        elif all(c in _CN_DIGIT for c in run) and len(run) == 4 and nxt == "年" and 1900 <= value <= 2099:
            out.append(_number_entry(value, "year", run))
        elif len(run) >= 2 or nxt in _CN_FOLLOW:
            out.append(_number_entry(value, "count", run))
    dedup: dict[str, dict] = {}
    for e in out:
        dedup.setdefault(e["key"], e)
    return list(dedup.values())


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------


@dataclass
class PassageFeatures:
    """Matching features of one passage. ``names`` holds primary name-skeleton keys (see module doc)."""

    text: str
    language: str
    concepts: set[str]
    names: set[str]
    numbers: set[str]
    negated: bool
    statement_type: str
    translation: str | None = None
    concept_terms: dict[str, list[str]] = field(default_factory=dict)
    name_details: list[dict] = field(default_factory=list)
    number_details: list[dict] = field(default_factory=list)
    negation_cues: list[str] = field(default_factory=list)
    lexicon_languages: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    method_version: str = METHOD_VERSION

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("concepts", "names", "numbers"):
            d[k] = sorted(d[k])
        return d


def _lex_key(code: str | None) -> str | None:
    if not code or code.endswith("-Latn"):
        return None
    base = code.split("-")[0].lower()
    return base if base in LEXICON_LANGUAGES else None


def _lexicon_languages(language: str, inferred: bool, profile) -> list[str]:
    base = _lex_key(language)
    langs: list[str] = [base] if base else []
    if inferred and base:
        langs += [s for s in _SIBLINGS.get(base, ()) if s not in langs]
    if profile is not None:
        for code, share in profile.language_shares.items():
            k = _lex_key(code)
            if not k or k in langs or share < 0.2:
                continue
            if base is None or _LANG_SCRIPT.get(k) != _LANG_SCRIPT.get(base):
                langs.append(k)
                if base is None:
                    langs += [s for s in _SIBLINGS.get(k, ()) if s not in langs]
    return langs


def _statement_type(text: str, language: str) -> str:
    best = None
    for s, e in split_sentences(text):
        a = classify_statement(text[s:e], language)
        if best is None or a.checkworthiness > best.checkworthiness:
            best = a
    return best.statement_type if best else "other"


def extract_features(text: str, language: str | None = None, translation: str | None = None) -> PassageFeatures:
    """Extract concepts, name keys, numbers, negation and statement type. Never modifies ``text``."""
    text = "" if text is None else str(text)
    translation = translation.strip() if isinstance(translation, str) and translation.strip() else None
    notes: list[str] = []
    if not text.strip():
        return PassageFeatures(text, language or "und", set(), set(), set(), False, "other", translation,
                               notes=["empty text"])
    profile = identify(text)
    inferred = not language
    lang = language or profile.primary_language
    langs = _lexicon_languages(lang, inferred, profile)
    if not langs:
        notes.append(f"no concept lexicon for language '{lang}'; names and numbers only")

    concept_terms: dict[str, list[str]] = {}
    neg_cues: list[str] = []
    for l in langs:
        norm = normalize_for_matching(text, l)
        for cid, rx in _concept_patterns(l):
            for m in rx.finditer(norm):
                surf = m.group().strip()
                lst = concept_terms.setdefault(cid, [])
                if surf not in lst and len(lst) < 5:
                    lst.append(surf)
        for label, rx in _negation_patterns(l):
            if rx.search(norm) and label not in neg_cues:
                neg_cues.append(label)
    polarity = list(neg_cues)
    idx = _concept_index()
    polarity += [f"concept:{cid}" for cid in sorted(concept_terms) if idx.get(cid, {}).get("polarity")]

    base = _lex_key(lang)
    name_details = _extract_names(text, langs, base, langs)
    number_details = _extract_numbers(text, base)
    stype = _statement_type(text, lang)
    if lang == "und":
        notes.append("language undetermined")
    return PassageFeatures(
        text=text,
        language=lang,
        concepts=set(concept_terms),
        names={d["key"] for d in name_details},
        numbers={d["key"] for d in number_details},
        negated=bool(polarity),
        statement_type=stype,
        translation=translation,
        concept_terms={k: concept_terms[k] for k in sorted(concept_terms)},
        name_details=name_details,
        number_details=number_details,
        negation_cues=polarity,
        lexicon_languages=langs,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


@dataclass
class MatchResult:
    """Comparison of two passages.

    ``score`` is a heuristic 0..1 ranking value (weighted combination of the signals, see module
    docstring); it is NOT a calibrated probability. ``verdict`` is a candidate for analyst review.
    """

    score: float
    verdict: str
    shared_concepts: list[str]
    shared_names: list[str]
    shared_numbers: list[str]
    conflicting_numbers: list[tuple[str, str]]
    negation_mismatch: bool
    translation_similarity: float | None
    signals: list[str]
    method_version: str = METHOD_VERSION

    def to_dict(self) -> dict:
        d = asdict(self)
        d["conflicting_numbers"] = [list(p) for p in self.conflicting_numbers]
        return d


def _ngrams(s: str, n: int) -> Counter:
    s = f" {s} "
    return Counter(s[i:i + n] for i in range(max(0, len(s) - n + 1)))


def _cosine_counts(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def _cosine_vec(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _english_repr(f: PassageFeatures) -> tuple[str | None, bool]:
    """(English text, is_translation)."""
    if _lex_key(f.language) == "en":
        return f.text, False
    if f.translation:
        return f.translation, True
    return None, False


def _en_tokens(s: str) -> set[str]:
    stop = get_stopwords("en")
    return {t for t in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", normalize_for_matching(s, "en"))
            if len(t) >= 3 and t not in stop}


def translation_similarity(a: PassageFeatures, b: PassageFeatures) -> tuple[float | None, dict]:
    ea, ta = _english_repr(a)
    eb, tb = _english_repr(b)
    if ea is None or eb is None or not (ta or tb):
        return None, {}
    sa, sb = _en_tokens(ea), _en_tokens(eb)
    jac = len(sa & sb) / len(sa | sb) if (sa | sb) else 0.0
    cos = _cosine_counts(_ngrams(normalize_for_matching(ea, "en"), 3), _ngrams(normalize_for_matching(eb, "en"), 3))
    return round((jac + cos) / 2, 4), {"token_jaccard": round(jac, 4), "trigram_cosine": round(cos, 4)}


def _surface_similarity(a: PassageFeatures, b: PassageFeatures) -> float | None:
    la, lb = _lex_key(a.language), _lex_key(b.language)
    if not la or la != lb:
        return None
    n = 2 if la == "zh" else 3
    return round(_cosine_counts(_ngrams(normalize_for_matching(a.text, la), n),
                                _ngrams(normalize_for_matching(b.text, la), n)), 4)


def _languages_close(a: str, b: str) -> bool:
    la, lb = _lex_key(a) or a, _lex_key(b) or b
    return la == lb or frozenset((la, lb)) in _CLOSE


def _match_names(a: PassageFeatures, b: PassageFeatures) -> list[dict]:
    close = _languages_close(a.language, b.language)
    used_b: set[int] = set()
    matches = []
    for da in a.name_details:
        va = da["variants"]
        for j, db in enumerate(b.name_details):
            if j in used_b:
                continue
            inter = [k for k in va if k in db["variants"]]
            if not inter:
                continue
            key = max(inter, key=len)
            strong_side = da["strength"] == "strong" or db["strength"] == "strong"
            both_strong = da["strength"] == "strong" and db["strength"] == "strong"
            klen = len(key)
            if klen >= 3:
                strong = strong_side or not close
            else:
                strong = both_strong
            used_b.add(j)
            matches.append({"key": key, "a": da["surface"], "b": db["surface"], "strong": strong,
                            "why": ("strong name on one side" if strong_side else
                                    "different, unrelated languages" if (strong and not close) else
                                    "both sides weak (caseless, sentence-initial or German noun)")})
            break
    return matches


def _match_numbers(a: PassageFeatures, b: PassageFeatures) -> tuple[list[dict], list[tuple[str, str]], bool]:
    """(shared entries, conflicting pairs, disjoint_years)."""
    shared: list[dict] = []
    used_b: set[str] = set()
    a_only: list[dict] = []
    bmap = {e["key"]: e for e in b.number_details}
    for e in a.number_details:
        if e["key"] in bmap:
            shared.append({"key": e["key"], "kind": e["kind"], "value": e["value"], "a": e["surface"], "b": bmap[e["key"]]["surface"]})
            used_b.add(e["key"])
            continue
        approx = None
        if e["kind"] in ("count", "pct"):
            for f in b.number_details:
                if f["key"] in used_b or f["kind"] != e["kind"]:
                    continue
                hi = max(e["value"], f["value"])
                if hi >= 100 and abs(e["value"] - f["value"]) / hi <= 0.05:
                    approx = f
                    break
        if approx:
            used_b.add(approx["key"])
            shared.append({"key": f"{e['key']}~{approx['key']}", "kind": e["kind"], "value": e["value"],
                           "a": e["surface"], "b": approx["surface"]})
        else:
            a_only.append(e)
    b_only = [f for f in b.number_details if f["key"] not in used_b]
    conflicts: list[tuple[str, str]] = []
    for kind in ("count", "pct"):
        xa = sorted((e for e in a_only if e["kind"] == kind), key=lambda e: e["value"])
        xb = sorted((e for e in b_only if e["kind"] == kind), key=lambda e: e["value"])
        for ea, eb in zip(xa, xb):
            conflicts.append((ea["key"], eb["key"]))
    ya = {e["key"] for e in a.number_details if e["kind"] == "year"}
    yb = {e["key"] for e in b.number_details if e["kind"] == "year"}
    disjoint_years = bool(ya and yb and not (ya & yb))
    return shared, conflicts[:5], disjoint_years


_ASSERTIVE = {"factual_claim", "attribution_report", "interpretation", "other"}


def _stype_compat(sa: str, sb: str) -> float:
    if sa == sb or sa == "other" or sb == "other":
        return 1.0
    if sa in _ASSERTIVE and sb in _ASSERTIVE:
        return 1.0
    if {sa, sb} & {"satire_marker", "question"}:
        return 0.0
    return 0.5


def _keys(f: PassageFeatures) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for cid in sorted(f.concepts):
        out.setdefault(concept_key(cid), []).append(cid)
    return out


def match(a: PassageFeatures, b: PassageFeatures, *, concept_weights: dict[str, float] | None = None,
          _embedding_pair: tuple[list[float], list[float]] | None = None) -> MatchResult:
    """Compare two passages; see the module docstring for the scoring design and verdict rules."""
    signals: list[str] = []
    ka, kb = _keys(a), _keys(b)
    shared_keys = sorted(set(ka) & set(kb))
    union = set(ka) | set(kb)

    def w(k: str) -> float:
        return _ROLE_WEIGHT[_key_role(k)] * ((concept_weights or {}).get(k, 1.0))

    cj = sum(w(k) for k in shared_keys) / sum(w(k) for k in union) if union else 0.0
    shared_concepts = sorted({cid for k in shared_keys for cid in ka[k] + kb[k]})
    if union:
        only_a = sorted(set(ka) - set(kb))
        only_b = sorted(set(kb) - set(ka))
        signals.append(f"concept overlap {cj:.2f} (weighted Jaccard); shared: {', '.join(shared_keys) or 'none'}; "
                       f"only A: {', '.join(only_a) or 'none'}; only B: {', '.join(only_b) or 'none'}")
    else:
        signals.append("no lexicon concepts found in either passage")
    ev_a = {k for k in ka if _key_role(k) == "event"}
    ev_b = {k for k in kb if _key_role(k) == "event"}
    predicate_ok = True
    if ev_a and ev_b:
        ej = len(ev_a & ev_b) / len(ev_a | ev_b)
        predicate_ok = ej >= EVENT_JACCARD_THRESHOLD
        if not predicate_ok:
            signals.append(f"different claim predicates: event concepts A={sorted(ev_a)} B={sorted(ev_b)} "
                           f"(event Jaccard {ej:.2f} < {EVENT_JACCARD_THRESHOLD})")

    name_matches = _match_names(a, b)
    strong_names = [m for m in name_matches if m["strong"]]
    weak_names = [m for m in name_matches if not m["strong"]]
    for m in name_matches:
        signals.append(f"shared name key '{m['key']}' (A: {m['a']} / B: {m['b']}) "
                       f"[{'strong' if m['strong'] else 'weak'}: {m['why']}]")

    shared_nums, conflicts, disjoint_years = _match_numbers(a, b)
    strong_nums = [n for n in shared_nums if n["kind"] == "pct" or (n["kind"] == "count" and (n["value"] >= 10 or n["value"] != int(n["value"])))]
    weak_nums = [n for n in shared_nums if n["kind"] == "count" and n not in strong_nums]
    for n in shared_nums:
        tag = "context only" if n["kind"] == "year" else ("strong" if n in strong_nums else "weak (small count)")
        signals.append(f"shared number {n['key']} (A: '{n['a']}' / B: '{n['b']}') [{tag}]")
    for x, y in conflicts:
        signals.append(f"conflicting numbers: A {x} vs B {y}")
    if disjoint_years:
        signals.append("both passages give years but none in common (different events/periods?)")

    neg_mismatch = a.negated != b.negated
    if neg_mismatch:
        neg = b if b.negated else a
        side = "B" if b.negated else "A"
        signals.append(f"negation/denial mismatch: {side} has {', '.join(neg.negation_cues[:3])}; the other has none")

    compat = _stype_compat(a.statement_type, b.statement_type)
    if compat < 1.0:
        signals.append(f"statement types differ: {a.statement_type} vs {b.statement_type} (compatibility {compat})")

    surface = _surface_similarity(a, b)
    if surface is not None:
        signals.append(f"same-language character n-gram cosine {surface:.2f}")
    tsim, tparts = translation_similarity(a, b)
    if tsim is not None:
        signals.append(f"translation-assisted English similarity {tsim:.2f} (token Jaccard {tparts['token_jaccard']:.2f}, "
                       f"trigram cosine {tparts['trigram_cosine']:.2f}); supporting evidence only, never sufficient alone")
    emb = None
    provider = _EMBEDDING_PROVIDER
    if provider is not None:
        try:
            va, vb = _embedding_pair if _embedding_pair is not None else provider.embed([a.text, b.text])
            emb = round(_cosine_vec(list(va), list(vb)), 4)
            signals.append(f"embedding cosine {emb:.2f} from provider {provider.name} {provider.version} "
                           "(score component only; verdict rules unchanged)")
        except Exception as exc:  # provider failures must not break matching
            signals.append(f"embedding provider {getattr(provider, 'name', '?')} failed: {type(exc).__name__}")

    # --- score ---------------------------------------------------------------------------------
    name_score = min(1.0, 0.7 * len(strong_names) + 0.35 * len(weak_names))
    num_score = min(1.0, 0.7 * len(strong_nums) + 0.35 * len(weak_nums))
    anchor = 1 - (1 - name_score) * (1 - num_score)
    comps = [(_W_CONCEPT, cj), (_W_ANCHOR, anchor), (_W_STYPE, compat)]
    if surface is not None:
        comps.append((_W_SURFACE, surface))
    if tsim is not None:
        comps.append((_W_TRANS, tsim))
    if emb is not None:
        comps.append((_W_EMB, max(0.0, emb)))
    score = sum(wt * x for wt, x in comps) / sum(wt for wt, _ in comps)
    if conflicts:
        score *= 0.9
    if neg_mismatch:
        score *= 0.9
    score = round(max(0.0, min(1.0, score)), 4)

    # --- verdict -------------------------------------------------------------------------------
    support = max([s for s in (surface, tsim) if s is not None], default=0.0)
    anchored = bool(strong_names or strong_nums or (len(weak_names) + len(weak_nums)) >= 2)
    concept_ok = bool(shared_keys) and (cj >= CONCEPT_THRESHOLD or support >= SUPPORT_SIM_THRESHOLD)
    # One shared place/actor name plus a single shared concept is topic-level evidence ("protests in Paris").
    # Without a shared specific number, require two shared concepts, two shared names, or a same-kind
    # number conflict (both passages quantify the same thing).
    if concept_ok and anchored and not strong_nums and len(shared_keys) < 2 and len(name_matches) < 2 and not conflicts:
        concept_ok = False
        signals.append("anchored by a single name and only one shared concept: treated as topic-level overlap")
    if anchored and concept_ok and predicate_ok and not disjoint_years:
        if neg_mismatch or conflicts:
            verdict = "possible_contradiction"
            signals.append("rule: anchored (names/numbers) + concept overlap, but "
                           + ("negation mismatch" if neg_mismatch else "") + (" and " if neg_mismatch and conflicts else "")
                           + ("conflicting numbers" if conflicts else ""))
        else:
            verdict = "likely_same_claim"
            signals.append("rule: anchored by shared names/numbers + sufficient concept overlap + compatible predicates")
    else:
        related = (bool(shared_keys) and cj >= RELATED_CONCEPT_THRESHOLD) or bool(strong_names) \
            or any(len(m["key"]) >= 4 for m in name_matches) \
            or (tsim is not None and tsim >= TRANSLATION_RELATED_THRESHOLD) \
            or (surface is not None and surface >= SURFACE_RELATED_THRESHOLD)
        verdict = "related_topic" if related else "unrelated"
        why = []
        if not anchored:
            why.append("no anchoring shared names/numbers")
        if not concept_ok:
            why.append("insufficient concept overlap")
        if not predicate_ok:
            why.append("different claim predicates")
        if disjoint_years:
            why.append("different years")
        signals.append(f"rule: {verdict} ({'; '.join(why) or 'n/a'})")

    return MatchResult(
        score=score,
        verdict=verdict,
        shared_concepts=shared_concepts,
        shared_names=[m["key"] for m in name_matches],
        shared_numbers=[n["key"] for n in shared_nums],
        conflicting_numbers=conflicts,
        negation_mismatch=neg_mismatch,
        translation_similarity=tsim,
        signals=signals,
        method_version=METHOD_VERSION,
    )


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------


def cluster_passages(items: list[tuple[str, PassageFeatures]], threshold: float = 0.55) -> list[dict]:
    """Single-link clusters over ``likely_same_claim`` edges with ``score >= threshold`` ONLY.

    ``related_topic`` and ``possible_contradiction`` pairs never link passages. Concept weights are
    multiplied by batch rarity ``1 + ln(N / df)``. Clusters of size 1 are omitted. Deterministic:
    clusters are ordered by their first member's input position.
    """
    items = list(items or [])
    n = len(items)
    if n < 2:
        return []
    df = Counter(k for _, f in items for k in set(_keys(f)))
    weights = {k: 1.0 + math.log(n / c) for k, c in df.items()}
    vecs = None
    provider = _EMBEDDING_PROVIDER
    if provider is not None:
        try:
            vecs = provider.embed([f.text for _, f in items])
        except Exception:
            vecs = None
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    results: dict[tuple[int, int], MatchResult] = {}
    for i in range(n):
        for j in range(i + 1, n):
            pair = (vecs[i], vecs[j]) if vecs is not None else None
            r = match(items[i][1], items[j][1], concept_weights=weights, _embedding_pair=pair)
            results[(i, j)] = r
            if r.verdict == "likely_same_claim" and r.score >= threshold:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    clusters = []
    for root in sorted(groups):
        members = groups[root]
        if len(members) < 2:
            continue
        need = max(2, math.ceil(len(members) / 2))
        cc = Counter(c for i in members for c in items[i][1].concepts)
        nc = Counter(k for i in members for k in items[i][1].names)
        langs: list[str] = []
        for i in members:
            if items[i][1].language not in langs:
                langs.append(items[i][1].language)
        pairwise = []
        for x in range(len(members)):
            for y in range(x + 1, len(members)):
                i, j = members[x], members[y]
                r = results[(i, j)]
                pairwise.append({"a": items[i][0], "b": items[j][0], "score": r.score, "verdict": r.verdict,
                                 "linked": r.verdict == "likely_same_claim" and r.score >= threshold})
        clusters.append({
            "members": [items[i][0] for i in members],
            "languages": langs,
            "core_concepts": [c for c, k in sorted(cc.items(), key=lambda kv: (-kv[1], kv[0])) if k >= need],
            "core_names": [c for c, k in sorted(nc.items(), key=lambda kv: (-kv[1], kv[0])) if k >= need],
            "pairwise": pairwise,
            "method_version": METHOD_VERSION,
        })
    return clusters
