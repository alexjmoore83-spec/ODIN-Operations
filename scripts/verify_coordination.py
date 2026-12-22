"""
Coordination Indicator & Analytical Neutrality Verification Script.

Runs the coordination detector on a positive control AND on negative controls that a
real analyst must not confuse with coordination:
  - wire syndication: distinct legitimate outlets republish identical wire copy, staggered;
  - organic burst: many independent accounts post different text about one event quickly.

It asserts only properties the detector guarantees by design (human review required,
neutral language). Detection outcomes are PRINTED, not asserted, so a known limitation
(e.g. wire syndication being flagged) is visible instead of hidden.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.network.coordination import detect_coordination_patterns  # noqa: E402
from app.core.security import audit_analytical_language  # noqa: E402


def _report(name, docs, expected):
    res = detect_coordination_patterns(docs)
    flagged = sorted(res["participating_accounts"])
    print(f"\n[{name}] ground truth: {expected}")
    print(f"  overall_status: {res['overall_status']} (confidence {res['confidence']})")
    print(f"  ratings: {res.get('indicator_ratings')}")
    print(f"  flagged accounts: {flagged}")
    assert res["human_review_required"] is True
    text = f"{res['overall_status']} {res.get('limitations', '')} {' '.join((res.get('indicator_ratings') or {}).values())}"
    compliant, violations = audit_analytical_language(text)
    assert compliant, violations
    return res


def verify_coordination_and_neutrality():
    print("=" * 70)
    print("COORDINATION INDICATORS: POSITIVE AND NEGATIVE CONTROLS")
    print("=" * 70)
    t0 = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)

    msg = "BREAKING: Emergency power grid desynchronization confirmed https://alert.example/substation #PowerCrisis"
    positive = [{"id": i, "author": f"handle_{c}", "text": msg, "platform": "x",
                 "published_at": (t0 + timedelta(seconds=15 * i)).isoformat()} for i, c in enumerate("abc")]
    _report("positive control: identical copy within 30 s", positive, "COORDINATED")

    wire = "Regional utility says grid maintenance will continue through Friday, officials said in a statement."
    outlets = ["northgazette", "harborwire", "valleytimes", "coastalpost"]
    syndication = [{"id": i, "author": o, "text": wire, "platform": "news",
                    "published_at": (t0 + timedelta(minutes=2 + 13 * i)).isoformat()} for i, o in enumerate(outlets)]
    _report("negative control: wire syndication by distinct outlets", syndication, "NOT coordinated")

    burst_texts = [
        "power just went out in my whole street #blackout", "anyone else lose electricity downtown? #blackout",
        "lights flickered then nothing, grid down again #blackout", "office generator kicked in, citywide outage? #blackout",
        "traffic lights dead on 5th avenue #blackout",
    ]
    burst = [{"id": i, "author": f"resident_{i}", "text": t, "platform": "x",
              "published_at": (t0 + timedelta(seconds=40 * i)).isoformat()} for i, t in enumerate(burst_texts)]
    _report("negative control: organic burst", burst, "NOT coordinated")

    print("\nNOTE: identical-text clusters are matched without any time window, so legitimate wire")
    print("syndication is reported as a text-similarity indicator. See docs/ANALYTICAL_VALIDATION_REPORT.md.")
    print("=" * 70)


if __name__ == "__main__":
    verify_coordination_and_neutrality()
