"""Persuasive-framing / propaganda-technique CANDIDATE detector (lexicon based, explainable).

What this module does
---------------------
* Loads a configurable taxonomy of persuasion techniques (``data/framing_taxonomy.json``)
  and per-language lexical cues (``data/framing_lexicons.json``).
* ``detect_frames(text, language)`` splits the text into sentences (own splitter, offsets
  into the ORIGINAL text) and reports, per sentence and category, which cues matched,
  why, with what (deliberately capped) confidence, and which benign alternative
  interpretations an analyst should consider.
* ``detect_repetition(texts)`` finds identical / near-identical sentences that recur in
  several DISTINCT sources. It reports "repetition across sources" only.

What it does NOT do (honest limits)
-----------------------------------
* A candidate is a prompt for human review. It never establishes that a text is
  propaganda, false, intentional, coordinated or attributable to any actor.
* Lexical matching has no understanding of meaning: irony, negation outside the simple
  markers below, multi-sentence context, sarcasm, code-switching, transliteration and
  novel phrasings are missed or mis-read. Recall on paraphrased technique use is low.
* Confidence is at most "moderate" and only reflects cue agreement inside one sentence;
  it is not a calibrated probability.
* Categories that need outside context (omission, decontextualised quotes, fabricated
  authorities, impersonation, selective presentation, misleading framing) are never
  emitted.
* Cues contain no country, party, leader or ideology names, so the same wording is
  treated identically whoever uses it; but the lexicons were written by one developer
  and may still carry cultural or register bias, and coverage differs by language.
* Deterministic, standard library only, no network access.
"""

from __future__ import annotations

import bisect
import copy
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

METHOD_VERSION = "frames-lexicon-v1"
METHOD = "lexicon_cue_match"
REPETITION_METHOD = "normalized_sentence_match"

_DATA_DIR = Path(__file__).resolve().parent / "data"
TAXONOMY_PATH = _DATA_DIR / "framing_taxonomy.json"
LEXICON_PATH = _DATA_DIR / "framing_lexicons.json"

QUOTED_NOTE = "quoted or reported; may describe rather than use the technique"
DISTANCING_NOTE = "negated, debunked or described in the same sentence; may describe rather than use the technique"

# Word characters plus combining marks (Arabic harakat, Devanagari matras) so that
# phrase boundaries do not fall inside a word in those scripts.
_WORDCH = (
    r"[\w\u0300-\u036f\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed"
    r"\u0900-\u0903\u093a-\u094f\u0951-\u0957\u0962\u0963]"
)
# Optional Arabic proclitics (wa-, fa-, bi-, li-, ka- and the article al-).
_AR_PROCLITIC = "(?:[\u0648\u0641\u0628\u0644\u0643]?(?:\u0627\u0644)?)"
_NO_BOUNDARY_LANGS = frozenset({"zh", "_any"})

_SENT_TERMINATORS = frozenset(".!?\u3002\uff01\uff1f\u061f\u06d4\u0964\u2026\n\r")
_TRAILING_TERMINATORS = frozenset(".!?\u3002\uff01\uff1f\u061f\u06d4\u0964\u2026")
_TRAILING_CLOSERS = frozenset("\"'\u201d\u2019\u00bb\u300d\u300f)]\u3011\uff09")
_ABBREVIATIONS = frozenset(
    {
        "mr", "mrs", "ms", "dr", "prof", "st", "vs", "etc", "e.g", "i.e", "no", "nr",
        "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
        "gen", "col", "lt", "sgt", "rep", "sen", "gov", "inc", "ltd", "co", "jr", "sr",
        "fig", "approx", "dept", "mt", "ft", "art", "p", "pp", "vol", "cf", "al", "u.s",
        "u.k", "u.n", "z.b", "bzw", "usw", "ca", "mme", "mlle", "sra", "dra",
    }
)
_MAX_SENTENCE_CHARS = 1000

_OPEN_QUOTES = {"\u201c": "\u201d", "\u00ab": "\u00bb", "\u201e": "\u201c\u201d", "\u300c": "\u300d", "\u300e": "\u300f", "\u2039": "\u203a"}
_CLOSE_ONLY_QUOTES = frozenset("\u201d\u00bb\u300d\u300f\u203a")


@dataclass
class FrameCandidate:
    """One technique candidate in one sentence. Offsets index the ORIGINAL text."""

    category: str
    label: str
    start: int
    end: int
    excerpt: str
    cues: list[str] = field(default_factory=list)
    reason: str = ""
    method: str = METHOD
    method_version: str = METHOD_VERSION
    confidence: str = "low"
    alternative_interpretations: list[str] = field(default_factory=list)
    requires_context: bool = False
    language: str = "en"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class _Cue:
    category: str
    language: str
    pattern: str
    type: str
    weight: int
    note: str
    regex: re.Pattern
    unless: re.Pattern | None


