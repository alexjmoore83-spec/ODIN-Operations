"""
Per-language pairwise evaluation of the coordination detector, BEFORE vs AFTER the multilingual tokenization fix.

Data: app/integrity/data/eval/coordination_multilingual_eval.json (developer-authored SYNTHETIC worlds; see its
"provenance" field). Output: docs/integrity_eval/coordination_multilingual_results.json (unless --no-write) and a
printed table.

Unit = unordered pair of posts in the same world. Positive = both posts are ``coordinated_copy``. A pair is
PREDICTED positive when the detector links the two posts directly: both are members of one reported identical-text
cluster, or the pair is a reported near-identical pair. (No transitive closure.)

BEFORE = ``_legacy_linked_pairs``: a private copy of the pre-fix pair-linking logic of
app/network/coordination.py (whitespace tokens of ``clean_text(text).lower()``, exact groups keyed by
``clean_text(text)``, floor ``len(clean_text(text)) > 20``). Everything else (windows, syndication exemption,
author normalisation) is copied unchanged. ``--verify-legacy PATH`` checks this copy against a saved copy of the
original module (participating accounts and raw counts must be identical on every world).
AFTER = the current ``detect_coordination_patterns`` with default parameters, reading its additive
``identical_text_cluster_records`` / ``near_identical_pairs`` outputs.

The detector is called WITHOUT the ``language`` field (callers do not pass one), so the AFTER path also exercises
automatic language identification. Nothing is tuned here: the detector has no parameter chosen with this data.

Usage:
    .venv/bin/python scripts/eval_coordination_multilingual.py [--no-write] [--verify-legacy /path/to/original.py]
"""

from __future__ import annotations

import argparse
import importlib.util
import itertools
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Set, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd  # noqa: E402

from app.network.coordination import (  # noqa: E402
    EXACT_WINDOW_SECONDS,
    NEWS_SOURCE_TYPES,
    detect_coordination_patterns,
)
from app.normalization.entity_normalizer import normalize_account_handle  # noqa: E402
from app.normalization.text_cleaner import clean_text  # noqa: E402

DATA = PROJECT_ROOT / "app" / "integrity" / "data" / "eval" / "coordination_multilingual_eval.json"
OUT = PROJECT_ROOT / "docs" / "integrity_eval" / "coordination_multilingual_results.json"
LANG_ORDER = ["en", "fr", "es", "tr", "ru", "uk", "ar", "fa", "ur", "hi", "zh-Hans", "zh-Hant"]
SAME_EVENT = {"coordinated_copy", "syndication", "independent_same_event"}

Pair = FrozenSet[Any]


# ---------------------------------------------------------------------------------------------------------------
# LEGACY (pre-fix) pair linking: private copy for comparison only. Do not use for analysis.
# ---------------------------------------------------------------------------------------------------------------

def _legacy_tokens(text: str) -> Set[str]:
    """Pre-fix tokenisation: whitespace split of clean_text(text).lower()."""
    return set(clean_text(text).lower().split())


