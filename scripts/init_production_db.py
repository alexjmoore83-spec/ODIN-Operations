"""
Production Database Initialization and Preflight Verification Script.
Initializes a clean operational database via Alembic migrations, verifies schema completeness,
and ensures complete isolation from synthetic/demo test fixtures.

Usage:
    python scripts/init_production_db.py [--verify-only] [--db-url <url>]
"""

import sys
import os
import argparse
from pathlib import Path
from urllib.parse import urlparse
from alembic.config import Config
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.database.models import (
    Base,
    Investigation,
    AnalyticFinding,
    Evidence,
    Document,
    DocumentAppearance,
    DocumentTranslation,
    Narrative,
    Hypothesis,
    Watchlist,
    Detection,
)

EXPECTED_DOMAIN_TABLES = sorted(list(Base.metadata.tables.keys()))


def mask_url_credentials(url: str) -> str:
    """Mask password in database URL for safe logging."""
    try:
        parsed = urlparse(url)
        if parsed.password:
            masked_netloc = parsed.netloc.replace(f":{parsed.password}@", ":******@")
            return url.replace(parsed.netloc, masked_netloc)
    except Exception:
        pass
    return url


def init_and_verify_production_db(
    target_url: str = None,
    verify_only: bool = False,
    allow_dev_db: bool = False,
) -> bool:
    """
    Initialize and verify a clean operational production database.
    """
    # 1. Resolve target database URL
    if not target_url:
        # In production mode, settings.DATABASE_URL automatically resolves to PRODUCTION_DATABASE_URL
        target_url = settings.DATABASE_URL
        if target_url == "sqlite:///./data/odin.db" and not allow_dev_db:
            # Default safety redirect: don't touch the development database
            target_url = settings.PRODUCTION_DATABASE_URL

    masked_url = mask_url_credentials(target_url)
    print("=" * 80)
    print("OPERATIONAL PRODUCTION DATABASE INITIALIZATION & AUDIT")
    print(f"Target Database: {masked_url}")
    print(f"Verify Only:     {verify_only}")
    print(f"App Environment: {settings.APP_ENV}")
    print("=" * 80)

    # Protect dev database from accidental overwrite
    if "odin.db" in target_url and not allow_dev_db and not verify_only:
        print("\n[SAFETY GUARD] Target URL points to the local development database (odin.db)!", file=sys.stderr)
        print("To protect existing demonstration and dev data, production initialization will not run on odin.db.", file=sys.stderr)
        print("To verify odin.db without modification, use '--verify-only --allow-dev-db'.", file=sys.stderr)
        return False

    # 2. Run Alembic migrations to HEAD if not in verify-only mode
    if not verify_only:
        print("\n[*] Applying Alembic migrations to HEAD...")
        alembic_ini_path = str(BASE_DIR / "alembic.ini")
        alembic_cfg = Config(alembic_ini_path)
        alembic_cfg.set_main_option("sqlalchemy.url", target_url)
        orig_env_db = os.environ.get("DATABASE_URL")
        try:
            os.environ["DATABASE_URL"] = target_url
            command.upgrade(alembic_cfg, "head")
        finally:
            if orig_env_db is not None:
                os.environ["DATABASE_URL"] = orig_env_db
            elif "DATABASE_URL" in os.environ:
                del os.environ["DATABASE_URL"]
        print("  [+] Alembic migrations applied successfully.")

    # 3. Verify schema tables
    print("\n[*] Inspecting database schema...")
    connect_args = {"check_same_thread": False} if target_url.startswith("sqlite") else {}
    engine = create_engine(target_url, connect_args=connect_args)
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    missing_tables = [t for t in EXPECTED_DOMAIN_TABLES if t not in existing_tables]
    if missing_tables:
        print(f"  [-] FAILED: Missing required domain tables: {missing_tables}", file=sys.stderr)
        return False
    print(f"  [+] All {len(EXPECTED_DOMAIN_TABLES)} domain tables verified present.")

    if "alembic_version" not in existing_tables:
        print("  [-] FAILED: Missing alembic_version table.", file=sys.stderr)
        return False

    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        print(f"  [+] Alembic revision head: {rev}")

    # 4. Audit table row counts for clean operational state
    print("\n[*] Auditing operational data hygiene...")
    SessionClass = sessionmaker(bind=engine)
    session = SessionClass()

    hygiene_checks = [
        ("Investigations", session.query(Investigation).count()),
        ("Analytic Findings", session.query(AnalyticFinding).count()),
        ("Verified Evidence Tokens", session.query(Evidence).count()),
        ("Catalog Documents", session.query(Document).count()),
        ("Document Appearances", session.query(DocumentAppearance).count()),
        ("Translations", session.query(DocumentTranslation).count()),
        ("Narrative Clusters", session.query(Narrative).count()),
        ("Hypotheses", session.query(Hypothesis).count()),
        ("Watchlists", session.query(Watchlist).count()),
        ("Change Detections", session.query(Detection).count()),
    ]

    total_records = sum(count for _, count in hygiene_checks)

    for label, count in hygiene_checks:
        status_str = "CLEAN (0)" if count == 0 else f"POPULATED ({count:,})"
        print(f"  - {label:<28}: {status_str}")

    session.close()

    print("\n" + "=" * 80)
    if total_records == 0:
        print("RESULT: OPERATIONAL DATABASE IS 100% CLEAN AND READY FOR PRODUCTION")
        print("0 synthetic investigations, 0 fabricated findings, 0 demo records present.")
        print("=" * 80)
        return True
    else:
        print(f"RESULT: DATABASE CONTAINS {total_records:,} RECORDS")
        print("This database is not empty. If this is a pre-existing operational database,")
        print("verify all records represent genuine intelligence work.")
        print("=" * 80)
        return False


def main():
    parser = argparse.ArgumentParser(description="Initialize and verify a clean production operational database.")
    parser.add_argument("--db-url", type=str, default=None, help="Target database URL (defaults to production DB)")
    parser.add_argument("--verify-only", action="store_true", help="Only verify existing schema and counts without migrating")
    parser.add_argument("--allow-dev-db", action="store_true", help="Allow running verification against local development DB")

    args = parser.parse_args()
    success = init_and_verify_production_db(
        target_url=args.db_url,
        verify_only=args.verify_only,
        allow_dev_db=args.allow_dev_db,
    )
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
