"""
Deterministic, offline fixture database builder for the automated test suite.

The suite previously depended on (and wrote into) the developer's working database
``data/odin.db``. This builder produces an equivalent, fully synthetic database in a
disposable location so tests are hermetic and repeatable:

* Investigation #1 - the synthetic benchmark corpus produced by
  ``scripts/seed_demo_data.py`` (seeded RNG -> identical document IDs on every build),
  Evidence EVID-000001..EVID-000009 and Findings #1-#3.
* Investigations #2 and #3 - small synthetic cases (explicitly marked SYNTHETIC TEST FIXTURE)
  with their own evidence and four *unvalidated* findings (#4-#7) so that RBAC and
  validation-boundary tests have stable targets.

It refuses to run against anything except the URL configured by tests/conftest.py.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.core.security import compute_sha256
from app.database.models import (
    AnalyticFinding,
    Document,
    DocumentAppearance,
    Evidence,
    Investigation,
    Source,
)
from app.database.session import SessionLocal, init_db

FIXTURE_DOCUMENT_COUNT = 10500

_CASES = [
    {
        "title": "[SYNTHETIC TEST FIXTURE] Baltic Undersea Infrastructure Claims",
        "question": "Synthetic fixture: how are claims about Baltic undersea cable damage propagating? (Not a real investigation)",
        "platform": "fixture_news_rss",
        "texts": [
            "Fixture wire report: regional operators confirm inspection of a damaged Baltic subsea cable segment.",
            "Fixture editorial: commentators speculate about sabotage of Baltic undersea infrastructure without evidence.",
            "Fixture statement: coast guard says investigation of the Baltic cable incident is ongoing.",
            "Fixture analysis: shipping-tracker data shows an anchor-drag pattern near the damaged cable route.",
        ],
        "findings": [
            "Fixture finding: sabotage framing appears in commentary before any official attribution statement.",
            "Fixture finding: official sources describe the cause of the cable damage as NOT ESTABLISHED.",
        ],
    },
    {
        "title": "[SYNTHETIC TEST FIXTURE] Semiconductor Export Control Narratives",
        "question": "Synthetic fixture: which narratives compete around semiconductor export controls? (Not a real investigation)",
        "platform": "fixture_news_rss",
        "texts": [
            "Fixture trade report: new semiconductor export control rules restrict advanced chip shipments.",
            "Fixture op-ed: critics argue chip export controls accelerate domestic substitution efforts.",
            "Fixture briefing: industry groups request clarification on licensing for legacy-node equipment.",
            "Fixture feature: chip smuggling cases illustrate enforcement challenges for export controls.",
        ],
        "findings": [
            "Fixture finding: coverage frames export controls primarily as an enforcement problem.",
            "Fixture finding: claims of large-scale smuggling volumes are NOT ESTABLISHED by available records.",
        ],
    },
]


def _assert_disposable_target() -> None:
    url = settings.DATABASE_URL
    expected = os.environ.get("ODIN_TEST_DATABASE_URL")
    if not expected or url != expected:
        raise RuntimeError(
            "Refusing to build fixture database: DATABASE_URL is not the disposable test database "
            f"configured by tests/conftest.py (got {url!r})."
        )
    if "odin.db" in url.replace("test_odin.db", "") or "odin_production" in url:
        raise RuntimeError(f"Refusing to build fixture database against a project database: {url!r}")


def build_fixture_database(total_documents: int = FIXTURE_DOCUMENT_COUNT) -> None:
    """Populate the disposable test database with deterministic synthetic fixtures."""
    _assert_disposable_target()

    from scripts.seed_demo_data import generate_synthetic_dataset

    init_db()
    if os.environ.get("ODIN_SUITE_PG_URL"):
        # Opt-in PostgreSQL run: conftest has already verified the target is a LOOPBACK database it just wiped, and the
        # production guard treats every PostgreSQL URL as production. Use the guard's own documented override, here only.
        sys.argv.append("--allow-demo-in-production")
    generate_synthetic_dataset(total_documents, allow_reset=True)

    session = SessionLocal()
    try:
        base_time = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
        src = Source(
            name="Fixture Public Feed (SYNTHETIC TEST FIXTURE)",
            platform="fixture_news_rss",
            source_type="synthetic_fixture",
            url="https://fixture.invalid/feed",
            reliability_note="Deterministic test fixture source. Not real data.",
        )
        session.add(src)
        session.flush()

        next_evidence_seq = (session.query(Evidence).count() or 0) + 1
        for case_index, case in enumerate(_CASES):
            inv = Investigation(title=case["title"], research_question=case["question"], status="OPEN")
            session.add(inv)
            session.flush()

            tokens = []
            for i, text in enumerate(case["texts"]):
                pub = base_time + timedelta(days=case_index * 3 + i, hours=i)
                doc = Document(
                    source_id=src.id,
                    title=text[:80],
                    text=text,
                    author=f"fixture_author_{case_index}_{i}",
                    platform=case["platform"],
                    url=f"https://fixture.invalid/case{inv.id}/doc{i}",
                    publication_timestamp=pub,
                    collection_timestamp=pub + timedelta(hours=2),
                    content_hash=compute_sha256(text),
                )
                session.add(doc)
                session.flush()
                session.add(
                    DocumentAppearance(
                        document_id=doc.id,
                        source_id=src.id,
                        url=doc.url,
                        author=doc.author,
                        platform=doc.platform,
                        headline=doc.title,
                        publication_timestamp=pub,
                        collection_timestamp=pub + timedelta(hours=2),
                        raw_metadata=json.dumps(
                            {"investigation_id": inv.id, "investigation_ids": [inv.id], "fixture": True}
                        ),
                    )
                )
                token = Evidence.format_evidence_id(next_evidence_seq)
                while session.query(Evidence).filter_by(evidence_id=token).first() is not None:
                    next_evidence_seq += 1
                    token = Evidence.format_evidence_id(next_evidence_seq)
                next_evidence_seq += 1
                session.add(
                    Evidence(
                        evidence_id=token,
                        investigation_id=inv.id,
                        source_id=src.id,
                        document_id=doc.id,
                        excerpt=text,
                        evidence_type="text_excerpt",
                        analyst_notes="Synthetic test fixture evidence.",
                    )
                )
                tokens.append(token)
            session.flush()

            for j, finding_text in enumerate(case["findings"]):
                f = AnalyticFinding(
                    investigation_id=inv.id,
                    finding=f"{finding_text} [{tokens[j]}]",
                    confidence="Moderate",
                    methodology="Synthetic test fixture.",
                    analyst_validated=False,
                )
                f.set_evidence_ids([tokens[j]])
                session.add(f)
        session.commit()
    finally:
        session.close()
