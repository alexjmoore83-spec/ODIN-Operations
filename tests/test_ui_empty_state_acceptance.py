"""
Empty-workspace acceptance for all 14 application pages (Phase F of the stabilization mission).

A freshly created operational database (Option 1) contains no rows. Every page must render without
exceptions on it, for an administrator and for an analyst with no authorized cases, must never invent data,
and must fail soft (explanatory message, not a traceback) when asked for something that does not exist.

Each test renders the real page function with Streamlit's AppTest against a private, empty SQLite file under
pytest's tmp_path. The shared fixture database and everything under data/ are never touched.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker
from streamlit.testing.v1 import AppTest

from app.database.models import Base

PAGES = {
    "home": ("app.ui.dashboard", "render_home_dashboard"),
    "workspace": ("app.ui.workspace", "render_multi_panel_workspace"),
    "integrity": ("app.ui.integrity", "render_integrity_view"),
    "narratives": ("app.ui.narratives", "render_narratives_view"),
    "networks": ("app.ui.networks", "render_networks_view"),
    "propagation": ("app.ui.timeline", "render_propagation_view"),
    "geospatial": ("app.ui.geospatial", "render_geospatial_view"),
    "investigations": ("app.ui.investigations", "render_investigations_view"),
    "evidence": ("app.ui.evidence", "render_evidence_view"),
    "collection": ("app.ui.collection_view", "render_collection_view"),
    "osint": ("app.ui.osint_view", "render_osint_view"),
    "ai_analyst": ("app.ui.ai_assistant", "render_ai_assistant_view"),
    "reports": ("app.ui.reports", "render_reports_view"),
    "settings": ("app.ui.settings_view", "render_settings_view"),
}


@pytest.fixture
def empty_db_url(tmp_path):
    url = f"sqlite:///{tmp_path / 'empty_workspace.db'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    engine.dispose()
    return url


def _table_counts(url: str) -> dict:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return {t.name: conn.execute(func.count().select().select_from(t)).scalar() for t in Base.metadata.sorted_tables}
    finally:
        engine.dispose()


def _make_script():
    """Build the AppTest script as a closure-free function (AppTest re-executes its source)."""

    def script(db_url, module_name, func_name, role, scoped, doc_id):
        import importlib

        import streamlit as st
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from app.auth.models import Role, User
        from app.ui.context import set_ui_user

        if "_test_db" not in st.session_state:
            st.session_state["_test_db"] = sessionmaker(bind=create_engine(db_url))()
        session = st.session_state["_test_db"]
        session.expire_all()
        set_ui_user(User(username=f"ui_{role.lower()}", role=Role(role), password_hash="x", is_active=True,
                         authorized_investigation_ids=scoped))
        if "active_investigation_id" not in st.session_state:
            st.session_state["active_investigation_id"] = None
        if doc_id is not None:
            from app.ui.evidence import MINT_DOC_KEY

            st.session_state[MINT_DOC_KEY] = doc_id
        getattr(importlib.import_module(module_name), func_name)(session)

    return script


def _run(db_url, page, role="ADMIN", scoped=None, theme="dark", doc_id=None):
    module_name, func_name = PAGES[page]
    at = AppTest.from_function(_make_script(), args=(db_url, module_name, func_name, role, scoped, doc_id), default_timeout=90)
    at.query_params["theme"] = theme
    at.run()
    return at


def _messages(at) -> str:
    return " | ".join(str(e.value)[:300] for e in at.exception)


def _text(at) -> str:
    parts = [str(m.value) for m in at.markdown] + [str(i.value) for i in at.info] + [str(w.value) for w in at.warning]
    return "\n".join(parts)


def test_inventory_covers_exactly_fourteen_pages():
    assert len(PAGES) == 14


@pytest.mark.parametrize("page", sorted(PAGES))
def test_every_page_renders_on_empty_database_as_admin(page, empty_db_url):
    before = _table_counts(empty_db_url)
    assert not any(before.values()), "fixture database must be empty"
    at = _run(empty_db_url, page)
    assert len(at.exception) == 0, f"{page}: {_messages(at)}"
    assert _table_counts(empty_db_url) == before, f"{page}: rendering an empty workspace must not write rows"


@pytest.mark.parametrize("page", ["home", "investigations", "evidence", "reports", "collection", "workspace"])
def test_pages_render_on_empty_database_in_light_theme(page, empty_db_url):
    at = _run(empty_db_url, page, theme="light")
    assert len(at.exception) == 0, f"{page}: {_messages(at)}"


@pytest.mark.parametrize("page", sorted(set(PAGES) - {"settings"}))
def test_analyst_without_cases_renders_every_page_without_exceptions(page, empty_db_url):
    """A scoped analyst with an empty authorization list sees empty states, never errors or other cases' data."""
    before = _table_counts(empty_db_url)
    at = _run(empty_db_url, page, role="ANALYST", scoped=[])
    assert len(at.exception) == 0, f"{page}: {_messages(at)}"
    assert _table_counts(empty_db_url) == before


