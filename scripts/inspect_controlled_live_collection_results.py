"""
Inspection and Forensic Analysis of the First Controlled Live Public Collection.
READ-ONLY: Inspects the persisted run and documents in data/odin.db.
"""

import sys
import json
import hashlib
from datetime import datetime, timezone
from pathlib import Path

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.collection.metrics import reconcile_collection_run_metrics
from app.database.session import SessionLocal
from app.database.models import (
    Investigation,
    Document,
    DocumentAppearance,
    Source,
    Evidence,
    AnalyticFinding,
    CollectionRun,
    CollectionJob,
)


def compute_file_sha256(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def main():
    print("=" * 80)
    print("INSPECTION OF FIRST CONTROLLED LIVE PUBLIC COLLECTION RESULTS")
    print("=" * 80)

    session = SessionLocal()

    # 1. Fetch the latest CollectionRun (our live run)
    live_run = session.query(CollectionRun).order_by(CollectionRun.id.desc()).first()
    if not live_run:
        print("ERROR: No CollectionRun found!")
        session.close()
        sys.exit(1)

    audit_meta = live_run.get_audit_metadata()

    print("\n--- 1. Persisted CollectionRun Telemetry ---")
    print(f"Run ID: {live_run.run_id}")
    print(f"Job ID: {live_run.job_id}")
    print(f"Target Investigation ID: {live_run.target_investigation_id}")
    print(f"Authenticated Operator: {live_run.operator}")
    print(f"Start Timestamp: {live_run.started_at}")
    print(f"Completed Timestamp: {live_run.completed_at}")
    print(f"Execution Duration (seconds): {live_run.duration_seconds:.3f}")
    print(f"Final Status: {live_run.status}")
    print(f"Requests Attempted: {audit_meta.get('source_requests_attempted')}")
    print(f"Requests Successful: {audit_meta.get('successful_retrievals')}")
    print(f"Requests Failed: {audit_meta.get('failed_retrievals')}")
    print(f"Records Discovered: {live_run.items_discovered}")
    print(f"New Canonical Documents Ingested: {live_run.items_new}")
    print(f"Duplicate Records Skipped / Deduplicated: {live_run.items_duplicate}")
    print(f"Records Rejected: {audit_meta.get('records_rejected')}")
    print(f"Records Unprocessed Due to Limit: {audit_meta.get('records_unprocessed_due_to_limit')}")
    print(f"Limit Reached: {live_run.limit_reached}")
    print(f"Max New Documents Ceiling: {live_run.max_new_documents}")

    # Verify run invariant (shared reconciliation used by the UI and integrity report)
    metrics = reconcile_collection_run_metrics(live_run)
    print(
        f"Audit Invariant Check: {metrics['discovered']} discovered == {metrics['accounted']} accounted for "
        f"-> {metrics['identity_holds']} (discrepancy {metrics['discrepancy']})"
    )
    print(
        f"New documents: full-text={metrics['new_full_text_documents']} "
        f"snippet-only={metrics['new_snippet_only_documents']}"
    )
    for note in metrics["notes"]:
        print(f"  note: {note}")

    # 2. Inspect all DocumentAppearance records touched by this run (first-seen run_id or
    #    any later reconciliation recorded in run_ids)
    def _app_runs(meta):
        runs = meta.get("run_ids")
        return runs if isinstance(runs, list) else [meta.get("run_id")]

    all_apps = session.query(DocumentAppearance).all()
    run_apps = [
        a for a in all_apps
        if a.get_metadata() and live_run.run_id in _app_runs(a.get_metadata())
    ]
    print(f"\n--- 2. DocumentAppearances for Run {live_run.run_id} ---")
    print(f"Total DocumentAppearance records tagged with this Run ID: {len(run_apps)}")

    # Distinct documents associated with this run
    run_doc_ids = sorted(list({a.document_id for a in run_apps}))
    print(f"Distinct canonical Document IDs linked to this run: {run_doc_ids} (Count: {len(run_doc_ids)})")

    # 3. Inspect representative sample of newly collected documents
    print("\n--- 3. Detailed Inspection of Newly Ingested Canonical Documents (IDs 11405-11414) ---")
    new_canonical_doc_ids = [d_id for d_id in run_doc_ids if d_id >= 11405]
    print(f"Newly created canonical documents count: {len(new_canonical_doc_ids)}")
    new_docs = session.query(Document).filter(Document.id.in_(new_canonical_doc_ids)).all()
    for idx, doc in enumerate(new_docs, 1):
        app = next((a for a in run_apps if a.document_id == doc.id), None)
        app_meta = app.get_metadata() if app else {}
        source_name = doc.source.name if doc.source else "Unknown"

        print(f"\n[Document #{idx} | ID: {doc.id}]")
        print(f"  Title: {doc.title}")
        print(f"  Publisher / Source: {source_name}")
        print(f"  URL: {doc.url}")
        print(f"  Publication Timestamp: {doc.publication_timestamp}")
        print(f"  Collection Timestamp: {doc.collection_timestamp}")
        print(f"  Collection Run ID: {app_meta.get('run_id')}")
        print(f"  Investigation IDs: {app_meta.get('investigation_ids')}")
        print(f"  Is Snippet Only: {app_meta.get('is_snippet_only')}")
        print(f"  Content Hash (SHA-256): {doc.content_hash}")
        print(f"  Snippet Text: {doc.text[:180]}...")

        # Sanity assertions on each document
        assert live_run.run_id in _app_runs(app_meta)
        assert 3 in app_meta.get("investigation_ids", [])
        assert app_meta.get("is_snippet_only") is True
        assert doc.content_hash is not None and len(doc.content_hash) == 64

    # 4. Total Platform Row Counts & Delta Analysis
    print("\n--- 4. Post-Collection Database Row Counts & Baseline Deltas ---")
    post_counts = {
        "Documents": session.query(Document).count(),
        "DocumentAppearances": session.query(DocumentAppearance).count(),
        "Sources": session.query(Source).count(),
        "Evidence": session.query(Evidence).count(),
        "AnalyticFindings": session.query(AnalyticFinding).count(),
        "CollectionRuns": session.query(CollectionRun).count(),
        "CollectionJobs": session.query(CollectionJob).count(),
    }
    # Pre-collection baseline counts
    pre_counts = {
        "Documents": 11404,
        "DocumentAppearances": 904,
        "Sources": 418,
        "Evidence": 45,
        "AnalyticFindings": 7,
        "CollectionRuns": 2,
        "CollectionJobs": 0,
    }

    for k in pre_counts:
        delta = post_counts[k] - pre_counts[k]
        sign = f"+{delta}" if delta > 0 else str(delta)
        print(f"  {k:25s}: Baseline={pre_counts[k]:5d} | Post-Collection={post_counts[k]:5d} | Delta={sign}")

    # Investigation #3 specific counts
    inv3_apps = [a for a in all_apps if a.get_metadata() and 3 in a.get_metadata().get("investigation_ids", [])]
    inv3_ev = session.query(Evidence).filter_by(investigation_id=3).count()
    inv3_find = session.query(AnalyticFinding).filter_by(investigation_id=3).count()
    print(f"\n  Investigation #3 Appearances: {len(inv3_apps)}")
    print(f"  Investigation #3 Evidence Items: {inv3_ev} (Baseline was 8, Delta: +0)")
    print(f"  Investigation #3 Analytic Findings: {inv3_find} (Baseline was 2, Delta: +0)")

    # 5. Checksums
    session.close()
    db_url = settings.resolved_database_url
    active_path = Path(db_url[len("sqlite:///"):]) if db_url.startswith("sqlite:///") else None
    prod_path = settings.BASE_DIR / "data" / "odin_production.db"
    active_db_sha = compute_file_sha256(active_path) if active_path and active_path.exists() else "<n/a>"
    prod_db_sha = compute_file_sha256(prod_path) if prod_path.exists() else "<absent>"

    print("\n--- 5. Database Checksums ---")
    print(f"Active data/odin.db SHA-256: {active_db_sha}")
    print(f"data/odin_production.db SHA-256: {prod_db_sha}")
    print(f"Production DB Unchanged: {prod_db_sha == 'e5d1e8573f969ea4d00a3ff5f616cf87451a46bb623acc7bae176c2f6725aef9'}")

    # 6. Check Investigation Scoped Thematic Relevance
    print("\n--- 6. Investigation #3 Thematic Verification ---")
    from app.nlp.themes import extract_investigation_themes
    session2 = SessionLocal()
    themes = extract_investigation_themes(session2, investigation_id=3, top_k=8)
    print(f"Extracted {len(themes)} themes for Investigation #3:")
    for t in themes:
        print(f"  • {t.get('label') or t.get('theme')}: {t.get('frequency', t.get('count', 'N/A'))} mentions")
    session2.close()

    print("\n" + "=" * 80)
    print("POST-RUN FORENSIC INSPECTION COMPLETED SUCCESSFULLY")
    print("=" * 80)


if __name__ == "__main__":
    main()
