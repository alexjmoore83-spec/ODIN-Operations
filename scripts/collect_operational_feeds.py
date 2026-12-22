"""
Operational Public Collection Script.
Collects publicly accessible OSINT feeds (Google News RSS) through the audited
CollectionOrchestrator: SystemContext attribution, CollectionRun audit record, kill-switch
check and the hard ceiling of 10 NEW canonical documents per run.

Contains ZERO synthetic personas, ZERO fabricated findings, and ZERO demo fixtures.

THIS SCRIPT PERFORMS LIVE NETWORK COLLECTION. It refuses to run unless
--i-understand-this-is-live-collection is passed, and refuses when
COLLECTION_KILL_SWITCH is engaged.

Usage:
    python scripts/collect_operational_feeds.py --i-understand-this-is-live-collection \
        [--query "search term"] [--lang en|ru|zh|ar|fa|tr] [--max-new-documents N<=10] \
        [--investigation-id ID]
"""

import sys
import argparse
from pathlib import Path
from typing import List, Optional

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.core.logging import get_logger
from app.collection.orchestrator import (
    CollectionOrchestrator,
    SystemContext,
    MAX_ALLOWED_NEW_DOCUMENTS,
    validate_max_new_documents,
)
from app.collection.metrics import reconcile_collection_run_metrics

logger = get_logger("scripts.collect_operational_feeds")

LIVE_FLAG = "--i-understand-this-is-live-collection"
SYSTEM_IDENTITY = "operational_feeds_script"

LANG_PARAMS = {
    "en": {"hl": "en-US", "gl": "US", "ceid": "US:en"},
    "ru": {"hl": "ru", "gl": "RU", "ceid": "RU:ru"},
    "zh": {"hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"},
    "ar": {"hl": "ar", "gl": "EG", "ceid": "EG:ar"},
    "fa": {"hl": "fa", "gl": "IR", "ceid": "IR:fa"},
    "tr": {"hl": "tr", "gl": "TR", "ceid": "TR:tr"},
}


class CollectionRefused(RuntimeError):
    """Raised when pre-flight safety checks refuse to start live collection."""


def collect_public_news(
    query: str,
    lang: str = "en",
    max_new_documents: int = MAX_ALLOWED_NEW_DOCUMENTS,
    session=None,
    investigation_id: Optional[int] = None,
    registry=None,
):
    """
    Execute public Google News collection through CollectionOrchestrator.execute_collection.
    Returns the persisted CollectionRun.
    """
    if getattr(settings, "COLLECTION_KILL_SWITCH", False):
        raise CollectionRefused("COLLECTION_KILL_SWITCH is engaged; live collection refused.")
    cap = validate_max_new_documents(max_new_documents)

    close_session = False
    if session is None:
        from app.database.session import SessionLocal, init_db

        init_db()
        session = SessionLocal()
        close_session = True

    try:
        orchestrator = CollectionOrchestrator(session, registry=registry)
        print(f"[*] Collecting public news for: '{query}' [lang={lang}] (max {cap} new documents)...")
        run = orchestrator.execute_collection(
            queries=[query],
            provider_keys=["google_news"],
            investigation_id=investigation_id,
            parameters=dict(LANG_PARAMS.get(lang, LANG_PARAMS["en"])),
            system_context=SystemContext(SYSTEM_IDENTITY),
            max_new_documents=cap,
        )
        metrics = reconcile_collection_run_metrics(run)
        print(
            f"  [+] Run {run.run_id} ({run.status}): discovered={metrics['discovered']} "
            f"new={metrics['new_documents']} duplicates={metrics['duplicates_reconciled']} "
            f"rejected={metrics['rejected']} unprocessed_due_to_limit={metrics['unprocessed_due_to_limit']}"
        )
        return run
    finally:
        if close_session:
            session.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Collect real public news into the operational database (LIVE).")
    parser.add_argument("--query", type=str, default="Baltic undersea infrastructure maritime", help="Search query")
    parser.add_argument("--lang", type=str, default="en", choices=sorted(LANG_PARAMS), help="Language feed")
    parser.add_argument(
        "--max-new-documents",
        type=int,
        default=MAX_ALLOWED_NEW_DOCUMENTS,
        help=f"Maximum NEW canonical documents for this run (1..{MAX_ALLOWED_NEW_DOCUMENTS}).",
    )
    parser.add_argument("--investigation-id", type=int, default=None, help="Optional investigation to scope into")
    parser.add_argument(
        LIVE_FLAG,
        dest="live_ack",
        action="store_true",
        help="Required acknowledgement that this script performs live network collection.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.live_ack:
        print(f"REFUSED: this script performs live collection. Re-run with {LIVE_FLAG}.", file=sys.stderr)
        return 2
    if getattr(settings, "COLLECTION_KILL_SWITCH", False):
        print("REFUSED: COLLECTION_KILL_SWITCH is engaged.", file=sys.stderr)
        return 3
    try:
        cap = validate_max_new_documents(args.max_new_documents)
    except ValueError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    collect_public_news(
        query=args.query,
        lang=args.lang,
        max_new_documents=cap,
        investigation_id=args.investigation_id,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
