"""
Coordination-Indicator Engine.
Identifies observable patterns of synchronized behavior, identical copy-paste text,
shared infrastructure, and temporal bursts without simplistic 'bot' labeling.
All assessments require human analyst review.
"""

import unicodedata
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Any, Optional, Tuple, Set
from collections import defaultdict
import numpy as np
import pandas as pd

from app.integrity.language import identify
from app.integrity.normalize import normalize_for_matching
from app.normalization.entity_normalizer import normalize_account_handle
from app.normalization.text_cleaner import clean_text, extract_hashtags, extract_urls
from app.core.logging import get_logger

logger = get_logger("network.coordination")

# Safety budget for the pairwise sliding-window scan (replaces the former silent 1,500-record / 49-neighbour
# caps). Reaching it is DISCLOSED in the result (``scan_truncated``); it is never applied silently.
MAX_PAIR_COMPARISONS = 1_000_000

# Identical-text clusters count as an indicator only when at least two distinct accounts posted the text within
# this window (single-linkage over time-sorted members). PROPOSED default from docs/COORDINATION_DETECTOR_DESIGN.md
# section 4.1 (owner question Q2): a starting hypothesis, not a validated value.
EXACT_WINDOW_SECONDS = 3600

# A record is treated as ordinary news / wire publication ONLY if it explicitly says so via ``source_type``.
# Records without a source_type keep the previous behaviour (owner question Q4). "public_web" is deliberately
# NOT listed: it is a generic bucket that also holds social and institutional pages.
NEWS_SOURCE_TYPES = frozenset({"news", "wire_report", "news_wire", "wire", "newspaper", "press"})

# "Trivial message" floor, by the dominant script of the matching key (multilingual fix 2026-10-12, see
# docs/COORDINATION_DETECTOR_DESIGN.md "Multilingual tokenization"). Han/Kana text carries far more content per
# character than alphabetic text, so a single character floor treated a full Chinese sentence as a greeting.
# Both values are design choices, not tuned.
MIN_SUBSTANTIVE_CHARS = 20          # Latin, Cyrillic, Arabic script, Devanagari, Thai, everything else
MIN_SUBSTANTIVE_CHARS_HAN_KANA = 8  # letters/digits only (punctuation and spaces not counted)

# Additive output: near-identical pairs are listed with record ids up to this many; reaching it is disclosed.
MAX_REPORTED_NEAR_PAIRS = 1_000

# normalize_for_matching folds Arabic-script letters TOWARDS the detected language (ar: ی->ي, fa/ur: ي->ی, ...).
# The variant letter is itself evidence the language identifier uses, so the same post written with ي or ی can be
# identified as ar in one copy and fa in the other, and would then be folded in opposite directions. This
# second, language-independent fold makes the matching key identical whatever ar/fa/ur decision was made.
_ARABIC_SCRIPT_CANON = str.maketrans({
    "\u06cc": "\u064a", "\u0649": "\u064a", "\u06d2": "\u064a", "\u06d3": "\u064a",  # ye forms -> ي
    "\u06a9": "\u0643",                                                              # ک -> ك
    "\u0629": "\u0647", "\u06c1": "\u0647", "\u06c2": "\u0647", "\u06c3": "\u0647",  # heh forms -> ه
    "\u06be": "\u0647", "\u06c0": "\u0647",
})


def _is_bigram_char(ch: str) -> bool:
    """Han, Kana or Thai letter/digit: scripts written without spaces between words."""
    o = ord(ch)
    in_block = (
        0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x2FFFF  # Han
        or 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF  # Kana
        or 0x0E00 <= o <= 0x0E7F  # Thai
    )
    return in_block and unicodedata.category(ch)[0] in "LMN"


def _is_han_kana(ch: str) -> bool:
    return _is_bigram_char(ch) and not (0x0E00 <= ord(ch) <= 0x0E7F)


def _match_key(text: Any, language: Optional[str] = None) -> str:
    """Matching key: clean_text, then normalize_for_matching, then the language-independent Arabic-script fold.

    Used ONLY for comparison; the detector reports original texts. ``language`` is detected with
    ``app.integrity.language.identify`` when not given. Note: with the current normalize_for_matching the language
    only selects the Arabic-script fold target, which _ARABIC_SCRIPT_CANON then neutralises, so the detected
    language does not change the key today; it is passed so language-specific folds added later apply.
    """
    cleaned = clean_text(_coerce_text(text))
    if not cleaned:
        return ""
    if not language:
        try:
            language = identify(cleaned).primary_language
        except Exception:  # language ID must never abort coordination analysis
            logger.debug("language identification failed; normalising as 'und'")
            language = "und"
    return normalize_for_matching(cleaned, language).translate(_ARABIC_SCRIPT_CANON)


