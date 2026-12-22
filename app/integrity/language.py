"""
Deterministic multilingual language identification for the integrity layer.

What it does
------------
* Splits text into sentences (``split_sentences``) with offsets into the ORIGINAL string.
* Identifies the language of each sentence (``identify_segment``) from script statistics plus small
  hand-written cue lists (function words, distinctive letters, a few orthographic patterns).
* Aggregates sentence results by letter count into a ``LanguageProfile`` (``identify``), flagging
  code-switching across sentences (``is_multilingual``).

Supported codes: en, fr, es, pt, de, tr, ru, uk, ar, fa, ur, hi, zh-Hans, zh-Hant, zh (Han text with no
Simplified/Traditional evidence), ar-Latn (Arabizi), ru-Latn (romanized Russian) and ``und``.

Honest limits
-------------
* This is a cue-counting heuristic, not a statistical model. It has only been checked against a small
  developer-authored synthetic evaluation set (see ``app/integrity/data/eval``); no language in the
  registry is validated on independent data (``LanguageInfo.validated`` is False everywhere).
* Closely related languages that are NOT registered will be mislabelled as the nearest registered one
  (e.g. Bulgarian/Serbian Cyrillic -> ru/uk or ``und``, Catalan/Galician/Italian -> es/pt/fr, Marathi/Nepali
  -> hi, Pashto/Kurdish/Sindhi -> fa/ur/ar, Japanese kanji-only text -> zh).
* Arabic dialect output is limited to a note listing which marker words were seen; the language stays
  ``ar``. Marker lists are short and several markers are shared between dialects.
* The Simplified/Traditional decision uses a small table (~140 characters); it is not OpenCC.
* Hashtags, @mentions, URLs, e-mail addresses, digits and emoji are ignored as language evidence, so a
  post consisting only of hashtags is ``und`` by design.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from typing import Iterable

METHOD_VERSION = "langid-v1"

_DEV_NOTE = "developer-authored evaluation only; not validated on independent data"


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LanguageInfo:
    code: str
    name: str
    scripts: tuple
    validated: bool = False
    notes: str = _DEV_NOTE


LANGUAGES: dict[str, LanguageInfo] = {}
_STOPWORDS: dict[str, frozenset] = {}


def _fold_token(tok: str) -> str:
    """Lookup key for cue words: NFC, Turkish dotted I, lowercase, Arabic-script yeh/kaf/alef folding."""
    tok = unicodedata.normalize("NFC", tok).replace("İ", "i").lower()
    return tok.translate(_ARABIC_LOOKUP_FOLD)


_ARABIC_LOOKUP_FOLD = {
    0x064A: "\u06cc",  # ي -> ی
    0x0649: "\u06cc",  # ى -> ی
    0x0643: "\u06a9",  # ك -> ک
    0x0623: "\u0627",  # أ -> ا
    0x0625: "\u0627",  # إ -> ا
    0x0622: "\u0627",  # آ -> ا
    0x0671: "\u0627",  # ٱ -> ا
    0x0640: None,  # tatweel
    **{cp: None for cp in range(0x064B, 0x0660)},  # tashkeel
    0x0670: None,
}


def register_language(info: LanguageInfo, stopwords: Iterable[str] = ()) -> None:
    """Add or replace a registry entry and (optionally) its function-word cue list.

    Any registered language whose ``scripts`` contains the dominant script of a segment becomes a
    candidate for that segment and is scored by its stopwords. (Han-script text is handled by the
    built-in Simplified/Traditional logic and does not use registered stopwords.)
    """
    if not isinstance(info, LanguageInfo):
        raise TypeError("info must be a LanguageInfo")
    if not info.code or not isinstance(info.scripts, tuple) or not info.scripts:
        raise ValueError("LanguageInfo needs a non-empty code and a non-empty tuple of scripts")
    LANGUAGES[info.code] = info
    words = frozenset(_fold_token(w) for w in stopwords if w and w.strip())
    if words or info.code not in _STOPWORDS:
        _STOPWORDS[info.code] = words


def unregister_language(code: str) -> None:
    """Remove a registry entry (mainly for tests and experiments)."""
    LANGUAGES.pop(code, None)
    _STOPWORDS.pop(code, None)


def get_stopwords(code: str) -> frozenset:
    """Folded function-word cue list for ``code`` (empty if none)."""
    return _STOPWORDS.get(code, frozenset())


def language_name(code: str) -> str:
    if code == "und":
        return "Undetermined"
    info = LANGUAGES.get(code)
    return info.name if info else code


# Function-word cue lists. Kept short and deliberately common; shared words are split between
# candidates at scoring time, so overlap (e.g. "de", "que", "a") is allowed.
_BUILTIN_STOPWORDS: dict[str, str] = {
    "en": """a am new the and of to in is are was were be been that this these those for it its with by on not
        he she they we you i my your our their at from have has had will would there which what who
        been said after about more than but or an also very can could should into over because why how
        when where just do does did don't it's no yes hello thanks thank please today people""",
    "fr": """le la les des du de un une et est sont dans pour pas que qui sur avec au aux ce cette ces
        il elle ils elles nous vous je ne plus par mais ou été très être avoir ont leur aussi comme selon
        après depuis entre sans sous se sa son ses mon ma tout tous fait aujourd'hui demain hier encore
        déjà chez y à où bonjour merci oui a nouveau nouvelle nouvelles nouveaux était notre votre leurs
        cela ça lors donc alors""",
    "es": """el la los las de del y en que un una es por con para no se su sus al lo como más pero muy
        está están este esta estos hay ha han fue ser sobre también según entre hasta desde todo cuando
        donde porque ya hoy mañana ayer nos les sin qué cómo yo tiene son era puede otro hola gracias sí
        a nuevo nueva nuevos nuevas ese esa eso aquí dijo""",
    "pt": """o a os as de do da dos das e em no na nos nas um uma que é por com para não se seu sua ao à
        como mais mas muito está estão este esta isso isto foi ser sobre também segundo entre até desde
        quando onde porque já hoje amanhã ontem eu você ele ela eles tem são era pelo pela vai há ainda
        depois obrigado obrigada olá sim novo nova novos novas aqui disse nesta neste foram pelos pelas bom boa
        tudo bem""",
    "de": """der die das und ist nicht ein eine einen dem den des zu mit auf für von im sich auch es sie
        er wir ich du aber oder wird werden wurde hat haben sind war bei nach aus heute morgen gestern noch
        schon sehr wie dass kein keine nur um über unter vor durch gegen mehr viele laut danke hallo ja
        neue neuen neuer wurden sein ihre ihr einem einer zum zur am""",
    "tr": """ve bir bu da de için icin ile ne gibi çok cok olan olarak ama daha en ki mi mı mu mü o şu her
        var yok değil degil sonra kadar göre ben sen biz siz onlar bugün yarın dün ise veya hem çünkü şimdi
        oldu olacak ediyor etti yeni büyük merhaba teşekkürler tesekkurler evet hayır olduğu üzerinde
        sırasında tarafından açıklamada günü""",
    "ru": """и в не на что с по это как а но он она они мы вы я к из за у о от для был была были будет уже
        или так его ее её их при после только также сегодня завтра вчера когда где все всё очень есть нет
        этот эта который которые может чтобы если году года привет спасибо да""",
    "uk": """і й в у не на що з із зі по це як а але він вона вони ми ви я до від за для був була були буде
        вже або так його її їх при після тільки також сьогодні завтра вчора коли де все дуже є немає цей ця
        який які може щоб якщо році року привіт дякую так""",
    "ar": """في من على إلى الى أن ان هذا هذه التي الذي كان كانت عن مع قال تم بعد كل أو هو هي لا ما لم لن
        قد عند حتى بين ذلك اليوم غدا أمس يوم إن وقد كما حيث أيضا ليس نحن أنا هم سوف لقد منذ خلال ضد حول
        شكرا مرحبا""",
    "fa": """و در به از که این آن را با است برای یک تا بر شد می هم اما یا نیز باید خود هر ما شما او
        آنها من امروز فردا دیروز بود شده کرد کند نمی هست نیست خیلی چه چرا کجا وی گفت اینکه پس ولی سلام
        ممنون مرسی""",
    "ur": """اور کے کی کا میں ہے ہیں سے کو نے پر یہ وہ کہ ایک تھا تھی تھے گیا گئی کیا بھی نہیں ہو ہوں رہا
        رہی لیے لئے آج بہت اب جب تک ساتھ مطابق کر کرنے والے ہم آپ میرے گا گی شکریہ""",
    "hi": """है हैं का की के में से को और यह वह था थी थे पर एक भी नहीं लिए कर किया गया हो रहा रही ने तो
        आज कल बहुत अनुसार होगा जो कि हम आप धन्यवाद नमस्ते""",
    # Romanized Arabic (Arabizi). Ambiguous items (ana, el, men, fi, ya, bas, tamam, mesh) left out.
    "ar-Latn": """inshallah inshalla nshallah enshallah habibi habibti 7abibi 7abibti ya3ni yalla yallah
        mashallah wallah wallahi shukran khalas 5alas ahlan marhaba kheir khair tayeb tayyeb hayda haida
        kaman kman bukra bokra lazem lazim mafi mafish ma3lesh ma3lish ba3d 3ala ma3a alhamdulillah
        hamdulillah el7amdulillah mabrouk mabrook shway shwaya shwayya keda kida bta3 3ayez 3ayz msh mish
        feen fein leh ezay izay ezzayak izzayak keefak kifak kifik shou hek heik lissa lessa ba2a kteer
        ktir akeed salamtak""",
    # Romanized Russian ("translit"). Ambiguous items (da, net, ya, tam, dela) left out.
    "ru-Latn": """privet spasibo poka kak ochen khorosho horosho harasho segodnya zavtra vchera pozhaluysta
        pozhalujsta pojaluysta nichego normalno davai davay bratan kogda gde pochemu potomu chto shto eto
        tozhe vsyo mne menya tebya nado budet seychas sejchas seichas mozhno nelzya konechno ladno
        zdravstvuyte dobroe rebyata druzya""",
}

# Arabic dialect marker words (indicative only; several are shared between dialects).
ARABIC_DIALECT_MARKERS: dict[str, tuple] = {
    "Egyptian": ("ازاي", "إزاي", "عايز", "عايزة", "عاوز", "مش", "دلوقتي", "كده", "أوي", "اوي", "بتاع", "فين", "إيه", "ايه", "ليه"),
    "Levantine": ("شو", "هيك", "كتير", "بدي", "بدك", "هلق", "هلأ", "منيح", "لسا", "هون", "هيدا", "هاد", "كيفك"),
    "Gulf": ("شلون", "وايد", "زين", "ابي", "أبغى", "ابغى", "هالحين", "الحين", "شنو", "عساك"),
    "Maghrebi": ("بزاف", "واش", "دابا", "بغيت", "ديال", "مزيان", "كيفاش", "علاش", "برشا", "ياسر", "توا"),
}

_BUILTIN_INFO = [
    ("en", "English", ("Latin",), ""),
    ("fr", "French", ("Latin",), ""),
    ("es", "Spanish", ("Latin",), "Confusable with Portuguese on short text; Catalan/Galician not registered."),
    ("pt", "Portuguese", ("Latin",), "Confusable with Spanish on short text."),
    ("de", "German", ("Latin",), "Dutch/Scandinavian not registered."),
    ("tr", "Turkish", ("Latin",), "Diacritic-less Turkish relies on function words only."),
    ("ru", "Russian", ("Cyrillic",), "Other Cyrillic languages (bg, sr, be, kk) are not registered."),
    ("uk", "Ukrainian", ("Cyrillic",), "Separated from Russian by і ї є ґ and function words."),
    ("ar", "Arabic", ("Arabic",), "Dialect is reported only as a note from marker words."),
    ("fa", "Persian", ("Arabic",), "Dari is not separated from Iranian Persian."),
    ("ur", "Urdu", ("Arabic",), "Separated by Urdu-only letters and function words."),
    ("hi", "Hindi", ("Devanagari",), "Marathi/Nepali/Sanskrit not registered; may be labelled hi."),
    ("zh-Hans", "Chinese (Simplified)", ("Han",), "Small built-in Simplified/Traditional table, not OpenCC."),
    ("zh-Hant", "Chinese (Traditional)", ("Han",), "Small built-in Simplified/Traditional table, not OpenCC."),
    ("zh", "Chinese (script variant undetermined)", ("Han",), "Returned when no distinguishing characters occur."),
    ("ar-Latn", "Arabic (Arabizi, Latin script)", ("Latin",), "Digit-letters (2 3 5 6 7 9) and a short word list."),
    ("ru-Latn", "Russian (romanized)", ("Latin",), "Short word list only; confidence capped low."),
]

for _code, _name, _scripts, _extra in _BUILTIN_INFO:
    register_language(
        LanguageInfo(_code, _name, _scripts, False, (_DEV_NOTE + (" " + _extra if _extra else "")).strip()),
        _BUILTIN_STOPWORDS.get(_code, "").split(),
    )
# Dialect marker words are also evidence for Arabic itself.
_STOPWORDS["ar"] = _STOPWORDS["ar"] | frozenset(_fold_token(w) for ws in ARABIC_DIALECT_MARKERS.values() for w in ws)
_DIALECT_LOOKUP = {name: frozenset(_fold_token(w) for w in ws) for name, ws in ARABIC_DIALECT_MARKERS.items()}

_LATIN_CAPS = {"ru-Latn": 0.5, "ar-Latn": 0.85}

# ---------------------------------------------------------------------------
# Simplified / Traditional Chinese table (simplified, traditional). Only characters that are, in practice,
# used exclusively in one variant are listed. Shared by normalize.py for Traditional->Simplified folding.
# ---------------------------------------------------------------------------
ZH_PAIRS: tuple = tuple(
    (p[0], p[1])
    for p in """国國 这這 说說 时時 们們 对對 发發 会會 来來 为為 经經 与與 个個 过過 还還 进進 实實 现現 产產 动動
    长長 门門 问問 间間 关關 开開 车車 东東 书書 学學 气氣 电電 业業 华華 广廣 从從 无無 体體 头頭 见見 认認 让讓
    记記 话話 语語 读讀 请請 谁誰 应應 网網 马馬 龙龍 万萬 亿億 当當 战戰 军軍 区區 选選 举舉 报報 难難 边邊 达達
    运運 机機 场場 统統 总總 张張 双雙 价價 钱錢 银銀 将將 灾災 卫衛 护護 际際 处處 务務 调調 观觀 欢歡 乐樂 买買
    卖賣 写寫 听聽 讲講 习習 热熱 环環 计計 数數 线線 级級 视視 节節 预預 测測 风風 阳陽 阴陰 温溫 号號 员員 质質
    资資 义義 农農 医醫 药藥 疗療 职職 济濟 贸貿 币幣 乡鄉 县縣 岛島 湾灣 么麼 吗嗎 两兩 样樣 爱愛 觉覺 据據 称稱
    杀殺 袭襲 击擊 签簽 涨漲 减減 赢贏 辞辭 闭閉 伤傷 毁毀 离離 岁歲 导導 显顯 讽諷 恶惡 汉漢 历歷 钟鐘 适適 胜勝
    艺藝 术術 图圖 馆館 阵陣 尔爾 罗羅 苏蘇 韩韓""".split()
    if len(p) == 2 and p[0] != p[1]
)
_SIMP_ONLY = frozenset(s for s, _ in ZH_PAIRS)
_TRAD_ONLY = frozenset(t for _, t in ZH_PAIRS)


# ---------------------------------------------------------------------------
# Script handling
# ---------------------------------------------------------------------------


def _char_script(ch: str) -> str | None:
    """Script name of a letter/mark, or None for non-letters (digits, punctuation, emoji, combining marks)."""
    cat = unicodedata.category(ch)
    if cat[0] not in "LM":
        return None
    o = ord(ch)
    if 0x0300 <= o <= 0x036F:
        return None  # generic combining diacritics inherit the base letter's script
    if o < 0x0250 or 0x1E00 <= o <= 0x1EFF or 0x0250 <= o <= 0x02AF:
        return "Latin" if cat[0] == "L" else None
    if 0x0370 <= o <= 0x03FF or 0x1F00 <= o <= 0x1FFF:
        return "Greek"
    if 0x0400 <= o <= 0x052F:
        return "Cyrillic"
    if 0x0590 <= o <= 0x05FF:
        return "Hebrew"
    if 0x0600 <= o <= 0x06FF or 0x0750 <= o <= 0x077F or 0x08A0 <= o <= 0x08FF or 0xFB50 <= o <= 0xFDFF or 0xFE70 <= o <= 0xFEFF:
        return "Arabic"
    if 0x0900 <= o <= 0x097F:
        return "Devanagari"
    if 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF:
        return "Kana"
    if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x2FFFF:
        return "Han"
    if 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F:
        return "Hangul"
    return "Other"


_URL_RE = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|info|io|gov|edu|ru|ua|ir|cn|tw|hk|uk|de|fr|es|pt|br|tr|ae|sa|eg|pk|in|ly)\b(?:/\S*)?",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_MENTION_RE = re.compile(r"(?<![\w@])@[^\s@]+")
_HASHTAG_RE = re.compile(r"(?<![\w#])#[^\s#]+")


def _clean(text: str) -> tuple[str, list[str]]:
    """Blank out URLs, e-mails, @mentions and #hashtags with spaces (length-preserving)."""
    ignored = []
    for label, rx in (("URL", _URL_RE), ("e-mail", _EMAIL_RE), ("@mention", _MENTION_RE), ("hashtag", _HASHTAG_RE)):
        if rx.search(text):
            ignored.append(label)
            text = rx.sub(lambda m: " " * len(m.group()), text)
    return text, ignored


