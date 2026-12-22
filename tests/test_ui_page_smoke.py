"""
In-process UI smoke tests: every page renders without exceptions, in both themes, globally and
scoped to investigations, with authentication enabled (admin and scoped analyst sessions).

Runs Streamlit's AppTest against the hermetic fixture database built by tests/conftest.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.core.config import settings

BASE_DIR = Path(__file__).resolve().parent.parent
MAIN = str(BASE_DIR / "app" / "main.py")

SLUGS = [
    "home", "workspace", "integrity", "narratives", "networks", "propagation", "geospatial", "investigations",
    "evidence", "collection", "osint", "ai_analyst", "reports", "settings",
]


def _login_token(username: str, role: str, investigations=None) -> str:
    """Create a valid platform session for a throwaway in-process user."""
    from app.auth.models import Role, User
    from app.auth.streamlit_auth import get_auth_service

    svc = get_auth_service()
    user = User(
        username=username,
        role=Role(role),
        password_hash="x",
        is_active=True,
        authorized_investigation_ids=investigations,
    )
    svc.provider._users[username] = user  # test-only registration in the in-memory provider
    return svc.create_session(user).token


def _run(slug: str, theme: str, inv: int | None, token: str | None):
    at = AppTest.from_file(MAIN, default_timeout=90)
    at.query_params["nav"] = slug
    at.query_params["theme"] = theme
    if inv:
        at.query_params["inv"] = str(inv)
    if token:
        at.session_state["auth_token"] = token
    at.run()
    return at


def _messages(at) -> str:
    return " | ".join(str(e.value)[:300] for e in at.exception)


@pytest.fixture(scope="module")
def admin_token():
    if not hasattr(__import__("app.auth.streamlit_auth", fromlist=["x"]).get_auth_service().provider, "_users"):
        pytest.skip("Auth provider does not expose an in-memory user registry for test sessions.")
    return _login_token("smoke_admin", "ADMIN")


@pytest.mark.parametrize("slug", SLUGS)
@pytest.mark.parametrize("inv", [None, 3])
def test_every_page_renders_dark_admin(slug, inv, admin_token):
    at = _run(slug, "dark", inv, admin_token)
    assert len(at.exception) == 0, f"{slug} inv={inv}: {_messages(at)}"


@pytest.mark.parametrize("slug", SLUGS)
def test_every_page_renders_light_admin_case1(slug, admin_token):
    at = _run(slug, "light", 1, admin_token)
    assert len(at.exception) == 0, f"{slug}: {_messages(at)}"


def test_scoped_analyst_cannot_select_unauthorized_investigation(admin_token):
    token = _login_token("smoke_analyst", "ANALYST", investigations=[2])
    at = _run("investigations", "dark", 3, token)
    assert len(at.exception) == 0, _messages(at)
    # Requested case 3 is not authorized: the active scope must not become 3.
    assert at.session_state["active_investigation_id"] != 3
    sb_labels = " ".join(str(o) for o in at.sidebar.selectbox[0].options) if at.sidebar.selectbox else ""
    assert "#3" not in sb_labels


def test_scoped_analyst_never_sees_settings(admin_token):
    token = _login_token("smoke_analyst2", "ANALYST", investigations=[2])
    at = _run("settings", "dark", None, token)
    assert len(at.exception) == 0, _messages(at)
    assert all("SETTINGS" not in o for o in at.sidebar.radio[0].options)


def test_unauthenticated_visit_shows_login_only():
    assert settings.AUTH_ENABLED
    at = AppTest.from_file(MAIN, default_timeout=60)
    at.query_params["nav"] = "evidence"
    at.run()
    assert len(at.exception) == 0, _messages(at)
    assert len(at.sidebar.radio) == 0  # navigation is not rendered before login
    assert any(ti.label and "password" in (ti.type or "").lower() for ti in at.text_input) or len(at.text_input) >= 2


def test_a_page_run_does_not_hold_a_database_connection_between_reruns(admin_token):
    """Regression: an open transaction per browser session exhausted the PostgreSQL connection pool (QueuePool limit)."""
    at = _run("networks", "dark", 2, admin_token)
    assert len(at.exception) == 0
    assert at.session_state["db_session"].in_transaction() is False
    at.run()  # a second rerun must also release it
    assert at.session_state["db_session"].in_transaction() is False
