"""Evaluate app.integrity.frames on the developer-authored framing eval set.

Usage:
    .venv/bin/python scripts/eval_integrity_frames.py [--output PATH] [--quiet]

Reports, separately for the "test" and "dev" splits:
  * per-category and per-language precision / recall / F1 (item-level, multi-label),
  * false-positive rate on negative controls (overall, per control_type, per language),
  * Wilson 95% intervals for every rate and the sample size behind it.

All numbers are computed from the eval file at run time; nothing is hard-coded. The
eval set is synthetic, developer-authored and not independent (see "limitations").
Output is deterministic (no timestamps).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.integrity import frames

EVAL_PATH = ROOT / "app" / "integrity" / "data" / "eval" / "framing_eval.json"
DEFAULT_OUTPUT = ROOT / "docs" / "integrity_eval" / "framing_eval_results.json"

LIMITATIONS = [
    "Eval items are synthetic and were written by the same developer who wrote the lexicons, after the lexicons; they are not independent and not sampled from real media.",
    "Many positive items reuse lexicon-like wording, so recall here overstates real-world recall; paraphrased positives are the main source of misses.",
    "Single annotator, no inter-annotator agreement; category boundaries (e.g. blame vs. scapegoating) are contestable.",
    "Sample sizes are small (about 1-3 positives per category per language in each split); per-cell numbers and Wilson intervals are very wide.",
    "Negative controls are short, clean sentences; real documents are longer, noisier and contain more incidental cue words, so the real false-positive rate is likely higher.",
    "Only en, fr, es, ru, ar, fa and zh-Hans have positives; pt, de, tr, uk, ur, hi lexicons are untested here apart from a few negative controls.",
    "Item-level evaluation: a category counts as predicted if any sentence yields a candidate; offsets and excerpts are checked by unit tests, not here.",
    "Lexical matching cannot judge truth, intent, coordination or attribution; a correct detection only means the wording pattern was present.",
]


def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    if n <= 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def _ratio(k: int, n: int) -> float | None:
    return round(k / n, 4) if n else None


def _prf(tp: int, fp: int, fn: int) -> dict:
    p = _ratio(tp, tp + fp)
    r = _ratio(tp, tp + fn)
    f1 = round(2 * p * r / (p + r), 4) if p is not None and r is not None and (p + r) > 0 else (0.0 if (tp + fp) and (tp + fn) else None)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "support": tp + fn,
        "predicted": tp + fp,
        "precision": p,
        "precision_ci95": wilson(tp, tp + fp),
        "recall": r,
        "recall_ci95": wilson(tp, tp + fn),
        "f1": f1,
    }


def _lang_key(code: str) -> str:
    return code


def load_items(path: Path = EVAL_PATH) -> tuple[dict, list[dict]]:
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    return data, data["items"]


def predict(items: list[dict]) -> dict[str, list[str]]:
    out = {}
    for it in items:
        cands = frames.detect_frames(it["text"], it["language"])
        out[it["id"]] = sorted({c.category for c in cands})
    return out


def evaluate_split(items: list[dict], preds: dict[str, list[str]], categories: list[str]) -> dict:
    per_cat = {c: [0, 0, 0] for c in categories}
    per_lang: dict[str, list[int]] = {}
    per_lang_cat: dict[str, dict[str, list[int]]] = {}
    errors = []
    for it in items:
        lang = _lang_key(it["language"])
        exp = set(it["expected"])
        got = set(preds[it["id"]])
        per_lang.setdefault(lang, [0, 0, 0])
        plc = per_lang_cat.setdefault(lang, {})
        for c in categories:
            tp = int(c in exp and c in got)
            fp = int(c not in exp and c in got)
            fn = int(c in exp and c not in got)
            if not (tp or fp or fn):
                continue
            for bucket in (per_cat[c], per_lang[lang], plc.setdefault(c, [0, 0, 0])):
                bucket[0] += tp
                bucket[1] += fp
                bucket[2] += fn
        if exp != got:
            errors.append({"id": it["id"], "expected": sorted(exp), "predicted": sorted(got)})
    cat_results = {c: _prf(*v) for c, v in per_cat.items()}
    tp = sum(v[0] for v in per_cat.values())
    fp = sum(v[1] for v in per_cat.values())
    fn = sum(v[2] for v in per_cat.values())
    f1s = [r["f1"] for r in cat_results.values() if r["f1"] is not None and r["support"] > 0]
    return {
        "n_items": len(items),
        "n_positive_items": sum(1 for it in items if it["expected"]),
        "micro": _prf(tp, fp, fn),
        "macro_f1_over_categories_with_support": round(sum(f1s) / len(f1s), 4) if f1s else None,
        "per_category": cat_results,
        "per_language": {k: _prf(*v) for k, v in sorted(per_lang.items())},
        "per_language_category": {
            lang: {c: _prf(*v) for c, v in sorted(cats.items())} for lang, cats in sorted(per_lang_cat.items())
        },
        "mismatches": errors,
    }


def negative_controls(items: list[dict], preds: dict[str, list[str]]) -> dict:
    negs = [it for it in items if it.get("control_type")]

    def rate(group: list[dict]) -> dict:
        k = sum(1 for it in group if preds[it["id"]])
        return {"n": len(group), "with_any_candidate": k, "fpr": _ratio(k, len(group)), "fpr_ci95": wilson(k, len(group))}

    by_type: dict[str, list[dict]] = {}
    by_lang: dict[str, list[dict]] = {}
    for it in negs:
        by_type.setdefault(it["control_type"], []).append(it)
        by_lang.setdefault(_lang_key(it["language"]), []).append(it)
    return {
        "overall": rate(negs),
        "per_control_type": {k: rate(v) for k, v in sorted(by_type.items())},
        "per_language": {k: rate(v) for k, v in sorted(by_lang.items())},
        "false_positives": [
            {"id": it["id"], "control_type": it["control_type"], "language": it["language"], "predicted": preds[it["id"]]}
            for it in negs
            if preds[it["id"]]
        ],
    }


def run(eval_path: Path = EVAL_PATH) -> dict:
    data, items = load_items(eval_path)
    categories = [c["id"] for c in frames.taxonomy_categories(supported_only=True) if c.get("scope") == "sentence"]
    preds = predict(items)
    results = {
        "method_version": frames.METHOD_VERSION,
        "taxonomy_version": frames.load_taxonomy().get("version"),
        "lexicon_version": frames._load_lexicon().version,
        "eval_version": data.get("version"),
        "eval_provenance": data.get("provenance"),
        "evaluated_categories": categories,
        "splits": {},
        "negative_controls": {},
        "limitations": LIMITATIONS,
    }
    for split in ("test", "dev"):
        subset = [it for it in items if it.get("split") == split]
        results["splits"][split] = evaluate_split(subset, preds, categories)
        results["negative_controls"][split] = negative_controls(subset, preds)
    results["negative_controls"]["all"] = negative_controls(items, preds)
    results["per_language"] = results["splits"]["test"]["per_language"]
    return results


def _fmt(x: float | None) -> str:
    return "  n/a" if x is None else f"{x:5.2f}"


def _fmt_ci(ci: list[float] | None) -> str:
    return "[  n/a      ]" if ci is None else f"[{ci[0]:.2f}, {ci[1]:.2f}]"


def print_report(results: dict) -> None:
    for split in ("test", "dev"):
        s = results["splits"][split]
        print(f"\n== {split.upper()} split: per-category (items={s['n_items']}, positives={s['n_positive_items']}) ==")
        print(f"{'category':32} {'supp':>4} {'pred':>4} {'P':>5} {'R':>5} {'F1':>5}  recall CI95")
        for c, r in s["per_category"].items():
            print(f"{c:32} {r['support']:4d} {r['predicted']:4d} {_fmt(r['precision'])} {_fmt(r['recall'])} {_fmt(r['f1'])}  {_fmt_ci(r['recall_ci95'])}")
        m = s["micro"]
        print(f"{'MICRO':32} {m['support']:4d} {m['predicted']:4d} {_fmt(m['precision'])} {_fmt(m['recall'])} {_fmt(m['f1'])}  macro-F1={s['macro_f1_over_categories_with_support']}")
        print(f"-- {split} per-language --")
        print(f"{'lang':8} {'supp':>4} {'pred':>4} {'P':>5} {'R':>5} {'F1':>5}")
        for lang, r in s["per_language"].items():
            print(f"{lang:8} {r['support']:4d} {r['predicted']:4d} {_fmt(r['precision'])} {_fmt(r['recall'])} {_fmt(r['f1'])}")
    for split in ("test", "dev", "all"):
        nc = results["negative_controls"][split]
        o = nc["overall"]
        print(f"\n== Negative controls ({split}): FPR = {o['with_any_candidate']}/{o['n']} = {_fmt(o['fpr'])} {_fmt_ci(o['fpr_ci95'])} ==")
        for k, r in nc["per_control_type"].items():
            print(f"  type {k:32} {r['with_any_candidate']:2d}/{r['n']:<3d} {_fmt(r['fpr'])} {_fmt_ci(r['fpr_ci95'])}")
        for k, r in nc["per_language"].items():
            print(f"  lang {k:32} {r['with_any_candidate']:2d}/{r['n']:<3d} {_fmt(r['fpr'])} {_fmt_ci(r['fpr_ci95'])}")
        for fp in nc["false_positives"]:
            print(f"  FP: {fp['id']} -> {fp['predicted']}")


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description="Evaluate the framing-technique candidate detector.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--eval", type=Path, default=EVAL_PATH)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    results = run(args.eval)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2, sort_keys=False)
        fh.write("\n")
    if not args.quiet:
        print_report(results)
        print(f"\nWrote {args.output}")
    return results


if __name__ == "__main__":
    main()