def _script_counts(text: str) -> Counter:
    c: Counter = Counter()
    for ch in text:
        s = _char_script(ch)
        if s:
            c[s] += 1
    return c


def _tokens(text: str, script: str) -> list[str]:
    """Runs of letters (plus following combining marks) of one script, folded for cue lookup."""
    toks, cur = [], []
    for ch in text:
        s = _char_script(ch)
        if s == script or (cur and unicodedata.category(ch).startswith("M")):
            cur.append(ch)
        elif cur:
            toks.append("".join(cur))
            cur = []
    if cur:
        toks.append("".join(cur))
    return [_fold_token(t) for t in toks]


# ---------------------------------------------------------------------------
# Sentence splitting
# ---------------------------------------------------------------------------

_STRONG_TERMINALS = set("。！？؟۔।॥")
_WEAK_TERMINALS = set(".!?…")
_CLOSERS = set("\"')]}»”’」』›")
_NEWLINES = set("\n\r\u2028\u2029\x0b\x0c")
_ABBREVIATIONS = frozenset(
    "mr mrs ms dr prof st vs e.g i.e u.s u.k u.n jr sr gen col lt sgt rep sen gov inc ltd co corp jan feb mar apr "
    "jun jul aug sep sept oct nov dec mme mlle sra bzw z.b usw ca approx т.е т.д им ул".split()
)