@dataclass(frozen=True)
class _Lexicon:
    version: str
    languages: tuple[str, ...]
    cues: dict[str, tuple[_Cue, ...]]
    reporting: dict[str, re.Pattern]
    distancing: dict[str, re.Pattern]
    satire_start: re.Pattern | None
    satire_tag: re.Pattern | None


# --------------------------------------------------------------------------- taxonomy


@lru_cache(maxsize=1)
def _taxonomy_cached() -> dict:
    with TAXONOMY_PATH.open(encoding="utf-8") as fh:
        return json.load(fh)


def load_taxonomy() -> dict:
    """Return a copy of the framing taxonomy (safe to mutate)."""
    return copy.deepcopy(_taxonomy_cached())


def taxonomy_categories(supported_only: bool = False) -> list[dict]:
    """List taxonomy categories; ``supported_only`` keeps ``detector_supported`` ones.

    Note that ``repetition`` is detector-supported but cross-document: it is produced by
    :func:`detect_repetition`, never by :func:`detect_frames`.
    """
    cats = load_taxonomy().get("categories", [])
    if supported_only:
        cats = [c for c in cats if c.get("detector_supported")]
    return cats


def _sentence_categories() -> dict[str, dict]:
    return {
        c["id"]: c
        for c in _taxonomy_cached().get("categories", [])
        if c.get("detector_supported") and c.get("scope") == "sentence"
    }


# --------------------------------------------------------------------------- lexicon


def _compile_cue(entry: dict, lang: str) -> re.Pattern:
    pattern = entry["pattern"]
    if entry.get("type", "phrase") == "phrase":
        body = re.escape(pattern)
        body = body.replace("\\ ", r"\s+").replace(" ", r"\s+")
        body = re.sub("['\u2019]", "['\u2019]", body)
    else:
        body = pattern
    if lang in _NO_BOUNDARY_LANGS:
        return re.compile(f"(?:{body})", re.IGNORECASE)
    prefix = _AR_PROCLITIC if lang == "ar" else ""
    return re.compile(f"(?<!{_WORDCH}){prefix}(?:{body})(?!{_WORDCH})", re.IGNORECASE)


@lru_cache(maxsize=1)
def _load_lexicon() -> _Lexicon:
    with LEXICON_PATH.open(encoding="utf-8") as fh:
        raw = json.load(fh)
    allowed = _sentence_categories()
    cues: dict[str, tuple[_Cue, ...]] = {}
    for lang, by_cat in raw.get("cues", {}).items():
        compiled: list[_Cue] = []
        for cat, entries in by_cat.items():
            if cat not in allowed:  # never emit unsupported / non-sentence categories
                continue
            for entry in entries:
                weight = 2 if int(entry.get("weight", 1)) >= 2 else 1
                typ = entry.get("type", "phrase")
                if typ == "phrase" and lang not in _NO_BOUNDARY_LANGS and " " not in entry["pattern"].strip():
                    weight = 1  # single words never carry weight 2
                unless = entry.get("unless")
                compiled.append(
                    _Cue(
                        category=cat,
                        language=lang,
                        pattern=entry["pattern"],
                        type=typ,
                        weight=weight,
                        note=entry.get("note", "matched a lexical cue"),
                        regex=_compile_cue(entry, lang),
                        unless=re.compile(unless, re.IGNORECASE) if unless else None,
                    )
                )
        cues[lang] = tuple(compiled)
    markers = raw.get("context_markers", {})
    reporting = {k: re.compile(v, re.IGNORECASE) for k, v in markers.get("reporting", {}).items()}
    distancing = {k: re.compile(v, re.IGNORECASE) for k, v in markers.get("distancing", {}).items()}
    labels = sorted({w for words in markers.get("satire_labels", {}).values() for w in words}, key=len, reverse=True)
    satire_start = satire_tag = None
    if labels:
        alt = "|".join(re.escape(w) for w in labels)
        satire_start = re.compile(
            rf"^\W{{0,3}}[\[(\u3010\u300c]?\s*(?:{alt})\s*(?:[\])\u3011\u300d:\uff1a|\-\u2013\u2014])",
            re.IGNORECASE,
        )
        satire_tag = re.compile(rf"#(?:{alt})(?!\w)", re.IGNORECASE)
    return _Lexicon(
        version=raw.get("version", ""),
        languages=tuple(raw.get("languages", [])),
        cues=cues,
        reporting=reporting,
        distancing=distancing,
        satire_start=satire_start,
        satire_tag=satire_tag,
    )


