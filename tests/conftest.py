"""
Hermetic test-suite configuration.

This module is imported by pytest *before* any test module, and therefore before
``app.core.config`` is imported. It redirects every stateful path the application
uses to a disposable per-run directory so that the suite can never read from or write
to the developer's working database (``data/odin.db``), the production/reference
database (``data/odin_production.db``), archive snapshots, or the session
revocation list under ``data/``.

It also removes live provider credentials from the environment so that the default
suite is deterministic and offline. Opt-in live provider tests remain skippable via
explicit environment variables (e.g. OPENROUTER_API_KEY set in the shell).
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

_RUN_DIR = Path(tempfile.mkdtemp(prefix="odin_pytest_"))
_DATA_DIR = _RUN_DIR / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_DB_PATH = _DATA_DIR / "test_odin.db"
_DB_URL = f"sqlite:///{_DB_PATH}"

# OPT-IN: run the suite's shared fixture database on a DISPOSABLE loopback PostgreSQL server instead of SQLite, e.g.
#   ODIN_SUITE_PG_URL=postgresql+psycopg://postgres:pw@127.0.0.1:55432/odin_suite   (needs `psycopg`; the database is wiped)
_PG_URL = os.environ.get("ODIN_SUITE_PG_URL", "")
if _PG_URL:
    from sqlalchemy.engine import make_url as _make_url

    _u = _make_url(_PG_URL)
    if _u.get_backend_name() != "postgresql" or _u.host not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError("ODIN_SUITE_PG_URL must be a LOOPBACK postgresql URL (it is wiped before the run)")
    if "odin_suite" not in (_u.database or "") and "test" not in (_u.database or ""):
        raise RuntimeError("ODIN_SUITE_PG_URL database name must contain 'odin_suite' or 'test' (it is wiped)")
    from sqlalchemy import create_engine as _ce, text as _text

    _e = _ce(_PG_URL)
    with _e.begin() as _c:
        _c.execute(_text("DROP SCHEMA public CASCADE"))
        _c.execute(_text("CREATE SCHEMA public"))
    _e.dispose()
    _DB_URL = _PG_URL

os.environ["DATA_DIR"] = str(_DATA_DIR)
os.environ["SAMPLE_DIR"] = str(_DATA_DIR / "sample")
os.environ["SYNTHETIC_DIR"] = str(_DATA_DIR / "synthetic")
os.environ["CASES_DIR"] = str(_DATA_DIR / "cases")
os.environ["EXPORTS_DIR"] = str(_DATA_DIR / "exports")
os.environ["ARCHIVES_DIR"] = str(_DATA_DIR / "archives")
os.environ["DATABASE_PATH"] = str(_DB_PATH)
os.environ["DATABASE_URL"] = _DB_URL
os.environ["ODIN_TEST_DATABASE_URL"] = _DB_URL
os.environ["APP_ENV"] = "test"
os.environ["AI_PROVIDER"] = "mock"
os.environ["AI_ROUTING_MODE"] = "fallback"
os.environ["ODIN_TESTING"] = "1"
# The production default is fail-closed (kill switch engaged). The suite exercises collection services
# with mocked providers only, so it releases the switch explicitly; tests that assert the default or the
# engaged behaviour set the value themselves (see tests/test_collection_safeguards.py).
os.environ["COLLECTION_KILL_SWITCH"] = "false"
# Deterministic signing key for the test process only (never used outside tests).
os.environ["AUTH_SECRET_KEY"] = "pytest-only-signing-key-not-a-secret-000000000000"
os.environ["API_AUTH_TOKEN"] = ""
# The shipped default is open access (no sign-in). The suite keeps exercising the optional sign-in layer.
os.environ["AUTH_ENABLED"] = "true"

# Strip live credentials inherited from .env so the default suite never calls paid APIs.
for _key in (
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "OLLAMA_CLOUD_API_KEY",
    "OPENAI_COMPAT_API_KEY",
    "NVIDIA_API_KEY",
    "NV_API_KEY",
):
    if os.environ.get("ODIN_LIVE_TESTS") == "1" and _key in os.environ:
        continue
    os.environ[_key] = ""

# Never let the real auth user table from .env leak into tests.
for _key in (
    "AUTH_USERS_JSON",
    "AUTH_ADMIN_PASSWORD_HASH",
    "AUTH_ANALYST1_PASSWORD_HASH",
    "AUTH_ANALYST2_PASSWORD_HASH",
    "AUTH_ANALYST3_PASSWORD_HASH",
):
    os.environ[_key] = ""

# Provision a test-only administrator account (hash of a throwaway test passphrase).
from tests.fixtures.test_credentials import TEST_ADMIN_PASSWORD, TEST_ADMIN_USERNAME  # noqa: E402
from app.auth.password import hash_password  # noqa: E402

os.environ["AUTH_ADMIN_USERNAME"] = TEST_ADMIN_USERNAME
os.environ["AUTH_ADMIN_PASSWORD_HASH"] = hash_password(TEST_ADMIN_PASSWORD)

import pytest  # noqa: E402


# Tests that assert the SQLite-default environment itself ("settings are SQLite", "the guard accepts a sqlite target"...). They are
# correct as written and keep running in the normal suite; they cannot hold when the whole environment is deliberately PostgreSQL.
_SQLITE_ENVIRONMENT_ONLY = {
    "tests/test_database_compatibility.py::test_database_settings_helpers",
    "tests/test_production_data_isolation.py::test_production_guard_enforcement",
    "tests/test_collection_integrity.py::test_build_mission_scenarios_guards",
    "tests/test_collection_integrity.py::test_controlled_live_collection_preflight_follows_database_url",
}


def pytest_collection_modifyitems(config, items):
    if not os.environ.get("ODIN_SUITE_PG_URL"):
        return
    skip = pytest.mark.skip(reason="asserts the SQLite-default environment; not applicable when ODIN_SUITE_PG_URL selects PostgreSQL")
    for item in items:
        if item.nodeid in _SQLITE_ENVIRONMENT_ONLY:
            item.add_marker(skip)


def pytest_sessionstart(session):
    from tests.fixtures.build_fixture_db import build_fixture_database

    build_fixture_database()


def pytest_sessionfinish(session, exitstatus):
    if os.environ.get("ODIN_KEEP_TEST_DATA") != "1":
        shutil.rmtree(_RUN_DIR, ignore_errors=True)


@pytest.fixture(scope="session")
def test_data_dir() -> Path:
    return _DATA_DIR


@pytest.fixture(scope="session")
def test_database_url() -> str:
    return _DB_URL