def _legacy_linked_pairs(documents: List[Dict[str, Any]], time_window_seconds: int = 300,
                         similarity_threshold: float = 0.80) -> Dict[str, Any]:
    """Copy of the pre-fix detect_coordination_patterns text paths, returning linked id pairs."""
    df = pd.DataFrame(documents)
    df["text"] = df["text"].apply(lambda v: v if isinstance(v, str) else ("" if v is None else str(v)))
    df["author"] = df["author"].apply(lambda a: normalize_account_handle(a) if isinstance(a, str) else "unknown")
    df["published_at"] = pd.to_datetime(df["published_at"], utc=True, errors="coerce")
    df = df.sort_values("published_at")

    def _is_news(row) -> bool:
        return str(row.get("source_type") or "").strip().lower() in NEWS_SOURCE_TYPES

    linked: Set[Pair] = set()
    accounts: Set[str] = set()
    exact_text_groups = defaultdict(list)
    for _, row in df.iterrows():
        cleaned = clean_text(row["text"])
        if len(cleaned) > 20:
            exact_text_groups[cleaned].append(row)
    identical = 0
    for group in exact_text_groups.values():
        if len({r["author"] for r in group}) < 2:
            continue
        timed = [r for r in group if not pd.isna(r["published_at"])]
        if not timed:
            continue
        clusters, current = [], [timed[0]]
        for r in timed[1:]:
            if (r["published_at"] - current[-1]["published_at"]).total_seconds() <= EXACT_WINDOW_SECONDS:
                current.append(r)
            else:
                clusters.append(current)
                current = [r]
        clusters.append(current)
        for cl in clusters:
            if len({r["author"] for r in cl}) < 2 or all(_is_news(r) for r in cl):
                continue
            identical += 1
            accounts.update(r["author"] for r in cl)
            for a, b in itertools.combinations([r["id"] for r in cl], 2):
                linked.add(frozenset((a, b)))

    records = df.to_dict("records")
    tokens = [_legacy_tokens(r["text"]) for r in records]
    substantive = [len(clean_text(r["text"])) > 20 for r in records]
    near = 0
    for i, r1 in enumerate(records):
        if pd.isna(r1["published_at"]):
            break
        for j in range(i + 1, len(records)):
            r2 = records[j]
            if pd.isna(r2["published_at"]):
                break
            if (r2["published_at"] - r1["published_at"]).total_seconds() > time_window_seconds:
                break
            if r1["author"] != r2["author"] and substantive[i] and substantive[j]:
                t1, t2 = tokens[i], tokens[j]
                inter = len(t1 & t2)
                sim = inter / float(len(t1) + len(t2) - inter) if (t1 and t2) else 0.0
                if sim >= similarity_threshold and not (_is_news(r1) and _is_news(r2)):
                    near += 1
                    accounts.update((r1["author"], r2["author"]))
                    linked.add(frozenset((r1["id"], r2["id"])))
    return {"linked": linked, "accounts": accounts, "identical_text_clusters": identical, "near_identical_events": near}


# ---------------------------------------------------------------------------------------------------------------
# AFTER: current detector
# ---------------------------------------------------------------------------------------------------------------

def _current_linked_pairs(documents: List[Dict[str, Any]]) -> Dict[str, Any]:
    res = detect_coordination_patterns(documents)
    if res.get("near_identical_pairs_truncated") or res.get("scan_truncated"):
        raise RuntimeError("detector output truncated; pairwise evaluation would be incomplete")
    linked: Set[Pair] = set()
    for cl in res.get("identical_text_cluster_records", []):
        for a, b in itertools.combinations([m["id"] for m in cl], 2):
            linked.add(frozenset((a, b)))
    for p in res.get("near_identical_pairs", []):
        linked.add(frozenset((p["id_a"], p["id_b"])))
    return {"linked": linked, "result": res}


# ---------------------------------------------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------------------------------------------

def wilson(k: int, n: int, z: float = 1.959964) -> List[float] | None:
    if n == 0:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def rate(k: int, n: int) -> Dict[str, Any]:
    return {"k": k, "n": n, "value": round(k / n, 4) if n else None, "wilson95": wilson(k, n)}


def score(posts: List[Dict[str, Any]], linked: Set[Pair]) -> Dict[str, Any]:
    label = {p["id"]: p["label"] for p in posts}
    tp = fp = fn = 0
    synd = [0, 0]
    indep = [0, 0]
    neg = [0, 0]
    for a, b in itertools.combinations(sorted(label), 2):
        la, lb = label[a], label[b]
        pred = frozenset((a, b)) in linked
        if la == "coordinated_copy" and lb == "coordinated_copy":
            tp += pred
            fn += not pred
            continue
        fp += pred
        neg[0] += pred
        neg[1] += 1
        if la == "syndication" and lb == "syndication":
            synd[0] += pred
            synd[1] += 1
        if "independent_same_event" in (la, lb) and la in SAME_EVENT and lb in SAME_EVENT:
            indep[0] += pred
            indep[1] += 1
    precision = rate(tp, tp + fp)
    recall = rate(tp, tp + fn)
    p, r = precision["value"], recall["value"]
    f1 = round(2 * p * r / (p + r), 4) if (p is not None and r is not None and (p + r) > 0) else (0.0 if r is not None else None)
    return {
        "tp": tp, "fp": fp, "fn": fn,
        "precision": precision, "recall": recall, "f1": f1,
        "fpr_syndication_pairs": rate(*synd),
        "fpr_independent_same_event_pairs": rate(*indep),
        "fpr_all_negative_pairs": rate(*neg),
    }