def _resolve_language(language: Any, lex: _Lexicon) -> tuple[str, str | None]:
    if isinstance(language, str) and language.strip():
        code = language.strip().lower().replace("_", "-")
        if code.startswith("zh"):
            return "zh", None
        base = code.split("-")[0]
        if base in lex.cues and base != "_any":
            return base, None
        shown = language.strip()[:20]
    else:
        shown = "unspecified"
    note = (
        f"input language '{shown}' has no lexicon; English and language-independent cues "
        "were applied, so recall for this text is expected to be very low"
    )
    return "en", note


def _is_satire_labelled(text: str, lex: _Lexicon) -> bool:
    head = text.lstrip()[:80]
    if lex.satire_start is not None and lex.satire_start.search(head):
        return True
    return bool(lex.satire_tag is not None and lex.satire_tag.search(text))


# --------------------------------------------------------------------------- sentences


def _is_period_boundary(text: str, i: int) -> bool:
    n = len(text)
    nxt = text[i + 1] if i + 1 < n else ""
    prev = text[i - 1] if i > 0 else ""
    if prev.isdigit() and nxt.isdigit():
        return False  # decimal number
    if nxt and not (nxt.isspace() or nxt in _TRAILING_CLOSERS or nxt in _TRAILING_TERMINATORS):
        return False  # e.g. example.com, U.S.-led
    j = i
    while j > 0 and not text[j - 1].isspace():
        j -= 1
    token = text[j:i].lstrip("\"'(\u201c\u00ab[").lower()
    if token in _ABBREVIATIONS:
        return False
    if len(token) == 1 and token.isalpha():
        return False  # initials such as "J. Smith"
    return True


