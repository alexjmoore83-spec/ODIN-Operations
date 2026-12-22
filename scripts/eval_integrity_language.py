#!/usr/bin/env python3
"""
Evaluate the integrity-layer language identification and statement typing on the developer-authored
evaluation sets in ``app/integrity/data/eval``. Offline, deterministic, standard library only.

    .venv/bin/python scripts/eval_integrity_language.py                     # print + write default JSON
    .venv/bin/python scripts/eval_integrity_language.py --output /tmp/x.json
    .venv/bin/python scripts/eval_integrity_language.py --show-errors dev   # list dev-split mistakes only

Held-out 'test' split metrics are reported first. The evaluation data is synthetic and written by the
same developer who wrote the rules, so these numbers check mechanics, not real-world accuracy.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.integrity.language import METHOD_VERSION as LANG_VERSION  # noqa: E402
from app.integrity.language import identify  # noqa: E402
from app.integrity.normalize import METHOD_VERSION as NORM_VERSION  # noqa: E402
from app.integrity.statements import METHOD_VERSION as STMT_VERSION  # noqa: E402
from app.integrity.statements import classify_statement  # noqa: E402

EVAL_DIR = ROOT / "app" / "integrity" / "data" / "eval"
DEFAULT_OUTPUT = ROOT / "docs" / "integrity_eval" / "language_eval_results.json"
SPLITS = ("test", "dev", "all")

LIMITATIONS = [
    "Evaluation data is developer-authored and synthetic, written by the same person who wrote the rules; it is "
    "not independent and not real-world. Metrics validate mechanics only.",
    "Rules were tuned (if at all) only on the 'dev' split; 'test' is held out but still shares author, style and "
    "topics with 'dev'. Many language-ID sentences are parallel translations, which inflates consistency.",
    "Sample sizes are small (about 6 test items per language for language ID, 2-4 per type per language for "
    "statement typing); Wilson 95% intervals are wide and per-class F1 is unstable.",
    "Statement typing is evaluated with the gold language code, independently of language-ID errors.",
    "Short-text items include greetings/thanks words that also appear in the cue lists, so short-text accuracy "
    "is optimistic.",
    "Gold statement types are a single annotator's judgement; borderline items (reported predictions, causal "
    "claims with anchors) have defensible alternative labels.",
    "No language in the registry is validated on independent data (LanguageInfo.validated is False everywhere).",
]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3))


def prf(pairs: list[tuple[str, str]], labels: list[str]) -> dict:
    """Per-label precision/recall/F1 plus macro averages over labels with gold support."""
    per: dict[str, dict] = {}
    for lab in labels:
        tp = sum(1 for g, p in pairs if g == lab and p == lab)
        fp = sum(1 for g, p in pairs if g != lab and p == lab)
        fn = sum(1 for g, p in pairs if g == lab and p != lab)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per[lab] = {"support": tp + fn, "predicted": tp + fp, "tp": tp, "precision": round(prec, 3),
                    "recall": round(rec, 3), "f1": round(f1, 3)}
    supported = [v for v in per.values() if v["support"]]
    macro = {
        "precision": round(sum(v["precision"] for v in supported) / len(supported), 3) if supported else 0.0,
        "recall": round(sum(v["recall"] for v in supported) / len(supported), 3) if supported else 0.0,
        "f1": round(sum(v["f1"] for v in supported) / len(supported), 3) if supported else 0.0,
    }
    return {"per_class": per, "macro": macro}


def _accuracy(pairs: list[tuple[str, str]]) -> dict:
    n = len(pairs)
    k = sum(1 for g, p in pairs if g == p)
    return {"n": n, "correct": k, "accuracy": round(k / n, 3) if n else 0.0, "wilson95": list(wilson(k, n))}


def _select(items: list[dict], split: str) -> list[dict]:
    return items if split == "all" else [i for i in items if i.get("split") == split]


# ---------------------------------------------------------------------------
# Language identification
# ---------------------------------------------------------------------------


def evaluate_language_id(items: list[dict], split: str) -> dict:
    rows = []
    for it in _select(items, split):
        prof = identify(it["text"])
        rows.append((it, prof))
    pairs = [(it["language"], prof.primary_language) for it, prof in rows]
    labels = sorted({g for g, _ in pairs} | {p for _, p in pairs})
    result = {"split": split, "overall": _accuracy(pairs), **prf(pairs, labels)}

    confusion = Counter(f"{g} -> {p}" for g, p in pairs if g != p)
    result["confusion_pairs"] = dict(sorted(confusion.items(), key=lambda kv: (-kv[1], kv[0])))

    subsets: dict[str, dict] = {}
    for tag in ("short", "arabizi", "dialect", "traditional", "simplified", "hashtag", "emoji", "transliterated",
                "mixed_script", "code_switch"):
        sub = [(it, prof) for it, prof in rows if tag in it.get("tags", [])]
        if not sub:
            continue
        entry = _accuracy([(it["language"], prof.primary_language) for it, prof in sub])
        if tag == "short":
            entry["und_rate"] = round(sum(1 for _, p in sub if p.primary_language == "und") / len(sub), 3)
            entry["mean_confidence"] = round(sum(p.confidence for _, p in sub) / len(sub), 3)
        if tag == "dialect":
            ok = sum(1 for it, p in sub if any(n.startswith("dialect markers: " + it["dialect"]) for n in p.notes))
            entry["dialect_note_first_match"] = {"correct": ok, "n": len(sub), "wilson95": list(wilson(ok, len(sub)))}
        if tag == "code_switch":
            flag = sum(1 for _, p in sub if p.is_multilingual)
            exact = sum(1 for it, p in sub if set(p.language_shares) == set(it["languages"]))
            expected = sum(len(it["languages"]) for it, _ in sub)
            found = sum(len(set(it["languages"]) & set(p.language_shares)) for it, p in sub)
            entry.update({
                "is_multilingual_rate": round(flag / len(sub), 3),
                "language_set_exact_match": round(exact / len(sub), 3),
                "expected_language_recall": round(found / expected, 3) if expected else 0.0,
            })
        subsets[tag] = entry
    result["subsets"] = subsets
    result["errors"] = [
        {"id": it["id"], "gold": it["language"], "pred": prof.primary_language, "confidence": prof.confidence,
         "notes": prof.notes[:3]}
        for it, prof in rows if it["language"] != prof.primary_language
    ]
    return result


# ---------------------------------------------------------------------------
# Statement typing
# ---------------------------------------------------------------------------


def evaluate_statements(items: list[dict], split: str) -> dict:
    rows = [(it, classify_statement(it["text"], it["language"])) for it in _select(items, split)]
    pairs = [(it["statement_type"], a.statement_type) for it, a in rows]
    labels = sorted({g for g, _ in pairs} | {p for _, p in pairs})
    result = {"split": split, "overall": _accuracy(pairs), **prf(pairs, labels)}
    per_lang: dict[str, dict] = {}
    by_lang: dict[str, list] = defaultdict(list)
    for it, a in rows:
        by_lang[it["language"]].append((it["statement_type"], a.statement_type))
    for lang in sorted(by_lang):
        lp = by_lang[lang]
        lab = sorted({g for g, _ in lp} | {p for _, p in lp})
        per_lang[lang] = {"overall": _accuracy(lp), **prf(lp, lab)}
    result["per_language"] = per_lang
    confusion = Counter(f"{g} -> {p}" for g, p in pairs if g != p)
    result["confusion_pairs"] = dict(sorted(confusion.items(), key=lambda kv: (-kv[1], kv[0])))
    result["satire_false_positives"] = sum(1 for g, p in pairs if p == "satire_marker" and g != "satire_marker")
    result["errors"] = [
        {"id": it["id"], "gold": it["statement_type"], "pred": a.statement_type, "cues": a.cues[:6]}
        for it, a in rows if it["statement_type"] != a.statement_type
    ]
    return result


# ---------------------------------------------------------------------------
# Printing
# ---------------------------------------------------------------------------


def _fmt_ci(ci: list) -> str:
    return f"[{ci[0]:.2f},{ci[1]:.2f}]"


def print_language_table(res: dict, gold_labels: list[str]) -> None:
    o = res["overall"]
    print(f"Language ID [{res['split']}]  n={o['n']}  accuracy={o['accuracy']:.3f}  95% CI {_fmt_ci(o['wilson95'])}  "
          f"macro-F1={res['macro']['f1']:.3f}")
    print(f"  {'lang':<8}{'n':>4}{'acc':>7}{'95% CI':>15}{'P':>7}{'R':>7}{'F1':>7}")
    for lab in gold_labels:
        pc = res["per_class"].get(lab)
        if not pc or not pc["support"]:
            continue
        ci = wilson(pc["tp"], pc["support"])
        print(f"  {lab:<8}{pc['support']:>4}{pc['recall']:>7.2f}{_fmt_ci(list(ci)):>15}{pc['precision']:>7.2f}"
              f"{pc['recall']:>7.2f}{pc['f1']:>7.2f}")
    for tag, sub in res["subsets"].items():
        extra = ""
        if tag == "short":
            extra = f"  und_rate={sub['und_rate']:.2f} mean_conf={sub['mean_confidence']:.2f}"
        if tag == "dialect":
            d = sub["dialect_note_first_match"]
            extra = f"  dialect_note={d['correct']}/{d['n']}"
        if tag == "code_switch":
            extra = (f"  multilingual_flag={sub['is_multilingual_rate']:.2f} set_exact={sub['language_set_exact_match']:.2f}"
                     f" lang_recall={sub['expected_language_recall']:.2f}")
        print(f"  subset {tag:<14} n={sub['n']:<3} acc={sub['accuracy']:.2f} {_fmt_ci(sub['wilson95'])}{extra}")
    if res["confusion_pairs"]:
        print("  confusions: " + ", ".join(f"{k} x{v}" for k, v in res["confusion_pairs"].items()))


def print_statement_table(res: dict) -> None:
    o = res["overall"]
    print(f"Statement typing [{res['split']}]  n={o['n']}  accuracy={o['accuracy']:.3f}  95% CI {_fmt_ci(o['wilson95'])}  "
          f"macro-F1={res['macro']['f1']:.3f}  satire_false_positives={res['satire_false_positives']}")
    print(f"  {'type':<20}{'n':>4}{'P':>7}{'R':>7}{'F1':>7}")
    for lab, pc in res["per_class"].items():
        if pc["support"] or pc["predicted"]:
            print(f"  {lab:<20}{pc['support']:>4}{pc['precision']:>7.2f}{pc['recall']:>7.2f}{pc['f1']:>7.2f}")
    print(f"  {'language':<10}{'n':>4}{'acc':>7}{'95% CI':>15}{'macroF1':>9}")
    for lang, lr in res["per_language"].items():
        lo = lr["overall"]
        print(f"  {lang:<10}{lo['n']:>4}{lo['accuracy']:>7.2f}{_fmt_ci(lo['wilson95']):>15}{lr['macro']['f1']:>9.2f}")
    if res["confusion_pairs"]:
        print("  confusions: " + ", ".join(f"{k} x{v}" for k, v in res["confusion_pairs"].items()))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _load(name: str) -> dict:
    with open(EVAL_DIR / name, encoding="utf-8") as fh:
        return json.load(fh)


def run(output_path: Path | str | None = None, show_errors: str = "none", quiet: bool = False) -> dict:
    lid_data = _load("language_id_eval.json")
    stmt_data = _load("statement_type_eval.json")
    lid_items, stmt_items = lid_data["items"], stmt_data["items"]
    gold_langs = sorted({i["language"] for i in lid_items})

    results = {
        "method_versions": {"language": LANG_VERSION, "normalize": NORM_VERSION, "statements": STMT_VERSION},
        "data": {
            "language_id": {"provenance": lid_data["provenance"], "license": lid_data["license"],
                            "sizes": {s: len(_select(lid_items, s)) for s in SPLITS}},
            "statement_type": {"provenance": stmt_data["provenance"], "license": stmt_data["license"],
                               "sizes": {s: len(_select(stmt_items, s)) for s in SPLITS}},
        },
        "headline_split": "test",
        "language_id": {s: evaluate_language_id(lid_items, s) for s in SPLITS},
        "statement_typing": {s: evaluate_statements(stmt_items, s) for s in SPLITS},
        "limitations": LIMITATIONS,
    }

    if not quiet:
        print("=" * 78)
        print("HELD-OUT TEST SPLIT (developer-authored synthetic data; not independent)")
        print("=" * 78)
        print_language_table(results["language_id"]["test"], gold_langs)
        print()
        print_statement_table(results["statement_typing"]["test"])
        print()
        print("-" * 78)
        print("DEV SPLIT (rules may have been tuned on these items)")
        print("-" * 78)
        print_language_table(results["language_id"]["dev"], gold_langs)
        print()
        print_statement_table(results["statement_typing"]["dev"])
        if show_errors in ("dev", "test", "all"):
            print()
            print(f"Errors [{show_errors}]")
            for e in results["language_id"][show_errors]["errors"]:
                print("  LID ", json.dumps(e, ensure_ascii=False))
            for e in results["statement_typing"][show_errors]["errors"]:
                print("  STMT", json.dumps(e, ensure_ascii=False))

    out = Path(output_path) if output_path else DEFAULT_OUTPUT
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    if not quiet:
        print()
        print(f"Wrote {out}")
    return results


def main(argv: list[str] | None = None, output_path: Path | str | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", default=None, help=f"JSON output path (default: {DEFAULT_OUTPUT})")
    parser.add_argument("--show-errors", choices=("none", "dev", "test", "all"), default="none")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args([] if argv is None else argv)
    run(output_path or args.output, show_errors=args.show_errors, quiet=args.quiet)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