def test_home_shows_clean_workspace_welcome_and_no_fabricated_counts(empty_db_url):
    at = _run(empty_db_url, "home")
    text = _text(at)
    assert "Welcome · clean workspace" in text
    assert "NO INVESTIGATIONS YET" in text


def test_evidence_page_explains_missing_document_instead_of_failing(empty_db_url):
    at = _run(empty_db_url, "evidence", doc_id=999)
    assert len(at.exception) == 0, _messages(at)
    assert any("No document with ID #999 exists in this database" in str(i.value) for i in at.info), _text(at)


def test_evidence_page_default_selection_on_empty_corpus_is_an_info_message_not_an_error(empty_db_url):
    at = _run(empty_db_url, "evidence")
    assert len(at.exception) == 0, _messages(at)
    assert len(at.error) == 0, [str(e.value) for e in at.error]
    assert any("No document with ID #" in str(i.value) for i in at.info), _text(at)


def test_collection_page_on_empty_database_disables_runs_without_cases(empty_db_url, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "COLLECTION_KILL_SWITCH", True)
    at = _run(empty_db_url, "collection")
    assert len(at.exception) == 0, _messages(at)
    run_buttons = [b for b in at.button if str(b.key or "").startswith(("btn_run_job_", "btn_run_wl_"))]
    assert run_buttons == []
    ondemand = [b for b in at.button if b.key == "btn_ondemand_collect"]
    assert ondemand and all(b.disabled for b in ondemand)
    assert "KILL SWITCH ENGAGED" in _text(at)


def test_settings_page_is_not_available_to_non_admin_through_the_router():
    """The router (app/main.py) denies Settings to non-admins; this pins the guard text in source."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")
    assert "current_user.role != Role.ADMIN" in src
    assert "ACCESS RESTRICTED" in src


def test_page_raising_database_error_is_surfaced_by_streamlit_not_swallowed_silently(empty_db_url):
    """
    Error handling contract: a failing query inside a page is NOT silently converted to success. Streamlit
    surfaces it as an exception element, which the browser harness counts as a failure. Pins that behaviour so
    a future blanket try/except cannot hide real errors from QA.
    """
    def boom_script(db_url):
        import streamlit as st
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy import text as _t

        session = sessionmaker(bind=create_engine(db_url))()
        st.write("before")
        session.execute(_t("SELECT * FROM table_that_does_not_exist"))

    at = AppTest.from_function(boom_script, args=(empty_db_url,), default_timeout=30)
    at.run()
    assert len(at.exception) == 1


def test_evidence_token_column_is_wide_enough_to_show_a_full_token():
    """
    Regression (found in a real-browser screenshot): a 'small' Token column truncated 'EVID-000014' to
    'EVID-00001', making different tokens look identical. Tokens are the citation key and must never be ambiguous.
    """
    from app.ui.case_widgets import EVIDENCE_COLUMN_CONFIG

    assert EVIDENCE_COLUMN_CONFIG["Token"]["width"] in ("medium", "large")