def _is_abbreviation(text: str, start: int, dot: int) -> bool:
    j = dot
    while j > start and not text[j - 1].isspace():
        j -= 1
    word = text[j:dot].lstrip("\"'([«“")
    if not word:
        return False
    if len(word) == 1 and word.isalpha() and word.isupper():
        return True  # initial, e.g. "J. Smith"
    return word.lower() in _ABBREVIATIONS


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Sentence spans as (start, end) offsets into the ORIGINAL ``text``.

    Splits on . ! ? … (when followed by whitespace/end, skipping common abbreviations, initials and
    decimals), on 。！？؟۔।॥ unconditionally, and on newlines. Each span is trimmed of surrounding
    whitespace; every non-whitespace character of ``text`` falls inside exactly one span.
    """
    if not text:
        return []
    spans: list[tuple[int, int]] = []

    def add(s: int, e: int) -> None:
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if s < e:
            spans.append((s, e))

    n, start, i = len(text), 0, 0
    while i < n:
        ch = text[i]
        if ch in _NEWLINES:
            add(start, i)
            start = i + 1
            i += 1
            continue
        if ch in _STRONG_TERMINALS or ch in _WEAK_TERMINALS:
            j = i + 1
            while j < n and (text[j] in _STRONG_TERMINALS or text[j] in _WEAK_TERMINALS or text[j] in _CLOSERS):
                j += 1
            boundary = ch in _STRONG_TERMINALS or j >= n or text[j].isspace()
            if boundary and ch == "." and j < n and j == i + 1 and _is_abbreviation(text, start, i):
                boundary = False
            if boundary:
                add(start, j)
                start = j
            i = j
            continue
        i += 1
    add(start, n)
    return spans


# ---------------------------------------------------------------------------
# Cue scoring
# ---------------------------------------------------------------------------

# Distinctive characters: char -> {language: weight}; contribution = weight * min(count, 3).
_CHAR_CUES: dict[str, dict[str, float]] = {
    "ñ": {"es": 2.0}, "¿": {"es": 2.0}, "¡": {"es": 2.0},
    "ã": {"pt": 2.0}, "õ": {"pt": 2.0},
    "ß": {"de": 2.0}, "ä": {"de": 1.5},
    "ö": {"de": 0.75, "tr": 0.75}, "ü": {"de": 0.75, "tr": 0.75},
    "ğ": {"tr": 2.0}, "ı": {"tr": 2.0}, "ş": {"tr": 2.0},
    "ç": {"fr": 0.5, "pt": 0.5, "tr": 0.5},
    "è": {"fr": 1.5}, "ù": {"fr": 1.5}, "œ": {"fr": 2.0}, "ë": {"fr": 1.0}, "ï": {"fr": 1.0}, "î": {"fr": 1.0}, "û": {"fr": 1.0},
    "ê": {"fr": 0.75, "pt": 0.75}, "â": {"fr": 0.5, "pt": 0.5}, "ô": {"fr": 0.5, "pt": 0.5}, "à": {"fr": 0.75, "pt": 0.75},
    "é": {"fr": 0.5, "es": 0.25, "pt": 0.25},
    "á": {"es": 0.5, "pt": 0.5}, "í": {"es": 0.5, "pt": 0.5}, "ó": {"es": 0.5, "pt": 0.5}, "ú": {"es": 0.5, "pt": 0.5},
    "і": {"uk": 2.0}, "ї": {"uk": 2.0}, "є": {"uk": 2.0}, "ґ": {"uk": 2.0},
    "ы": {"ru": 2.0}, "э": {"ru": 2.0}, "ъ": {"ru": 2.0}, "ё": {"ru": 2.0},
    # Urdu-only letters: ٹ ڈ ڑ ں ے ہ ھ
    "\u0679": {"ur": 1.5}, "\u0688": {"ur": 1.5}, "\u0691": {"ur": 1.5}, "\u06ba": {"ur": 1.5},
    "\u06d2": {"ur": 1.5}, "\u06c1": {"ur": 1.5}, "\u06be": {"ur": 1.5},
    # Persian/Urdu letters absent from standard Arabic: پ چ گ ک ی ; ژ and ۀ lean Persian
    "\u067e": {"fa": 0.6, "ur": 0.6}, "\u0686": {"fa": 0.6, "ur": 0.6}, "\u06af": {"fa": 0.6, "ur": 0.6},
    "\u06a9": {"fa": 0.6, "ur": 0.6}, "\u06cc": {"fa": 0.6, "ur": 0.6},
    "\u0698": {"fa": 1.0}, "\u06c0": {"fa": 1.0},
    # Arabic orthography: ة ى ي ك
    "\u0629": {"ar": 1.0}, "\u0649": {"ar": 0.75}, "\u064a": {"ar": 0.75}, "\u0643": {"ar": 0.75},
}

_ARABIZI_DIGIT_RE = re.compile(r"(?<![\w'])[a-z']*(?:[a-z][235679]|[235679][a-z])[a-z0-9']*(?![\w'])")
_ARABIZI_EXCLUDE_RE = re.compile(r"\d+(?:st|nd|rd|th|s|am|pm|k|m|km|kg|g|x|h|d|mm|cm|mb|gb|fa)|[a-z]\d[a-z]|[a-z]+\d+")

# (language, weight, cap, compiled regex) applied to the lowercased cleaned segment.
_REGEX_CUES: list[tuple[str, float, int, re.Pattern]] = [
    ("pt", 1.0, 3, re.compile(r"ç[ãõ]o|ções|ões\b|ão\b")),
    ("pt", 0.75, 3, re.compile(r"\w(?:dade|dades)\b|\w(?:nh|lh)\w")),
    ("es", 1.0, 3, re.compile(r"ción\b|ciones\b")),
    ("es", 0.75, 3, re.compile(r"\w(?:dad|dades)\b|\bll\w")),
    ("fr", 0.5, 3, re.compile(r"\w(?:eaux?|eux|ées?|aient|ait)\b")),
    ("en", 0.5, 3, re.compile(r"\w{2,}ing\b")),
    ("tr", 0.5, 3, re.compile(r"\w(?:ler|lar)(?:i|ı|in|ın|e|a|de|da|den|dan)\b|\w(?:iyor|ıyor|uyor|üyor)\b")),
    ("de", 0.5, 3, re.compile(r"\w(?:ung|heit|keit)(?:en)?\b|sch")),
    ("fr", 1.0, 3, re.compile(r"(?<![^\W\d_])(?:l|d|j|qu|n|s|c|m|t)['’](?=[^\W\d_])")),
    ("ar", 0.5, 3, re.compile(r"(?<!\w)[وفبل]?ال\w{2,}")),
    ("fa", 1.0, 3, re.compile(r"(?<!\w)ن?می\u200c")),
    ("ru-Latn", 2.0, 2, re.compile(r"\bkak dela\b")),
]


def _arabizi_digit_tokens(lower: str) -> list[str]:
    out = []
    for m in _ARABIZI_DIGIT_RE.finditer(lower):
        tok = m.group().strip("'")
        if sum(c.isalpha() for c in tok) < 2 or _ARABIZI_EXCLUDE_RE.fullmatch(tok):
            continue
        out.append(tok)
    return out


def _dialect_note(tokens: list[str]) -> str | None:
    hits: dict[str, list[str]] = {}
    for tok in tokens:
        forms = [tok]
        if len(tok) > 3 and tok[0] in "وف":
            forms.append(tok[1:])
        for name, words in _DIALECT_LOOKUP.items():
            for f in forms:
                if f in words and f not in hits.get(name, []):
                    hits.setdefault(name, []).append(f)
    if not hits:
        return None
    names = sorted(hits, key=lambda n: (-len(hits[n]), n))
    note = "dialect markers: " + ", ".join(names)
    if len(names) > 1:
        note += " (mixed or ambiguous)"
    words = sorted({w for ws in hits.values() for w in ws})
    return note + " [" + " ".join(words) + "]; indicative only, language kept as ar"


@dataclass
class _Analysis:
    language: str
    script: str
    confidence: float
    notes: list[str]
    letters: int


def _confidence(top: float, total: float) -> float:
    if top <= 0 or total <= 0:
        return 0.0
    share = top / total
    strength = 1.0 - math.exp(-top / 2.5)
    return share * (0.35 + 0.64 * strength)


def _identify_han(cleaned: str, counts: Counter, notes: list[str]) -> tuple[str, float]:
    han, kana = counts.get("Han", 0), counts.get("Kana", 0)
    if kana and kana >= 0.1 * (han + kana):
        notes.append("Japanese kana detected; Japanese is not in the registry")
        return "und", 0.0
    s = sum(1 for ch in cleaned if ch in _SIMP_ONLY)
    t = sum(1 for ch in cleaned if ch in _TRAD_ONLY)
    if s == 0 and t == 0:
        notes.append("no Simplified/Traditional distinguishing characters; returned generic zh")
        return "zh", 0.6
    if s and t:
        notes.append(f"both Simplified ({s}) and Traditional ({t}) characters present")
    if s == t:
        notes.append("Simplified/Traditional evidence tied; returned generic zh")
        return "zh", 0.4
    lang = "zh-Hans" if s > t else "zh-Hant"
    margin = abs(s - t) / (s + t)
    conf = 0.5 + 0.49 * margin * (1.0 - math.exp(-max(s, t) / 2.0))
    notes.append(f"{'Simplified' if s > t else 'Traditional'}-only characters: {max(s, t)}")
    return lang, conf


def _analyze(text: str) -> _Analysis:
    notes: list[str] = []
    if not text or not text.strip():
        return _Analysis("und", "None", 0.0, ["empty text"], 0)
    cleaned, ignored = _clean(text)
    if ignored:
        notes.append("ignored as language evidence: " + ", ".join(ignored))
    counts = _script_counts(cleaned)
    total = sum(counts.values())
    if total == 0:
        notes.append("no letters (only digits, emoji, symbols, URLs, mentions or hashtags)")
        return _Analysis("und", "None", 0.0, notes, 0)
    ranked_scripts = sorted(counts, key=lambda s: (-counts[s], s))
    dominant = ranked_scripts[0]
    if len(ranked_scripts) > 1:
        second = ranked_scripts[1]
        if counts[second] >= 3 and counts[second] / total >= 0.15:
            shares = ", ".join(f"{s} {round(100 * counts[s] / total)}%" for s in ranked_scripts if counts[s] / total >= 0.05)
            notes.append("mixed scripts: " + shares)
    mixed = any(n.startswith("mixed scripts") for n in notes)
    effective = total + counts.get("Han", 0)  # a Han character carries roughly word-level information
    if effective < 3:
        notes.append(f"too short to decide ({total} letters)")
        return _Analysis("und", dominant, 0.0, notes, total)

    if dominant in ("Han", "Kana"):
        lang, conf = _identify_han(cleaned, counts, notes)
        script = "Han" if lang != "und" else dominant
    else:
        script = dominant
        lang, conf = _score_generic(cleaned, dominant, notes)

    if lang != "und":
        if effective < 12:
            conf = min(conf, 0.35)
            notes.append(f"short text ({total} letters); low confidence")
        elif effective < 30:
            conf *= 0.9
        if mixed:
            conf *= 0.9
    return _Analysis(lang, script, round(max(0.0, min(1.0, conf)), 3), notes, total)


def _score_generic(cleaned: str, script: str, notes: list[str]) -> tuple[str, float]:
    order = {c: i for i, c in enumerate(LANGUAGES)}
    cands = [c for c, info in LANGUAGES.items() if script in info.scripts]
    if not cands:
        notes.append(f"no registered language uses the {script} script")
        return "und", 0.0
    tokens = _tokens(cleaned, script)
    scores = {c: 0.0 for c in cands}
    for tok in tokens:
        owners = [c for c in cands if tok in _STOPWORDS.get(c, ())]
        for c in owners:
            scores[c] += 1.0 / len(owners)
    lower = unicodedata.normalize("NFC", cleaned).replace("İ", "i").lower()
    char_counts = Counter(ch for ch in lower if ch in _CHAR_CUES)
    for ch, cnt in char_counts.items():
        for lang, w in _CHAR_CUES[ch].items():
            if lang in scores:
                scores[lang] += w * min(cnt, 3)
    for lang, w, cap, rx in _REGEX_CUES:
        if lang in scores:
            hits = len(rx.findall(lower))
            if hits:
                scores[lang] += w * min(hits, cap)
    if "ar-Latn" in scores:
        digit_toks = _arabizi_digit_tokens(lower)
        if digit_toks:
            scores["ar-Latn"] += 1.5 * min(len(digit_toks), 4)

    ranked = sorted(cands, key=lambda c: (-scores[c], order[c]))
    top = ranked[0]
    top_s = scores[top]
    second_s = scores[ranked[1]] if len(ranked) > 1 else 0.0
    if top_s <= 0:
        if len(cands) == 1:
            notes.append(f"script-only inference: no {language_name(top)} function words found")
            return top, 0.45
        notes.append(f"no language cues found in {script} text")
        return "und", 0.0
    conf = _confidence(top_s, sum(scores.values()))
    if second_s > 0 and (top_s - second_s) / top_s < 0.25:
        notes.append(f"ambiguous: {top} vs {ranked[1]} (cue scores {top_s:.2f} vs {second_s:.2f})")
        conf *= 0.8
    if top in _LATIN_CAPS:
        conf = min(conf, _LATIN_CAPS[top])
    if top == "ar-Latn":
        notes.append("romanized Arabic (Arabizi) detected; transliterated text")
    elif scores.get("ar-Latn", 0) > 0:
        notes.append("Arabizi tokens present")
    if top == "ru-Latn":
        notes.append("romanized Russian detected; transliterated text, low confidence")
    elif scores.get("ru-Latn", 0) > 0:
        notes.append("romanized Russian tokens present")
    if top == "ar":
        d = _dialect_note(tokens)
        if d:
            notes.append(d)
    return top, conf


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclass
class LanguageSegment:
    start: int
    end: int
    text: str
    language: str
    script: str
    confidence: float
    notes: list[str] = field(default_factory=list)


@dataclass
class LanguageProfile:
    primary_language: str
    confidence: float
    scripts: dict[str, float]
    segments: list[LanguageSegment]
    is_multilingual: bool
    notes: list[str]
    method_version: str = METHOD_VERSION
    language_shares: dict[str, float] = field(default_factory=dict)

    @property
    def languages(self) -> list[str]:
        """Determined languages ordered by letter share."""
        return list(self.language_shares)

    def to_dict(self) -> dict:
        return asdict(self)


def identify_segment(text: str) -> tuple[str, str, float, list[str]]:
    """Identify one sentence-sized piece of text: (language, script, confidence 0..1, notes)."""
    a = _analyze(text)
    return a.language, a.script, a.confidence, a.notes


def _script_runs(text: str, s: int, e: int) -> list[tuple[int, int]]:
    """Sub-split a sentence span at script switches when a second script is substantial."""
    cleaned, _ = _clean(text[s:e])
    counts = _script_counts(cleaned)
    total = sum(counts.values())
    if len(counts) < 2:
        return [(s, e)]
    second = sorted(counts.values(), reverse=True)[1]
    if second < 12 or second / total < 0.25:
        return [(s, e)]
    runs: list[list] = []  # [start, end, script, letters]
    cur_script = None
    tok_start = None
    for i, ch in enumerate(cleaned):
        sc = _char_script(ch)
        if sc is None:
            tok_start = None
            continue
        if tok_start is None:
            tok_start = i
        if sc != cur_script:
            if runs:
                runs[-1][1] = tok_start
            runs.append([tok_start, len(cleaned), sc, 0])
            cur_script = sc
        runs[-1][3] += 1
    merged: list[list] = []
    for r in runs:
        # Runs of < 4 letters (a name, an acronym) are absorbed by the preceding run.
        if merged and (r[3] < 4 or merged[-1][2] == r[2]):
            merged[-1][1] = r[1]
            merged[-1][3] += r[3]
        else:
            merged.append(list(r))
    if len(merged) > 1 and merged[0][3] < 4:
        merged[1][0] = merged[0][0]
        merged[1][3] += merged[0][3]
        merged.pop(0)
    if merged:
        merged[0][0] = 0
        merged[-1][1] = len(cleaned)
    out = []
    for a, b, _, _ in merged:
        a2, b2 = s + a, s + b
        while a2 < b2 and text[a2].isspace():
            a2 += 1
        while b2 > a2 and text[b2 - 1].isspace():
            b2 -= 1
        if a2 < b2:
            out.append((a2, b2))
    return out or [(s, e)]


def identify(text: str) -> LanguageProfile:
    """Sentence-level identification aggregated by letter count.

    ``confidence`` is the letter-weighted mean confidence of segments in the primary language multiplied
    by that language's share of determined letters (raised to the whole-text confidence when the text is
    monolingual and the whole-text analysis agrees). ``is_multilingual`` requires at least two languages
    that each cover >= 15% of determined letters, >= 12 letters, and have a segment with confidence >= 0.45.
    """
    if not text or not text.strip():
        return LanguageProfile("und", 0.0, {}, [], False, ["empty text"], METHOD_VERSION, {})

    segments: list[LanguageSegment] = []
    letters: list[int] = []
    for s, e in split_sentences(text):
        for ss, ee in _script_runs(text, s, e):
            a = _analyze(text[ss:ee])
            segments.append(LanguageSegment(ss, ee, text[ss:ee], a.language, a.script, a.confidence, list(a.notes)))
            letters.append(a.letters)

    cleaned, _ = _clean(text)
    counts = _script_counts(cleaned)
    total_letters = sum(counts.values())
    scripts = {sc: round(n / total_letters, 3) for sc, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))} if total_letters else {}

    weight: dict[str, float] = defaultdict(float)
    conf_weight: dict[str, float] = defaultdict(float)
    max_conf: dict[str, float] = defaultdict(float)
    for seg, n in zip(segments, letters):
        if seg.language == "und" or n == 0:
            continue
        weight[seg.language] += n
        conf_weight[seg.language] += n * seg.confidence
        max_conf[seg.language] = max(max_conf[seg.language], seg.confidence)

    notes: list[str] = []
    # Generic "zh" segments are attributed to the single determined Chinese variant, if any.
    variants = [v for v in ("zh-Hans", "zh-Hant") if v in weight]
    if "zh" in weight and len(variants) == 1:
        v = variants[0]
        weight[v] += weight.pop("zh")
        conf_weight[v] += conf_weight.pop("zh")
        max_conf[v] = max(max_conf[v], max_conf.pop("zh"))
        notes.append(f"undetermined Chinese segments attributed to {v}")

    whole = _analyze(text)
    determined = sum(weight.values())
    order = {c: i for i, c in enumerate(LANGUAGES)}
    if determined == 0:
        primary, conf = whole.language, whole.confidence
        shares: dict[str, float] = {primary: 1.0} if primary != "und" else {}
        multilingual = False
        for n_ in whole.notes:
            if n_ not in notes:
                notes.append(n_)
    else:
        ranked = sorted(weight, key=lambda c: (-weight[c], -conf_weight[c], order.get(c, 999), c))
        primary = ranked[0]
        shares = {c: round(weight[c] / determined, 3) for c in ranked}
        conf = conf_weight[primary] / determined
        significant = [
            c for c in ranked if weight[c] / determined >= 0.15 and weight[c] >= 12 and max_conf[c] >= 0.45
        ]
        multilingual = len(significant) >= 2
        if multilingual:
            notes.append("code-switching across segments: " + ", ".join(significant))
        if not multilingual:
            # A substantial run in a second SCRIPT is strong evidence of a second language even when the exact language
            # inside that script family is uncertain (e.g. Arabic vs Persian). Count it as multilingual, with a note.
            big_scripts = [sc for sc, n in counts.items() if total_letters and n / total_letters >= 0.15 and n >= 12]
            second = [c for c in ranked[1:] if weight[c] >= 12 and weight[c] / determined >= 0.15]
            if len(big_scripts) >= 2 and second:
                multilingual = True
                notes.append("multiple scripts with substantial text (" + ", ".join(sorted(big_scripts)) + "); "
                             "language within a script family may be uncertain: " + ", ".join([primary] + second))
        if not multilingual and whole.language == primary:
            conf = max(conf, whole.confidence)
    for seg in segments:
        for n_ in seg.notes:
            if n_ not in notes:
                notes.append(n_)
    return LanguageProfile(
        primary_language=primary,
        confidence=round(min(1.0, conf), 3),
        scripts=scripts,
        segments=segments,
        is_multilingual=multilingual,
        notes=notes,
        method_version=METHOD_VERSION,
        language_shares=shares,
    )
