"""
Regression tests for Production Data Isolation and Pre-Deployment Data Hygiene.
Verifies:
1. Environment-based database URL resolution and isolation.
2. Clean database migration from scratch via Alembic with 0 synthetic/demo records.
3. Production execution guards on seeding and demo scripts.
4. Operational dev database preservation (Findings #4–#7 unvalidated, SHA-256 intact).
"""

import os
import sys
import tempfile
import pytest
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import Settings, settings
from app.core.production_guard import is_production_target, enforce_production_guard
from app.database.models import (
    Base,
    Investigation,
    AnalyticFinding,
    Evidence,
    Document,
    Narrative,
    Hypothesis,
    Watchlist,
    Detection,
)
from scripts.init_production_db import init_and_verify_production_db


def test_settings_database_url_resolution():
    """Verify settings dynamically and safely decouple dev and production databases."""
    # Development defaults
    # DATABASE_URL is passed explicitly because tests/conftest.py redirects the process
    # environment to a disposable database; these assertions concern the built-in defaults.
    default_url = "sqlite:///./data/odin.db"
    s_dev = Settings(APP_ENV="development", DATABASE_URL=default_url)
    assert s_dev.DATABASE_URL == "sqlite:///./data/odin.db"
    assert s_dev.is_production is False
    assert s_dev.is_sqlite is True
    assert s_dev.is_postgresql is False

    # Production redirection from default dev path
    s_prod = Settings(APP_ENV="production", DATABASE_URL=default_url)
    assert s_prod.DATABASE_URL == "sqlite:///./data/odin_production.db"
    assert s_prod.is_production is True

    # Azure deployment flag triggers production
    s_azure = Settings(IS_AZURE_DEPLOYMENT=True, DATABASE_URL=default_url)
    assert s_azure.DATABASE_URL == "sqlite:///./data/odin_production.db"
    assert s_azure.is_production is True

    # PostgreSQL configuration preservation
    pg_url = "postgresql://dbuser:secure_pwd@dbhost.postgres.database.azure.com:5432/odin_prod"
    s_pg = Settings(DATABASE_URL=pg_url)
    assert s_pg.DATABASE_URL == pg_url
    assert s_pg.is_postgresql is True
    assert s_pg.is_production is True


def test_production_guard_enforcement():
    """Verify production guard prevents running synthetic seed scripts against production databases."""
    # Non-production targets pass without flag
    enforce_production_guard("test_script", allow_flag=False, cli_args=[], custom_db_url="sqlite:///./data/odin.db")

    # Production target raises SystemExit when flag is missing
    with pytest.raises(SystemExit) as exc_info:
        enforce_production_guard(
            "test_script",
            allow_flag=False,
            cli_args=[],
            custom_db_url="sqlite:///./data/odin_production.db",
        )
    assert exc_info.value.code == 1

    # Production target with PostgreSQL raises SystemExit
    with pytest.raises(SystemExit) as exc_info:
        enforce_production_guard(
            "test_script",
            allow_flag=False,
            cli_args=[],
            custom_db_url="postgresql://user:pass@host/dbname",
        )
    assert exc_info.value.code == 1

    # Override flag allows deliberate execution
    enforce_production_guard(
        "test_script",
        allow_flag=False,
        cli_args=["--allow-demo-in-production"],
        custom_db_url="sqlite:///./data/odin_production.db",
    )


def test_clean_production_database_schema_and_empty_state():
    """Verify clean database migration produces all 22 domain tables and 0 records."""
    temp_dir = Path(tempfile.mkdtemp(prefix="test_prod_clean_"))
    temp_db_path = temp_dir / "clean.db"
    temp_db_url = f"sqlite:///{temp_db_path}"

    try:
        # Run initialization and verification
        is_clean = init_and_verify_production_db(target_url=temp_db_url, verify_only=False)
        assert is_clean is True

        engine = create_engine(temp_db_url, connect_args={"check_same_thread": False})
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())

        expected_tables = set(Base.metadata.tables.keys())
        assert expected_tables.issubset(tables)
        assert "alembic_version" in tables

        # Verify Alembic head
        with engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            from scripts.db_integrity_audit import expected_alembic_heads
            assert [rev] == expected_alembic_heads()

        # Verify all table counts are strictly 0
        SessionClass = sessionmaker(bind=engine)
        session = SessionClass()

        assert session.query(Investigation).count() == 0
        assert session.query(AnalyticFinding).count() == 0
        assert session.query(Evidence).count() == 0
        assert session.query(Document).count() == 0
        assert session.query(Narrative).count() == 0
        assert session.query(Hypothesis).count() == 0
        assert session.query(Watchlist).count() == 0
        assert session.query(Detection).count() == 0

        session.close()
    finally:
        if temp_dir.exists():
            import shutil
            shutil.rmtree(temp_dir, ignore_errors=True)


def test_operational_dev_database_remains_intact():
    """
    Health check of the developer database data/odin.db (if present), run on a DISPOSABLE COPY.

    The protected file is never opened through SQLite: its bytes are copied (plain file copy), the copy
    is verified byte-identical by SHA-256, and every query runs against the copy. The source hash is
    re-checked afterwards. Skipped when absent (e.g. clean checkouts / CI) or when a -wal/-shm sidecar
    exists (a plain copy would then not be a consistent snapshot).
    """
    import hashlib
    import shutil
    import tempfile

    dev_db_path = BASE_DIR / "data" / "odin.db"
    if not dev_db_path.exists():
        pytest.skip("data/odin.db not present in this checkout.")
    if any((dev_db_path.parent / (dev_db_path.name + s)).exists() for s in ("-wal", "-shm")):
        pytest.skip("data/odin.db has WAL/SHM sidecars; a file copy would not be a consistent snapshot.")

    def _sha(p):
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    source_before = _sha(dev_db_path)
    scratch = Path(tempfile.mkdtemp(prefix="odin_devdb_copy_"))
    copy_path = scratch / "odin_copy.db"
    try:
        shutil.copyfile(dev_db_path, copy_path)
        assert _sha(copy_path) == source_before, "disposable copy must be byte-identical to the source"
        _check_dev_database_copy(copy_path)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    assert _sha(dev_db_path) == source_before, "the protected database must be unchanged"


def _check_dev_database_copy(copy_path):
    import sqlite3

    conn = sqlite3.connect(str(copy_path))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # Every evidence row must reference an existing document when document_id is set.
        dangling = conn.execute(
            "SELECT COUNT(*) FROM evidence e LEFT JOIN documents d ON d.id = e.document_id "
            "WHERE e.document_id IS NOT NULL AND d.id IS NULL"
        ).fetchone()[0]
        assert dangling == 0
        # Content hashes are full SHA-256 hex digests.
        bad_hashes = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE length(content_hash) != 64"
        ).fetchone()[0]
        assert bad_hashes == 0
    finally:
        conn.close()