def _key_tokens(key: str) -> Set[str]:
    """Token set of a matching key.

    * No Han/Kana/Thai character: whitespace tokens of the key (the legacy tokenisation, applied to the folded key).
    * Otherwise: character bigrams of each Han/Kana/Thai run (a 1-character run is kept as a unigram), with
      punctuation and whitespace skipped (they neither form tokens nor break a run); other letter/digit sequences
      in the same text become word tokens with punctuation stripped.
    """
    if not any(_is_bigram_char(ch) for ch in key):
        return set(key.split())
    tokens: Set[str] = set()
    run: List[str] = []
    word: List[str] = []

    def flush_run() -> None:
        if len(run) == 1:
            tokens.add(run[0])
        else:
            tokens.update(run[i] + run[i + 1] for i in range(len(run) - 1))
        run.clear()

    def flush_word() -> None:
        if word:
            tokens.add("".join(word))
            word.clear()

    for ch in key:
        if _is_bigram_char(ch):
            flush_word()
            run.append(ch)
        elif ch.isspace() or unicodedata.category(ch)[0] in "PSZC":
            flush_word()
        else:
            flush_run()
            word.append(ch)
    flush_run()
    flush_word()
    return tokens


def _tokens(text: str, language: Optional[str] = None) -> Set[str]:
    """Script-aware token set used for near-identical matching (see _match_key and _key_tokens)."""
    return _key_tokens(_match_key(text, language))


def _is_substantive(key: str) -> bool:
    """Script-aware 'trivial message' floor applied to a matching key.

    Han/Kana-dominant keys need >= MIN_SUBSTANTIVE_CHARS_HAN_KANA letters/digits; all others need
    >= MIN_SUBSTANTIVE_CHARS characters of the key (spaces and punctuation included, as before).
    """
    if not key:
        return False
    han_kana = other = 0
    for ch in key:
        if _is_han_kana(ch):
            han_kana += 1
        elif unicodedata.category(ch)[0] in "LN":
            other += 1
    if han_kana and han_kana >= other:
        content = sum(1 for ch in key if unicodedata.category(ch)[0] in "LMN")
        return content >= MIN_SUBSTANTIVE_CHARS_HAN_KANA
    return len(key) >= MIN_SUBSTANTIVE_CHARS


def _coerce_text(value: Any) -> str:
    """Robustly coerce a record's text field (None/NaN/non-string) to a string."""
    if value is None:
        return ""
    if isinstance(value, float) and np.isnan(value):
        return ""
    return value if isinstance(value, str) else str(value)


def calculate_jaccard_similarity(
    text1: str, text2: str, language1: Optional[str] = None, language2: Optional[str] = None
) -> float:
    """Compute token-level Jaccard similarity between two texts (script-aware tokens, see _tokens)."""
    words1 = _tokens(text1, language1)
    words2 = _tokens(text2, language2)
    if not words1 or not words2:
        return 0.0
    intersection = words1.intersection(words2)
    union = words1.union(words2)
    return len(intersection) / float(len(union))


