"""
UI interaction tests for the Information Integrity workspace.

Rendering-only smoke tests live in ``test_ui_page_smoke.py`` and ``test_ui_empty_state_acceptance.py``.
These tests exercise the actual data flow: clicking "Run extraction" writes derived claim rows through the
service, and recording an analyst decision updates the claim, the revision history and the audit trail.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from streamlit.testing.v1 import AppTest

from app.core.config import settings
from app.database.models import Base, Claim, Investigation
from app.database.session import SessionLocal

INV = 2  # 4-document synthetic case in the hermetic fixture database


def _page_script(db_url, investigation_id):
    """Closure-free script for AppTest (its source is re-executed on every run)."""
    import streamlit as st
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.auth.models import Role, User
    from app.ui.context import set_ui_user
    from app.ui.integrity import render_integrity_view

    if "_integrity_ui_db" not in st.session_state:
        st.session_state["_integrity_ui_db"] = sessionmaker(bind=create_engine(db_url))()
    session = st.session_state["_integrity_ui_db"]
    session.expire_all()
    set_ui_user(User(username="ui_integrity_admin", role=Role.ADMIN, password_hash="x", is_active=True,
                     authorized_investigation_ids=None))
    st.session_state["active_investigation_id"] = investigation_id
    render_integrity_view(session)


@pytest.fixture
def app():
    at = AppTest.from_function(_page_script, args=(settings.DATABASE_URL, INV), default_timeout=120)
    at.run()
    return at


def _claim_count(investigation_id=INV):
    session = SessionLocal()
    try:
        return session.query(Claim).filter_by(investigation_id=investigation_id).count()
    finally:
        session.close()


def test_page_renders_all_workspace_tabs(app):
    assert not app.exception, [str(e.value) for e in app.exception]
    assert len(app.tabs) == 7
    text = "\n".join(str(m.value) for m in app.markdown) + "\n".join(str(c.value) for c in app.caption)
    assert "Information Integrity Analysis" in text
    assert "Derived analysis only" in text
    assert "not empirically validated" in text.lower()
    assert "Analyst review required" in text


def test_running_extraction_from_the_ui_persists_claims_and_review(app):
    before = _claim_count()
    assert app.button(key=f"integ_run_{INV}") is not None
    app.button(key=f"integ_run_{INV}").click().run()
    assert not app.exception, [str(e.value) for e in app.exception]
    # The page reruns after the action, so inspect the persisted result (and its audit event)
    # rather than a transient st.success banner.
    after = _claim_count()
    assert after >= max(1, before)
    from app.core import audit
    session = SessionLocal()
    try:
        assert audit.events(session, limit=50, action="integrity.analyze_document")
    finally:
        session.close()

    # The Claims tab sees the newly stored rows and offers an analyst decision form.
    select = app.selectbox(key=f"claim_select_{INV}")
    claim_id = select.value
    session = SessionLocal()
    try:
        assert claim_id in {row.id for row in session.query(Claim).filter_by(investigation_id=INV).all()}
    finally:
        session.close()

    app.text_area(key=f"rev_rat_{claim_id}").set_value(
        "No independent record has been examined; the claim remains unverified."
    )
    app.selectbox(key=f"rev_status_{claim_id}").set_value("unverified")
    app.selectbox(key=f"rev_conf_{claim_id}").set_value("insufficient")
    app.button(key=f"rev_btn_{claim_id}").click().run()
    assert not app.exception, [str(e.value) for e in app.exception]

    from app.core import audit
    session = SessionLocal()
    try:
        claim = session.query(Claim).filter_by(id=claim_id, investigation_id=INV).one()
        assert claim.origin == "analyst"
        assert claim.review_status == "reviewed"
        assert claim.verification_status == "unverified"
        assert claim.reviewed_by == "ui_integrity_admin"
        assert claim.version >= 2
        events = audit.events(session, limit=50, action="integrity.claim_review")
        assert any(e["target"] == f"claim:{claim_id}" and e["actor"] == "ui_integrity_admin" for e in events)
    finally:
        session.close()


def test_missing_investigation_selection_shows_an_empty_state(tmp_path):
    url = f"sqlite:///{tmp_path / 'empty_integrity.db'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    engine.dispose()

    def script(db_url):
        import streamlit as st
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from app.auth.models import Role, User
        from app.ui.context import set_ui_user
        from app.ui.integrity import render_integrity_view

        if "_integrity_ui_db" not in st.session_state:
            st.session_state["_integrity_ui_db"] = sessionmaker(bind=create_engine(db_url))()
        session = st.session_state["_integrity_ui_db"]
        set_ui_user(User(username="ui_integrity_admin", role=Role.ADMIN, password_hash="x", is_active=True,
                         authorized_investigation_ids=None))
        st.session_state["active_investigation_id"] = None
        render_integrity_view(session)

    at = AppTest.from_function(script, args=(url,), default_timeout=60)
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    text = "\n".join(str(m.value) for m in at.markdown) + "\n".join(str(c.value) for c in at.caption)
    assert "Select an investigation" in text
    assert len(at.tabs) == 0
    # Rendering an unselected page never writes derived rows.
    session = sessionmaker(bind=create_engine(url))()
    try:
        assert session.query(Claim).count() == 0
        assert session.query(Investigation).count() == 0
    finally:
        session.close()