def _sum_scores(parts: List[Dict[str, Any]]) -> Dict[str, Any]:
    tp = sum(p["tp"] for p in parts)
    fp = sum(p["fp"] for p in parts)
    fn = sum(p["fn"] for p in parts)
    out = {"tp": tp, "fp": fp, "fn": fn, "precision": rate(tp, tp + fp), "recall": rate(tp, tp + fn)}
    pv, rv = out["precision"]["value"], out["recall"]["value"]
    out["f1"] = round(2 * pv * rv / (pv + rv), 4) if (pv is not None and rv is not None and (pv + rv) > 0) else 0.0
    for key in ("fpr_syndication_pairs", "fpr_independent_same_event_pairs", "fpr_all_negative_pairs"):
        k = sum(p[key]["k"] for p in parts)
        n = sum(p[key]["n"] for p in parts)
        out[key] = rate(k, n)
    return out


def _detector_docs(posts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    # The declared ``language`` is NOT passed: real callers do not pass it, so language ID is exercised.
    return [{"id": p["id"], "author": p["author"], "text": p["text"], "published_at": p["published_at"],
             "source_type": p.get("source_type")} for p in posts]


def verify_legacy(original_path: Path, worlds: List[Dict[str, Any]]) -> Dict[str, Any]:
    spec = importlib.util.spec_from_file_location("_coordination_original", original_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    mismatches = []
    for w in worlds:
        docs = _detector_docs(w["posts"])
        orig = mod.detect_coordination_patterns(docs)
        leg = _legacy_linked_pairs(docs)
        same = (set(orig["participating_accounts"]) == leg["accounts"]
                and orig["raw_counts"]["identical_text_clusters"] == leg["identical_text_clusters"]
                and orig["raw_counts"]["near_identical_events"] == leg["near_identical_events"])
        if not same:
            mismatches.append(w["world_id"])
    return {"original_module": str(original_path), "worlds_checked": len(worlds), "mismatched_worlds": mismatches,
            "faithful": not mismatches}


def _fmt(m: Dict[str, Any]) -> str:
    if m["n"] == 0:
        return "n/a"
    lo, hi = m["wilson95"]
    return f"{m['value']:.2f} {m['k']}/{m['n']} [{lo:.2f},{hi:.2f}]"


def print_table(title: str, rows: List[Tuple[str, Dict[str, Any], Dict[str, Any]]]) -> None:
    print(title)
    hdr = f"{'lang':<8} {'':<6} {'precision':<22} {'recall':<22} {'F1':<5} {'FPR syndication':<22} {'FPR independent':<22}"
    print(hdr)
    print("-" * len(hdr))
    for lang, before, after in rows:
        for tag, s in (("before", before), ("after", after)):
            f1 = f"{s['f1']:.2f}" if s["f1"] is not None else "n/a"
            print(f"{lang if tag == 'before' else '':<8} {tag:<6} {_fmt(s['precision']):<22} {_fmt(s['recall']):<22} "
                  f"{f1:<5} {_fmt(s['fpr_syndication_pairs']):<22} {_fmt(s['fpr_independent_same_event_pairs']):<22}")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-write", action="store_true", help="do not write the results JSON")
    ap.add_argument("--verify-legacy", type=Path, default=None,
                    help="path to a saved copy of the ORIGINAL coordination.py to check the legacy copy against")
    args = ap.parse_args()

    data = json.loads(DATA.read_text(encoding="utf-8"))
    worlds = data["worlds"]

    per_world: Dict[str, Dict[str, Any]] = {}
    by_key: Dict[Tuple[str, str], Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: {"before": [], "after": []})
    for w in worlds:
        docs = _detector_docs(w["posts"])
        before = _legacy_linked_pairs(docs)
        after = _current_linked_pairs(docs)
        sb, sa = score(w["posts"], before["linked"]), score(w["posts"], after["linked"])
        per_world[w["world_id"]] = {
            "language": w["language"], "split": w["split"], "posts": len(w["posts"]),
            "before": sb, "after": sa,
            "missed_positive_pairs_after": sorted(
                sorted(p) for p in (
                    frozenset(x) for x in itertools.combinations(
                        [p["id"] for p in w["posts"] if p["label"] == "coordinated_copy"], 2))
                if p not in after["linked"]),
            "false_positive_pairs_after": sorted(
                sorted(p) for p in after["linked"]
                if not all(next(q for q in w["posts"] if q["id"] == i)["label"] == "coordinated_copy" for i in p)),
        }
        by_key[(w["language"], w["split"])]["before"].append(sb)
        by_key[(w["language"], w["split"])]["after"].append(sa)

    results: Dict[str, Any] = {"per_split": {}}
    for split in ("test", "dev"):
        rows = []
        split_tot = {"before": [], "after": []}
        langs = {}
        for lang in LANG_ORDER:
            parts = by_key.get((lang, split))
            if not parts:
                continue
            b, a = _sum_scores(parts["before"]), _sum_scores(parts["after"])
            langs[lang] = {"before": b, "after": a}
            rows.append((lang, b, a))
            split_tot["before"].extend(parts["before"])
            split_tot["after"].extend(parts["after"])
        tb, ta = _sum_scores(split_tot["before"]), _sum_scores(split_tot["after"])
        rows.append(("ALL", tb, ta))
        results["per_split"][split] = {"languages": langs, "all_languages": {"before": tb, "after": ta}}
        print_table(f"=== split: {split} (pairwise; value k/n [Wilson 95%]) ===", rows)

    verification = verify_legacy(args.verify_legacy, worlds) if args.verify_legacy else None
    if verification:
        print(f"legacy copy verified against {verification['original_module']}: "
              f"faithful={verification['faithful']} ({verification['worlds_checked']} worlds, "
              f"mismatches={verification['mismatched_worlds']})")

    limitations = [
        "Synthetic, developer-authored data (one author, the same agent that wrote the fix); not reviewed by native speakers. Says nothing about real-world accuracy; the detector remains UNVALIDATED on real data.",
        "Tiny samples: 10 positive pairs, 3 syndication pairs and 27 independent-same-event pairs per language per split. Wilson intervals are wide; per-language differences of a few pairs are not meaningful.",
        "Every world uses the same fixed schedule and the same variant design (identical / orthographic / light edit), so results mostly measure normalisation coverage of the variants the author chose, not campaign behaviour.",
        "The author chose the variants knowing what the fix does. Some variants that the normaliser does NOT fold were deliberately included (Ukrainian apostrophe U+2019, Persian joined 'میکند', Hindi गयीं/गईं, Chinese characters outside the ~184-character Traditional->Simplified table), but the selection is not a sample of real orthographic variation.",
        "All syndication posts declare source_type news/wire_report, so syndication FPR only shows the declared-source exemption works in each script; it says nothing about undeclared outlets (still flagged, see design doc).",
        "Pairs are 'predicted positive' only when directly linked (same identical-text cluster or a reported near-identical pair); no transitive closure. Light edits posted > 300 s from every other copy cannot be linked by design (near-identical window).",
        "Thresholds (Jaccard 0.80, 300 s, 1 h, floors 20 / 8) were not tuned on this data. Bigram Jaccard is length-sensitive: one changed Chinese character removes up to 2 of ~N-1 bigrams, so short Chinese light edits fall below 0.80.",
        "Negative controls are lexically easy (independent posts use different wording; syndication is declared). Zero false positives here is weak evidence: no hard negatives (e.g. many citizens quoting the same official sentence) were authored.",
        "Non-CJK word tokens keep attached punctuation (legacy behaviour kept so English results do not change), so punctuation-only variants in alphabetic scripts are still missed when they also differ from the exact-text key (visible in ru/tr/hi/uk test or dev worlds).",
        "Language identification is heuristic (app/integrity/language.py, itself only evaluated on developer-authored data); with the current normaliser the detected language has no effect on the matching key (see coordination._match_key).",
    ]
    out = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_file": str(DATA.relative_to(PROJECT_ROOT)),
        "data_provenance": data["provenance"],
        "split_policy": data["split_policy"],
        "unit": data["evaluation_unit"],
        "before": "scripts/eval_coordination_multilingual.py::_legacy_linked_pairs (pre-fix whitespace tokenisation, private copy)",
        "after": "app.network.coordination.detect_coordination_patterns (defaults)",
        "legacy_copy_verification": verification,
        "definitions": {
            "fpr_syndication_pairs": "pairs where both posts are declared news/wire syndication; share predicted positive",
            "fpr_independent_same_event_pairs": "pairs with at least one independent_same_event post whose partner is also about the same event (coordinated_copy, syndication or independent_same_event); share predicted positive",
            "fpr_all_negative_pairs": "all pairs that are not coordinated_copy x coordinated_copy",
            "ci": "Wilson score interval, 95%",
        },
        "results": results,
        "per_world": per_world,
        "limitations": limitations,
    }
    print("limitations:")
    for l in limitations:
        print(" -", l)
    if not args.no_write:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")
        print(f"wrote {OUT.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