def _emit(spans: list[tuple[int, int]], text: str, start: int, end: int) -> None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if start >= end:
        return
    while end - start > _MAX_SENTENCE_CHARS:
        limit = start + _MAX_SENTENCE_CHARS
        cut = text.rfind(" ", start + _MAX_SENTENCE_CHARS // 2, limit)
        if cut <= start:
            cut = limit
        _emit(spans, text, start, cut)
        start = cut
        while start < end and text[start].isspace():
            start += 1
    if start < end:
        spans.append((start, end))


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Split ``text`` into sentences; return ``(start, end)`` offsets into ``text``.

    Terminators: . ! ? 。 ！ ？ ؟ ۔ । … and newlines. Decimal points, common
    abbreviations and single-letter initials do not end a sentence. Trailing quotes and
    brackets are kept with their sentence. Sentences longer than 1000 characters are cut
    at whitespace so that excerpts stay readable.
    """
    if not isinstance(text, str) or not text:
        return []
    spans: list[tuple[int, int]] = []
    n = len(text)
    start = 0
    i = 0
    while i < n:
        ch = text[i]
        if ch in _SENT_TERMINATORS:
            if ch == "." and not _is_period_boundary(text, i):
                i += 1
                continue
            j = i + 1
            if ch not in "\n\r":
                while j < n and text[j] in _TRAILING_TERMINATORS:
                    j += 1
                while j < n and text[j] in _TRAILING_CLOSERS:
                    j += 1
            _emit(spans, text, start, j)
            start = i = j
            continue
        i += 1
    _emit(spans, text, start, n)
    return spans


def _quoted_spans(sentence: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    open_pos: int | None = None
    expected = ""
    for k, ch in enumerate(sentence):
        if open_pos is None:
            if ch == '"':
                open_pos, expected = k, '"'
            elif ch in _OPEN_QUOTES:
                open_pos, expected = k, _OPEN_QUOTES[ch]
            elif ch in _CLOSE_ONLY_QUOTES:
                spans.append((0, k))  # quotation opened in an earlier sentence
        elif ch in expected:
            spans.append((open_pos, k))
            open_pos = None
    if open_pos is not None:
        spans.append((open_pos, len(sentence)))  # quotation continues in a later sentence
    return spans


# --------------------------------------------------------------------------- detection


def _confidence(weights: list[int], capped: bool) -> str:
    if capped:
        return "low"
    if len(weights) >= 2 and max(weights) >= 2:
        return "moderate"
    return "low"


def detect_frames(text: str, language: str) -> list[FrameCandidate]:
    """Return technique candidates for ``text`` in ``language`` (ISO code such as "en",
    "fr", "zh-Hans"). Malformed or empty input returns ``[]``.

    Confidence is "moderate" only when at least two distinct cues for the same category
    fire in the same sentence and at least one of them has weight 2; otherwise "low".
    It is capped at "low" when the cue sits inside quotation marks in a sentence with a
    reporting verb, or when the sentence contains a debunking/negating marker. Texts
    explicitly labelled as satire/parody (leading label or hashtag) return ``[]``.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    lex = _load_lexicon()
    categories = _sentence_categories()
    lang, lang_note = _resolve_language(language, lex)
    if _is_satire_labelled(text, lex):
        return []
    spans = split_sentences(text)
    if not spans:
        return []
    starts = [s for s, _ in spans]
    hits: dict[tuple[int, str], list[tuple[int, int, _Cue, str]]] = {}
    for cue in lex.cues.get(lang, ()) + lex.cues.get("_any", ()):
        for m in cue.regex.finditer(text):
            ms, me = m.span()
            if me <= ms:
                continue
            idx = bisect.bisect_right(starts, ms) - 1
            if idx < 0 or me > spans[idx][1]:
                continue
            hits.setdefault((idx, cue.category), []).append((ms, me, cue, m.group(0)))

    reporting = lex.reporting.get(lang)
    distancing = lex.distancing.get(lang)
    order = {cid: k for k, cid in enumerate(categories)}
    out: list[FrameCandidate] = []
    quoted_cache: dict[int, list[tuple[int, int]]] = {}
    for (idx, cat), matches in hits.items():
        s, e = spans[idx]
        sentence = text[s:e]
        matches = [mm for mm in matches if mm[2].unless is None or not mm[2].unless.search(sentence)]
        # Overlapping matches (e.g. "puppet government" and "puppet") count once.
        matches.sort(key=lambda mm: (-(mm[1] - mm[0]), -mm[2].weight, mm[0], mm[2].pattern))
        kept: list[tuple[int, int, _Cue, str]] = []
        for mm in matches:
            if not any(mm[0] < k[1] and k[0] < mm[1] for k in kept):
                kept.append(mm)
        distinct: dict[tuple[str, str], tuple[int, int, _Cue, str]] = {}
        for mm in sorted(kept, key=lambda mm: (mm[0], mm[1])):
            distinct.setdefault((mm[2].language, mm[2].pattern), mm)
        if not distinct:
            continue
        chosen = list(distinct.values())

        if idx not in quoted_cache:
            quoted_cache[idx] = _quoted_spans(sentence)
        qspans = quoted_cache[idx]
        any_quoted = any(
            qs <= mm[0] - s and mm[1] - s <= qe + 1 for mm in chosen for qs, qe in qspans
        )
        quoted_reported = bool(any_quoted and reporting is not None and reporting.search(sentence))
        distanced = bool(distancing is not None and distancing.search(sentence))

        weights = [mm[2].weight for mm in chosen]
        conf = _confidence(weights, quoted_reported or distanced)
        meta = categories[cat]
        label = meta.get("label", cat)
        parts = []
        for mm in chosen:
            kind = "Phrase" if mm[2].type == "phrase" else "Pattern"
            parts.append(f"{kind} '{mm[3]}' {mm[2].note}")
        reason = "; ".join(parts) + f" ({label.lower()} indicator)."
        reason += (
            f" Confidence {conf}: {len(chosen)} distinct cue(s), max weight {max(weights)};"
            " a lexical match alone cannot establish use of the technique."
        )
        notes = []
        if quoted_reported:
            notes.append(QUOTED_NOTE)
        if distanced:
            notes.append(DISTANCING_NOTE)
        if meta.get("requires_context"):
            notes.append("assessment requires context outside this sentence")
        if lang_note:
            notes.append(lang_note)
        if notes:
            reason += " Note: " + "; ".join(notes) + "."
        out.append(
            FrameCandidate(
                category=cat,
                label=label,
                start=s,
                end=e,
                excerpt=sentence,
                cues=[mm[3] for mm in chosen],
                reason=reason,
                method=METHOD,
                method_version=METHOD_VERSION,
                confidence=conf,
                alternative_interpretations=list(meta.get("alternative_interpretations", [])),
                requires_context=bool(meta.get("requires_context")),
                language=lang,
            )
        )
    out.sort(key=lambda c: (c.start, order.get(c.category, 999)))
    return out


# --------------------------------------------------------------------------- repetition

REPETITION_ALTERNATIVES = [
    "Wire-service syndication: the same agency copy republished by several outlets",
    "Several sources quoting the same public statement, speech or official communique",
    "Republication of the same press release",
    "Standard boilerplate or templated phrasing (disclaimers, weather or market reports)",
    "Translation or re-posting of one original source",
    "Organic copying or sharing of a widely circulated post",
    "Data-collection artefact: the same document ingested under different source IDs",
]

_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_REP_TOKEN = re.compile(rf"[{_CJK}]|[^\W_]+", re.UNICODE)
_NEAR_DUP_JACCARD = 0.8
_MAX_BLOCK = 300


def _rep_normalize(sentence: str) -> str:
    s = unicodedata.normalize("NFKC", sentence).casefold()
    return " ".join(_REP_TOKEN.findall(s))


def detect_repetition(
    texts: list[tuple[str, str]], min_sources: int = 3, min_len: int = 30
) -> list[dict]:
    """Find identical or near-identical sentences repeated across >= ``min_sources``
    DISTINCT sources.

    ``texts`` is a list of ``(source_id, text)``. Sentences are normalised (Unicode NFKC,
    case-folded, punctuation removed); those shorter than ``min_len`` normalised
    characters are ignored. Near-identical sentences (token-set Jaccard >= 0.8, compared
    only within blocks sharing their first or last four tokens) are grouped. Repeats
    within the same source count once.

    The output reports "repetition across sources" only. Repetition is usually benign
    (syndication, quoting, press releases); it is never evidence of coordination on its
    own, and every result lists those alternative explanations.
    """
    if not isinstance(texts, (list, tuple)):
        return []
    try:
        min_sources = max(2, int(min_sources))
        min_len = max(1, int(min_len))
    except (TypeError, ValueError):
        return []

    groups: dict[str, dict[str, Any]] = {}
    for item in texts:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        sid, txt = item
        if sid is None or not isinstance(txt, str) or not txt.strip():
            continue
        sid = str(sid)
        for s, e in split_sentences(txt):
            original = txt[s:e]
            key = _rep_normalize(original)
            if len(key) < min_len:
                continue
            g = groups.setdefault(key, {"sources": set(), "variants": {}, "occurrences": 0})
            g["sources"].add(sid)
            g["variants"][original] = g["variants"].get(original, 0) + 1
            g["occurrences"] += 1
    if not groups:
        return []

    keys = sorted(groups)
    parent = {k: k for k in keys}

    def find(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    tokens = {k: k.split(" ") for k in keys}
    blocks: dict[str, list[str]] = {}
    for k in keys:
        t = tokens[k]
        blocks.setdefault("p:" + " ".join(t[:4]), []).append(k)
        blocks.setdefault("s:" + " ".join(t[-4:]), []).append(k)
    token_sets = {k: set(tokens[k]) for k in keys}
    for members in blocks.values():
        if len(members) < 2:
            continue
        members = members[:_MAX_BLOCK]
        for a_i in range(len(members)):
            a = members[a_i]
            for b in members[a_i + 1:]:
                if find(a) == find(b):
                    continue
                sa, sb = token_sets[a], token_sets[b]
                union = len(sa | sb)
                if union and len(sa & sb) / union >= _NEAR_DUP_JACCARD:
                    ra, rb = find(a), find(b)
                    if ra < rb:
                        parent[rb] = ra
                    else:
                        parent[ra] = rb

    clusters: dict[str, list[str]] = {}
    for k in keys:
        clusters.setdefault(find(k), []).append(k)

    results: list[dict] = []
    for members in clusters.values():
        sources: set[str] = set()
        variants: dict[str, int] = {}
        occurrences = 0
        for k in members:
            g = groups[k]
            sources |= g["sources"]
            occurrences += g["occurrences"]
            for v, c in g["variants"].items():
                variants[v] = variants.get(v, 0) + c
        if len(sources) < min_sources:
            continue
        ranked = sorted(variants.items(), key=lambda kv: (-kv[1], kv[0]))
        results.append(
            {
                "sentence": ranked[0][0],
                "normalized": min(members),
                "sources": sorted(sources),
                "count": len(sources),
                "occurrences": occurrences,
                "variants": [v for v, _ in ranked[:5]],
                "match_type": "identical" if len(members) == 1 else "near_identical",
                "label": "repetition across sources",
                "alternative_explanations": list(REPETITION_ALTERNATIVES),
                "note": (
                    "Repetition across sources is an observation, not a finding of coordination, "
                    "inauthenticity or common authorship; check publication order, attribution "
                    "and syndication agreements before drawing conclusions."
                ),
                "method": REPETITION_METHOD,
                "method_version": METHOD_VERSION,
            }
        )
    results.sort(key=lambda r: (-r["count"], r["normalized"]))
    return results


__all__ = [
    "METHOD_VERSION",
    "FrameCandidate",
    "load_taxonomy",
    "taxonomy_categories",
    "detect_frames",
    "detect_repetition",
    "split_sentences",
]
