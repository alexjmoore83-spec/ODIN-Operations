"""
Database session management and initialization for SQLite / SQLAlchemy.
Configures WAL mode, enables foreign keys, and provides thread-safe sessions.

Schema management note: Alembic (``alembic upgrade head``) is the authoritative way to
create or evolve persistent databases. ``init_db()`` remains as an idempotent safety net
that creates *missing* tables only; it never alters existing tables.
"""

from contextlib import contextmanager
from typing import Generator
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker, Session
from app.core.config import settings
from app.database.models import Base

from sqlalchemy.pool import NullPool

# Configure engine for SQLite concurrency vs PostgreSQL production connection pooling
if settings.is_sqlite:
    connect_args = {"check_same_thread": False}
    engine_kwargs = {"poolclass": NullPool}
else:
    connect_args = {}
    engine_kwargs = {
        "pool_size": settings.DB_POOL_SIZE,
        "max_overflow": settings.DB_MAX_OVERFLOW,
        "pool_timeout": settings.DB_POOL_TIMEOUT,
        "pool_recycle": settings.DB_POOL_RECYCLE,
        "pool_pre_ping": True,
    }

engine = create_engine(
    settings.resolved_database_url,
    connect_args=connect_args,
    echo=settings.DB_ECHO,
    **engine_kwargs,
)


# SQLite specific optimizations: foreign keys and WAL mode
@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    # Only touch genuine sqlite3 connections (the listener is global to all engines).
    if dbapi_connection.__class__.__module__.startswith("sqlite3") or "sqlite" in type(dbapi_connection).__module__:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            # Read-only / immutable connections cannot change journal mode; that is fine.
            pass
        finally:
            cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def ensure_audit_triggers(eng) -> None:
    """
    Make ``audit_events`` append-only at the database level (SQLite). Idempotent. Databases created by Alembic already
    have these triggers; databases created by ``create_all`` (tests, first run) get them here.
    """
    if eng.dialect.name != "sqlite":
        return
    from sqlalchemy import text as _t

    with eng.begin() as conn:
        exists = conn.execute(_t("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_events'")).first()
        if not exists:
            return
        conn.execute(_t("CREATE TRIGGER IF NOT EXISTS audit_events_no_update BEFORE UPDATE ON audit_events "
                        "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END"))
        conn.execute(_t("CREATE TRIGGER IF NOT EXISTS audit_events_no_delete BEFORE DELETE ON audit_events "
                        "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END"))


def init_db(target_engine=None) -> None:
    """Create all database tables."""
    eng = target_engine or engine
    if settings.DATABASE_URL.startswith("sqlite"):
        settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=eng)
    ensure_audit_triggers(eng)


def get_db() -> Generator[Session, None, None]:
    """Dependency generator for FastAPI and standard callers."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def get_db_context() -> Generator[Session, None, None]:
    """Context manager for standalone scripts and background tasks."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
