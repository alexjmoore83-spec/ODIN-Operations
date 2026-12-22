"""Evaluate app.integrity.crosslingual on the developer-authored cross-lingual pair set.

Usage:
    .venv/bin/python scripts/eval_integrity_crosslingual.py [--output PATH] [--eval PATH] [--quiet]

Reports, separately for the "test" and "dev" splits (and "all"):
  * binary same-claim detection (label same_claim vs. verdict likely_same_claim): P / R / F1 with
    Wilson 95% intervals,
  * the 4-way confusion matrix (label x verdict) and 4-way accuracy,
  * per language pair: n, same-claim TP/FP/FN, false merges, 4-way accuracy,
  * false-merge rate: pairs labelled related_topic or unrelated that were called likely_same_claim
    (overall, and for the subset tagged hard_negative), plus contradictions collapsed into
    likely_same_claim, each with Wilson 95% intervals and sample sizes,
  * translation-assisted subset (pairs with b_translation), run with and without the translation.

All numbers are computed from the eval file at run time; nothing is hard-coded. Output is
deterministic (no timestamps).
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

from app.integrity import crosslingual

EVAL_PATH = ROOT / "app" / "integrity" / "data" / "eval" / "crosslingual_eval.json"
DEFAULT_OUTPUT = ROOT / "docs" / "integrity_eval" / "crosslingual_eval_results.json"

LABELS = ["same_claim", "contradiction", "related_topic", "unrelated"]
VERDICT_TO_LABEL = {
    "likely_same_claim": "same_claim",
    "possible_contradiction": "contradiction",
    "related_topic": "related_topic",
    "unrelated": "unrelated",
}

LIMITATIONS = [
    "Pairs are synthetic and were written by the same developer who wrote the algorithm and the concept lexicon (after the algorithm); they are not independent and not sampled from real media.",
    "Translations in the pairs and in the lexicon were written by the developer and are not verified by native speakers.",
    "Single annotator, no inter-annotator agreement; the boundary between same_claim, contradiction and related_topic is contestable (e.g. updated death tolls).",
    "Sample sizes are small (about 3-4 pairs per language pair per split); per-language-pair numbers are anecdotal and Wilson intervals are wide.",
    "Passages are short single sentences; real documents are longer and contain several claims, which will raise both concept overlap and the chance of false merges.",
    "No neural multilingual embedding model was used; recall depends on lexicon coverage, so paraphrases outside the ~120-concept lexicon are missed.",
    "Chinese names are not transliterated, so en-zh pairs can only be anchored by numbers.",
    "Several same_claim pairs are near-literal translations, which overstates recall compared with independently written reports of the same claim.",
    "The dev split was inspected while fixing lexicon gaps; only the test split should be quoted, and even it is not independent.",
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
        "tp": tp, "fp": fp, "fn": fn, "support": tp + fn, "predicted": tp + fp,
        "precision": p, "precision_ci95": wilson(tp, tp + fp),
        "recall": r, "recall_ci95": wilson(tp, tp + fn),
        "f1": f1,
    }


def _rate(k: int, n: int) -> dict:
    return {"k": k, "n": n, "rate": _ratio(k, n), "ci95": wilson(k, n)}


def load_pairs(path: Path = EVAL_PATH) -> tuple[dict, list[dict]]:
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    return data, data["pairs"]


def predict(pairs: list[dict], use_translation: bool = True) -> dict[str, dict]:
    out = {}
    for p in pairs:
        fa = crosslingual.extract_features(p["a"]["text"], p["a"]["language"], p.get("a_translation") if use_translation else None)
        fb = crosslingual.extract_features(p["b"]["text"], p["b"]["language"], p.get("b_translation") if use_translation else None)
        r = crosslingual.match(fa, fb)
        out[p["id"]] = {"verdict": r.verdict, "score": r.score, "translation_similarity": r.translation_similarity,
                        "signals": r.signals}
    return out


def evaluate(pairs: list[dict], preds: dict[str, dict]) -> dict:
    tp = fp = fn = 0
    confusion = {lab: {VERDICT_TO_LABEL[v]: 0 for v in crosslingual.VERDICTS} for lab in LABELS}
    per_pair: dict[str, dict] = {}
    errors = []
    correct4 = 0
    neg = [p for p in pairs if p["label"] in ("related_topic", "unrelated")]
    hard = [p for p in neg if "hard_negative" in p.get("tags", [])]
    contra = [p for p in pairs if p["label"] == "contradiction"]
    for p in pairs:
        v = preds[p["id"]]["verdict"]
        pred_label = VERDICT_TO_LABEL[v]
        gold = p["label"]
        confusion[gold][pred_label] += 1
        is_pos, pred_pos = gold == "same_claim", v == "likely_same_claim"
        tp += is_pos and pred_pos
        fp += (not is_pos) and pred_pos
        fn += is_pos and not pred_pos
        correct4 += pred_label == gold
        lp = per_pair.setdefault(p["language_pair"], {"n": 0, "tp": 0, "fp": 0, "fn": 0, "false_merges": 0, "negatives": 0, "correct_4way": 0})
        lp["n"] += 1
        lp["tp"] += is_pos and pred_pos
        lp["fp"] += (not is_pos) and pred_pos
        lp["fn"] += is_pos and not pred_pos
        lp["correct_4way"] += pred_label == gold
        if gold in ("related_topic", "unrelated"):
            lp["negatives"] += 1
            lp["false_merges"] += pred_pos
        if pred_label != gold:
            errors.append({"id": p["id"], "language_pair": p["language_pair"], "label": gold, "verdict": v,
                           "score": preds[p["id"]]["score"], "tags": p.get("tags", [])})
    fm = sum(1 for p in neg if preds[p["id"]]["verdict"] == "likely_same_claim")
    fmh = sum(1 for p in hard if preds[p["id"]]["verdict"] == "likely_same_claim")
    cm = sum(1 for p in contra if preds[p["id"]]["verdict"] == "likely_same_claim")
    return {
        "n_pairs": len(pairs),
        "label_counts": {lab: sum(1 for p in pairs if p["label"] == lab) for lab in LABELS},
        "same_claim_binary": _prf(tp, fp, fn),
        "accuracy_4way": _rate(correct4, len(pairs)),
        "confusion_4way": {"rows=label, cols=verdict(mapped)": True, **confusion},
        "false_merge_rate_related_or_unrelated": _rate(fm, len(neg)),
        "false_merge_rate_hard_negatives": _rate(fmh, len(hard)),
        "contradictions_called_same_claim": _rate(cm, len(contra)),
        "per_language_pair": {k: {**v, "same_claim": _prf(v["tp"], v["fp"], v["fn"])} for k, v in sorted(per_pair.items())},
        "mismatches": errors,
    }


def translation_subset(pairs: list[dict], with_t: dict, without_t: dict) -> dict:
    sub = [p for p in pairs if p.get("b_translation") or p.get("a_translation")]
    rows = []
    for p in sub:
        rows.append({"id": p["id"], "split": p["split"], "label": p["label"],
                     "verdict_without_translation": without_t[p["id"]]["verdict"],
                     "verdict_with_translation": with_t[p["id"]]["verdict"],
                     "score_without": without_t[p["id"]]["score"], "score_with": with_t[p["id"]]["score"],
                     "translation_similarity": with_t[p["id"]]["translation_similarity"]})
    return {"n": len(sub), "pairs": rows,
            "correct_without": sum(1 for r in rows if VERDICT_TO_LABEL[r["verdict_without_translation"]] == r["label"]),
            "correct_with": sum(1 for r in rows if VERDICT_TO_LABEL[r["verdict_with_translation"]] == r["label"])}


def run(eval_path: Path = EVAL_PATH) -> dict:
    data, pairs = load_pairs(eval_path)
    preds = predict(pairs, use_translation=True)
    preds_nt = predict(pairs, use_translation=False)
    provider = crosslingual.get_embedding_provider()
    results = {
        "method_version": crosslingual.METHOD_VERSION,
        "concept_lexicon_version": crosslingual.load_concepts().get("version"),
        "eval_version": data.get("version"),
        "eval_provenance": data.get("provenance"),
        "embedding_provider": None if provider is None else provider.name,
        "splits": {},
        "translation_assisted_subset": translation_subset(pairs, preds, preds_nt),
        "limitations": LIMITATIONS,
    }
    for split in ("test", "dev"):
        results["splits"][split] = evaluate([p for p in pairs if p.get("split") == split], preds)
    results["splits"]["all"] = evaluate(pairs, preds)
    return results


def _f(x: float | None) -> str:
    return "  n/a" if x is None else f"{x:5.2f}"


def _ci(ci: list[float] | None) -> str:
    return "[ n/a ]" if ci is None else f"[{ci[0]:.2f}, {ci[1]:.2f}]"


def print_report(results: dict) -> None:
    for split in ("test", "dev", "all"):
        s = results["splits"][split]
        b = s["same_claim_binary"]
        print(f"\n== {split.upper()} split: {s['n_pairs']} pairs {s['label_counts']} ==")
        print(f"same-claim (binary): P={_f(b['precision'])} {_ci(b['precision_ci95'])}  R={_f(b['recall'])} {_ci(b['recall_ci95'])}  "
              f"F1={_f(b['f1'])}  (tp={b['tp']} fp={b['fp']} fn={b['fn']})")
        a = s["accuracy_4way"]
        print(f"4-way accuracy: {a['k']}/{a['n']} = {_f(a['rate'])} {_ci(a['ci95'])}")
        for key, label in (("false_merge_rate_related_or_unrelated", "false merges (related/unrelated -> likely_same)"),
                           ("false_merge_rate_hard_negatives", "false merges on hard negatives"),
                           ("contradictions_called_same_claim", "contradictions -> likely_same")):
            r = s[key]
            print(f"{label}: {r['k']}/{r['n']} = {_f(r['rate'])} {_ci(r['ci95'])}")
        print("confusion (rows=label, cols=verdict):")
        print(f"  {'':15}" + "".join(f"{c[:13]:>14}" for c in LABELS))
        for lab in LABELS:
            print(f"  {lab:15}" + "".join(f"{s['confusion_4way'][lab][c]:14d}" for c in LABELS))
        print(f"per language pair ({split}):")
        print(f"  {'pair':18} {'n':>3} {'tp':>3} {'fp':>3} {'fn':>3} {'P':>5} {'R':>5} {'merge':>7} {'4way':>6}")
        for lp, r in s["per_language_pair"].items():
            sc = r["same_claim"]
            print(f"  {lp:18} {r['n']:3d} {r['tp']:3d} {r['fp']:3d} {r['fn']:3d} {_f(sc['precision'])} {_f(sc['recall'])} "
                  f"{r['false_merges']:>3d}/{r['negatives']:<3d} {r['correct_4way']:>2d}/{r['n']:<3d}")
        if split != "all":
            for e in s["mismatches"]:
                print(f"  MISS {e['id']} {e['language_pair']}: label={e['label']} verdict={e['verdict']} score={e['score']}")
    t = results["translation_assisted_subset"]
    print(f"\n== translation-assisted subset: n={t['n']}, 4-way correct without translation={t['correct_without']}, with={t['correct_with']} ==")
    for r in t["pairs"]:
        print(f"  {r['id']} ({r['split']}) label={r['label']}: {r['verdict_without_translation']} -> {r['verdict_with_translation']} "
              f"(tsim={r['translation_similarity']})")


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description="Evaluate cross-lingual claim matching candidates.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--eval", type=Path, default=EVAL_PATH)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    results = run(args.eval)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    if not args.quiet:
        print_report(results)
        print(f"\nWrote {args.output}")
    return results


if __name__ == "__main__":
    main()