def detect_coordination_patterns(
    documents: List[Dict[str, Any]],
    time_window_seconds: int = 300,  # 5 minutes
    similarity_threshold: float = 0.80,
) -> Dict[str, Any]:
    """
    Detect multi-factor coordination indicators across accounts.
    Returns:
        detailed breakdown of observable indicators, transparent rating,
        cluster of participating accounts, and human review requirement.
    """
    if len(documents) < 2:
        return {
            "overall_status": "Insufficient data to evaluate coordination",
            "confidence": "Low",
            "indicators": {},
            "participating_accounts": [],
            "suspicious_clusters": [],
            "human_review_required": True,
        }

    # Tombstones left by personal-data erasure carry no content and no author: never evidence of anything.
    from app.core.erasure import is_erased_text

    documents = [d for d in documents if not (isinstance(d, dict) and is_erased_text(d.get("text") if isinstance(d.get("text"), str) else None))]
    if len(documents) < 2:
        return {
            "overall_status": "Insufficient data to evaluate coordination",
            "confidence": "Low",
            "indicators": {},
            "participating_accounts": [],
            "suspicious_clusters": [],
            "human_review_required": True,
        }

    df = pd.DataFrame(documents)
    df["_pos"] = range(len(df))  # position in ``documents``: ids are reported from the ORIGINAL input records

    def _record_id(r: Any) -> Any:
        pos: Any = r["_pos"]
        d = documents[int(pos)]
        return d.get("id") if isinstance(d, dict) else None
    # Malformed records must not abort the whole analysis: missing/non-string authors and texts
    # are coerced, and unparseable timestamps become NaT (excluded from temporal-window checks).
    if "author" not in df.columns:
        df["author"] = "unknown"
    if "text" not in df.columns:
        df["text"] = ""
    if "published_at" not in df.columns:
        df["published_at"] = pd.NaT
    df["text"] = df["text"].apply(_coerce_text)
    # Matching key (normalised; comparison only). A record's own non-empty ``language`` is used when present.
    if "language" in df.columns:
        df["_match_key"] = [
            _match_key(t, lang if isinstance(lang, str) and lang.strip() else None)
            for t, lang in zip(df["text"], df["language"])
        ]
    else:
        df["_match_key"] = df["text"].apply(_match_key)
    df["author"] = df["author"].apply(lambda a: normalize_account_handle(a) if isinstance(a, str) else "unknown")
    df["published_at"] = pd.to_datetime(df["published_at"], utc=True, errors="coerce")
    invalid_timestamp_count = int(df["published_at"].isna().sum())
    df = df.sort_values("published_at")  # NaT rows sort last

    # 1. Identical-text clusters: same cleaned text, >1 distinct account, within EXACT_WINDOW_SECONDS.
    #    * Windowing is single-linkage over time-sorted members (each consecutive gap <= window).
    #    * Records without a valid timestamp cannot be placed in a window. A group with NO timed member is NOT counted
    #      as an indicator; it is reported under ``time_unknown_groups`` for analyst review (owner question Q3,
    #      recommendation applied 2026-10-11).
    #    * A cluster whose distinct accounts ALL declare a news/wire ``source_type`` is reported under
    #      ``syndication_groups`` and does not count as an indicator (owner question Q1/Q4).
    def _is_news(row) -> bool:
        return str(row.get("source_type") or "").strip().lower() in NEWS_SOURCE_TYPES

    # BEGIN identical-text block (audited by scripts/evaluate_scenarios.py::coordination_code_audit)
    # Grouped by the normalised matching key (diacritics, Arabic letter variants, mapped Traditional/Simplified
    # characters fold together); clusters keep the original rows, so reported texts/ids are the originals.
    exact_text_groups = defaultdict(list)
    for idx, row in df.iterrows():
        key = str(row["_match_key"])
        if _is_substantive(key):  # Ignore trivial greetings (script-aware floor)
            exact_text_groups[key].append(row)

    identical_clusters: List[List[Any]] = []
    syndication_groups: List[Dict[str, Any]] = []
    exact_outside_window = 0
    exact_time_unknown = 0
    time_unknown_groups: List[Dict[str, Any]] = []
    for group in exact_text_groups.values():
        authors = {r["author"] for r in group}
        if len(authors) < 2:
            continue
        timed = [r for r in group if not pd.isna(r["published_at"])]
        if not timed:
            exact_time_unknown += 1
            time_unknown_groups.append({
                "accounts": sorted(authors),
                "records": len(group),
                "reason": "identical text from several accounts but no usable timestamp: timing cannot be assessed, "
                          "so this is listed for review and is not counted as an indicator",
            })
            continue
        else:
            clusters, current = [], [timed[0]]
            for r in timed[1:]:
                if (r["published_at"] - current[-1]["published_at"]).total_seconds() <= EXACT_WINDOW_SECONDS:
                    current.append(r)
                else:
                    clusters.append(current)
                    current = [r]
            clusters.append(current)
        qualifying = 0
        for cl in clusters:
            cl_authors = {r["author"] for r in cl}
            if len(cl_authors) < 2:
                continue
            qualifying += 1
            if all(_is_news(r) for r in cl):
                syndication_groups.append({
                    "kind": "exact_text",
                    "accounts": sorted(cl_authors),
                    "records": len(cl),
                    "reason": "identical text published by accounts that declare a news/wire source type; "
                              "treated as syndication, not as an indicator",
                })
            else:
                identical_clusters.append(cl)
        if not qualifying and timed:
            exact_outside_window += 1
    # END identical-text block

    # Near-identical text pairs within sliding time windows
    near_identical_count = 0
    sample_events: List[Dict[str, Any]] = []
    flagged_by_events: Set[str] = set()
    sync_pair_count = 0
    shared_urls_map = defaultdict(set)
    shared_hashtags_map = defaultdict(set)

    records = df.to_dict("records")
    n_records = len(records)

    # Shared URLs / hashtags: one pass over EVERY record (cheap; independent of the pairwise scan budget).
    for r in records:
        for u in set(extract_urls(r.get("text", ""))):
            shared_urls_map[u].add(r["author"])
        for t in set(extract_hashtags(r.get("text", ""))):
            shared_hashtags_map[t].add(r["author"])

    # Token sets are computed once per record (same tokenisation as calculate_jaccard_similarity).
    token_sets = [_key_tokens(r["_match_key"]) for r in records]
    has_time = [not pd.isna(r["published_at"]) for r in records]
    # Same script-aware "trivial message" floor as the exact-text path above (module intent: "Ignore trivial
    # greetings"): texts below the floor are not compared for near-identity.
    substantive = [_is_substantive(r["_match_key"]) for r in records]
    near_pairs: List[Dict[str, Any]] = []
    is_news = [_is_news(r) for r in records]
    syndicated_near_pairs = 0

    # Sliding-window scan. Records are time-sorted (NaT last), so each record is compared with EVERY later
    # record inside the window: no record-count cap and no neighbour cap. The only bound is a disclosed
    # safety budget on pair comparisons; reaching it sets ``scan_truncated`` instead of silently dropping pairs.
    comparisons = 0
    scan_truncated = False
    records_scanned = 0
    for i in range(n_records):
        if not has_time[i]:
            records_scanned = n_records if not scan_truncated else records_scanned
            break  # remaining rows have no valid timestamp (NaT sorts last): cannot assess synchronization
        r1 = records[i]
        t1 = r1["published_at"]
        a1 = r1["author"]
        tokens1 = token_sets[i]
        stop = False
        for j in range(i + 1, n_records):
            if not has_time[j]:
                break
            r2 = records[j]
            time_delta = (r2["published_at"] - t1).total_seconds()
            if time_delta > time_window_seconds:
                break
            comparisons += 1
            if comparisons > MAX_PAIR_COMPARISONS:
                scan_truncated = True
                stop = True
                break
            if a1 != r2["author"] and substantive[i] and substantive[j]:
                tokens2 = token_sets[j]
                if tokens1 and tokens2:
                    inter = len(tokens1 & tokens2)
                    sim = inter / float(len(tokens1) + len(tokens2) - inter)
                else:
                    sim = 0.0
                if sim >= similarity_threshold and is_news[i] and is_news[j]:
                    syndicated_near_pairs += 1  # near-identical wire/news copy: syndication, not an indicator
                elif sim >= similarity_threshold:
                    near_identical_count += 1
                    sync_pair_count += 1
                    flagged_by_events.add(a1)
                    flagged_by_events.add(r2["author"])
                    if len(near_pairs) < MAX_REPORTED_NEAR_PAIRS:
                        near_pairs.append({
                            "id_a": _record_id(r1),
                            "id_b": _record_id(r2),
                            "author_a": a1,
                            "author_b": r2["author"],
                            "similarity": round(sim, 3),
                        })
                    if len(sample_events) < 5:
                        sample_events.append({
                            "author_a": a1,
                            "author_b": r2["author"],
                            "time_delta_sec": round(time_delta, 1),
                            "similarity": round(sim, 2),
                            "text_sample": r1["text"][:100],
                        })
        records_scanned = i + 1
        if stop:
            break
    else:
        records_scanned = n_records

    # Aggregate metric scores
    identical_count = len(identical_clusters)
    identical_cluster_records = [
        [{"id": _record_id(r), "author": r["author"], "text_sample": r["text"][:200]} for r in cl]
        for cl in identical_clusters
    ]

    multi_author_urls = {u: auths for u, auths in shared_urls_map.items() if len(auths) >= 3}
    multi_author_tags = {t: auths for t, auths in shared_hashtags_map.items() if len(auths) >= 4}

    # Assign transparent factor ratings (HIGH / MEDIUM / LOW)
    text_rating = "HIGH" if (identical_count > 0 or near_identical_count >= 3) else ("MEDIUM" if near_identical_count > 0 else "LOW")
    sync_rating = "HIGH" if sync_pair_count >= 3 else ("MEDIUM" if sync_pair_count >= 1 else "LOW")
    url_rating = "HIGH" if len(multi_author_urls) >= 3 else ("MEDIUM" if len(multi_author_urls) >= 1 else "LOW")
    hashtag_rating = "HIGH" if len(multi_author_tags) >= 3 else ("MEDIUM" if len(multi_author_tags) >= 1 else "LOW")

    # Overall coordination indicators assessment
    high_factors = sum(1 for r in [text_rating, sync_rating, url_rating, hashtag_rating] if r == "HIGH")
    medium_factors = sum(1 for r in [text_rating, sync_rating, url_rating, hashtag_rating] if r == "MEDIUM")

    if high_factors >= 2:
        overall_status = "Coordination indicators detected"
        confidence = "High" if high_factors >= 3 else "Moderate"
    elif high_factors == 1 or medium_factors >= 2:
        overall_status = "Potential coordination pattern"
        confidence = "Moderate"
    elif medium_factors == 1:
        overall_status = "Weak coordination indicators"
        confidence = "Low"
    else:
        overall_status = "Evidence is insufficient to determine coordinated behavior"
        confidence = "Low"

    # Identify participating accounts exhibiting indicators
    flagged_accounts = set(flagged_by_events)
    for cluster in identical_clusters:
        for r in cluster:
            flagged_accounts.add(r["author"])

    return {
        "overall_status": overall_status,
        "confidence": confidence,
        "human_review_required": True,
        "indicator_ratings": {
            "text_similarity": text_rating,
            "temporal_synchronization": sync_rating,
            "shared_urls": url_rating,
            "common_hashtags": hashtag_rating,
        },
        "raw_counts": {
            "identical_text_clusters": identical_count,
            "near_identical_events": near_identical_count,
            "synchronized_pairs": sync_pair_count,
            "shared_target_urls": len(multi_author_urls),
            "shared_hashtags": len(multi_author_tags),
        },
        "participating_accounts": list(flagged_accounts),
        "sample_coordination_events": sample_events,
        # Additive (2026-10-12): record-level evidence. Ids and text samples are the ORIGINAL input values.
        "identical_text_cluster_records": identical_cluster_records,
        "near_identical_pairs": near_pairs,
        "near_identical_pairs_truncated": near_identical_count > len(near_pairs),
        "records_without_valid_timestamp": invalid_timestamp_count,
        "scan": {
            "records_total": n_records,
            "records_scanned": records_scanned,
            "pair_comparisons": min(comparisons, MAX_PAIR_COMPARISONS),
            "pair_comparison_budget": MAX_PAIR_COMPARISONS,
            "truncated": scan_truncated,
        },
        "scan_truncated": scan_truncated,
        "syndication_groups": syndication_groups,
        "time_unknown_groups": time_unknown_groups,
        "exclusions": {
            "syndication_exact_text_groups": len(syndication_groups),
            "syndication_near_identical_pairs": syndicated_near_pairs,
            "identical_text_outside_window": exact_outside_window,
            "identical_text_time_unknown": exact_time_unknown,
        },
        "parameters_used": {
            "time_window_seconds": time_window_seconds,
            "similarity_threshold": similarity_threshold,
            "exact_window_seconds": EXACT_WINDOW_SECONDS,
            "news_source_types": sorted(NEWS_SOURCE_TYPES),
            "min_substantive_chars": MIN_SUBSTANTIVE_CHARS,
            "min_substantive_chars_han_kana": MIN_SUBSTANTIVE_CHARS_HAN_KANA,
            "tokenization": "normalize_for_matching key; word tokens, or character bigrams for Han/Kana/Thai",
        },
        "limitations": "Indicators denote behavioral co-occurrence; does not prove technical control by a single entity.",
    }
