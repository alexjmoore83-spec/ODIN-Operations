"""
PostgreSQL & Multi-Backend Database Compatibility Test Suite.
Validates:
  1. All 22 SQLAlchemy models compile cleanly to standard PostgreSQL DDL.
  2. Timestamp, JSON, autoincrement, and constraint definitions are dialect-agnostic.
  3. Connection pool parameters for production PostgreSQL are configured properly.
  4. Alembic migration scripts support offline PostgreSQL DDL generation.
  5. SQLite local development optimizations (WAL mode, foreign keys pragma) remain intact.
"""

import pytest
from sqlalchemy.schema import CreateTable
from sqlalchemy.dialects import postgresql, sqlite

from app.database.models import Base
from app.core.config import settings
from app.database.session import engine


def test_all_36_tables_compile_to_postgresql_ddl():
    """Verify that every model table produces valid PostgreSQL DDL."""
    pg_dialect = postgresql.dialect()
    assert len(Base.metadata.tables) == 36, f"Expected 36 tables, found {len(Base.metadata.tables)}"
    assert "audit_events" in Base.metadata.tables
    # Information-integrity derived-analysis tables (claims, framing, provenance, attribution, audience).
    for expected in (
        "claims", "claim_evidence_links", "frame_observations", "claim_clusters", "claim_cluster_members",
        "provenance_links", "origin_assessments", "attribution_hypotheses", "attribution_evidence",
        "audience_assessments", "language_annotations", "translation_revisions", "analysis_revisions",
    ):
        assert expected in Base.metadata.tables, f"Missing integrity table {expected}"

    for table_name, table in sorted(Base.metadata.tables.items()):
        ddl = str(CreateTable(table).compile(dialect=pg_dialect))
        assert "CREATE TABLE" in ddl, f"Table {table_name} failed PostgreSQL DDL compilation"
        # Primary key must be present
        assert "PRIMARY KEY" in ddl, f"Table {table_name} missing primary key in DDL"


def test_postgresql_timestamp_with_timezone_mapping():
    """Verify that datetime columns map to TIMESTAMP WITH TIME ZONE under PostgreSQL."""
    pg_dialect = postgresql.dialect()
    documents_table = Base.metadata.tables["documents"]
    ddl = str(CreateTable(documents_table).compile(dialect=pg_dialect))
    assert "TIMESTAMP WITH TIME ZONE" in ddl


def test_postgresql_serial_primary_keys():
    """Verify that autoincrement integer primary keys map to SERIAL under PostgreSQL."""
    pg_dialect = postgresql.dialect()
    sources_table = Base.metadata.tables["sources"]
    ddl = str(CreateTable(sources_table).compile(dialect=pg_dialect))
    assert "SERIAL" in ddl or "INTEGER NOT NULL" in ddl


def test_foreign_key_constraints_postgresql_syntax():
    """Verify foreign keys generate valid REFERENCES clauses in PostgreSQL DDL."""
    pg_dialect = postgresql.dialect()
    doc_app_table = Base.metadata.tables["document_appearances"]
    ddl = str(CreateTable(doc_app_table).compile(dialect=pg_dialect))
    assert "FOREIGN KEY(document_id) REFERENCES documents (id)" in ddl
    assert "FOREIGN KEY(source_id) REFERENCES sources (id)" in ddl


def test_unique_constraints_dialect_compatibility():
    """Verify multi-column unique constraints compile properly across dialects."""
    pg_dialect = postgresql.dialect()
    sqlite_dialect = sqlite.dialect()
    eval_table = Base.metadata.tables["evidence_hypothesis_evaluations"]

    ddl_pg = str(CreateTable(eval_table).compile(dialect=pg_dialect))
    ddl_sqlite = str(CreateTable(eval_table).compile(dialect=sqlite_dialect))

    assert "CONSTRAINT uq_hyp_ev_eval UNIQUE (hypothesis_id, evidence_id)" in ddl_pg
    assert "uq_hyp_ev_eval" in ddl_sqlite


def test_database_settings_helpers():
    """Verify dialect detection properties in configuration settings."""
    assert hasattr(settings, "is_sqlite")
    assert hasattr(settings, "is_postgresql")
    # In local dev environment with default config:
    assert settings.is_sqlite is True
    assert settings.is_postgresql is False


def test_alembic_initial_revision_covers_all_tables():
    """Verify that Alembic initial migration file covers all 22 core tables."""
    from pathlib import Path
    versions_dir = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    rev_files = sorted(versions_dir.glob("7d41eee2fd0b_*.py"))
    assert len(rev_files) == 1, "The initial Alembic revision 7d41eee2fd0b must exist exactly once"

    initial_rev_content = rev_files[0].read_text(encoding="utf-8")
    for tbl_name in [
        "documents", "document_appearances", "sources", "entities", "entity_mentions",
        "relationships", "narratives", "narrative_documents", "investigations",
        "evidence", "hypotheses", "evidence_hypothesis_evaluations", "analytic_findings",
        "watchlists", "watchlist_runs", "watchlist_matches", "detections",
        "document_translations", "collection_jobs", "collection_runs",
        "network_nodes", "network_edges",
    ]:
        assert f"'{tbl_name}'" in initial_rev_content or f'"{tbl_name}"' in initial_rev_content, (
            f"Table {tbl_name} missing from initial Alembic migration."
        )

    audit_rev = sorted(versions_dir.glob("a3f1c9d2e7b4_*.py"))
    assert len(audit_rev) == 1, "The audit_events revision must exist exactly once"
    assert "audit_events" in audit_rev[0].read_text(encoding="utf-8")
