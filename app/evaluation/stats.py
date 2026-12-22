"""
Statistical helpers for Analytical Validation Beta v2.

- Wilson score intervals for binomial proportions (preferred over Wald for small n / p near 0, 1).
- Cluster (world-level) bootstrap for ratio metrics such as F1, where units inside one
  synthetic world are not independent.
- Confusion-matrix derived metrics with explicit numerators and denominators.
"""

from __future__ import annotations

import math
import random
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

Z_95 = 1.959963984540054


def wilson_interval(successes: int, n: int, z: float = Z_95) -> Optional[Tuple[float, float]]:
    """95% Wilson score interval for successes/n. Returns None when n == 0."""
    if n <= 0:
        return None
    p = successes / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = (z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / denom
    return (round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4))


def proportion(successes: int, n: int) -> Dict[str, Any]:
    """Proportion with explicit numerator/denominator and Wilson CI."""
    return {
        "value": round(successes / n, 4) if n > 0 else None,
        "numerator": int(successes),
        "denominator": int(n),
        "ci95": wilson_interval(successes, n),
        "ci_method": "wilson" if n > 0 else None,
    }


def confusion_metrics(tp: int, fp: int, tn: int, fn: int) -> Dict[str, Any]:
    """Precision/recall/F1/FPR/FNR with denominators and Wilson CIs for the proportions."""
    precision = proportion(tp, tp + fp)
    recall = proportion(tp, tp + fn)
    fpr = proportion(fp, fp + tn)
    fnr = proportion(fn, fn + tp)
    p, r = precision["value"], recall["value"]
    f1 = round(2 * p * r / (p + r), 4) if (p is not None and r is not None and (p + r) > 0) else (0.0 if (p is not None and r is not None) else None)
    return {
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": {"value": f1, "ci95": None, "ci_method": None},
        "fpr": fpr,
        "fnr": fnr,
    }


def f1_from_counts(tp: int, fp: int, fn: int) -> Optional[float]:
    if tp + fp == 0 or tp + fn == 0:
        return None
    p = tp / (tp + fp)
    r = tp / (tp + fn)
    return 0.0 if p + r == 0 else 2 * p * r / (p + r)


def cluster_bootstrap(
    units: Sequence[Any],
    statistic: Callable[[List[Any]], Optional[float]],
    n_boot: int = 1000,
    seed: int = 12345,
) -> Optional[Tuple[float, float]]:
    """
    Percentile bootstrap CI resampling whole clusters (e.g. synthetic worlds) with replacement.
    ``statistic`` receives the resampled list of units and returns a float (or None to skip).
    """
    if len(units) < 2:
        return None
    rng = random.Random(seed)
    vals: List[float] = []
    n = len(units)
    for _ in range(n_boot):
        sample = [units[rng.randrange(n)] for _ in range(n)]
        v = statistic(sample)
        if v is not None and not (isinstance(v, float) and math.isnan(v)):
            vals.append(float(v))
    if len(vals) < max(10, n_boot // 10):
        return None
    vals.sort()
    lo = vals[int(0.025 * (len(vals) - 1))]
    hi = vals[int(0.975 * (len(vals) - 1))]
    return (round(lo, 4), round(hi, 4))


def purity(true_labels: Sequence[Any], pred_labels: Sequence[Any]) -> float:
    """Cluster purity: sum over predicted clusters of the majority true-label count / N."""
    from collections import Counter, defaultdict

    groups: Dict[Any, Counter] = defaultdict(Counter)
    for t, p in zip(true_labels, pred_labels):
        groups[p][t] += 1
    n = len(true_labels)
    return round(sum(c.most_common(1)[0][1] for c in groups.values()) / n, 4) if n else 0.0


def pairwise_cluster_scores(true_ids: Sequence[Any], pred_ids: Sequence[Any]) -> Dict[str, Any]:
    """
    Pairwise co-membership precision/recall/F1: a pair of items is a positive if both items
    share the same true cluster id; predicted positive if both share a predicted cluster id.
    """
    n = len(true_ids)
    tp = fp = fn = tn = 0
    for i in range(n):
        for j in range(i + 1, n):
            same_t = true_ids[i] == true_ids[j]
            same_p = pred_ids[i] == pred_ids[j]
            if same_t and same_p:
                tp += 1
            elif same_p and not same_t:
                fp += 1
            elif same_t and not same_p:
                fn += 1
            else:
                tn += 1
    return confusion_metrics(tp, fp, tn, fn)
