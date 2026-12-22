"""
UI tests for the Investigations, Evidence and Reports pages and the shared multilingual panel.

Each test renders the real page function with Streamlit's AppTest against a *private* SQLite
database seeded with XSS payloads (never the shared fixture DB, never data/), with an explicit
authenticated user published through ``app.ui.context.set_ui_user``.

Covers: escaped rendering of hostile finding/evidence/investigation text, manual findings never
validated at creation, cross-case evidence never offered, analyst validation disabled, admin
validation refusal reasons surfaced, case scope selector consistency (no rerun loop), evidence
registry scoping, excerpt validation on minting, and report generation receiving ``user=``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from streamlit.testing.v1 import AppTest

from app.core.security import compute_sha256
from app.database.models import (
    AnalyticFinding,
    Base,
    Document,
    DocumentAppearance,
    DocumentTranslation,
    Evidence,
    Investigation,
    Source,
)

INV_TITLE_XSS = '<script>alert("inv")</script> Case One'
FINDING_XSS = "<img src=x onerror=alert('finding')> Routing shift precedes maintenance window."
DOC_A_TEXT = "Port authorities <script>alert('doc')</script> report anomalous routing changes for vessels."
AUTHOR_XSS = "<img src=x onerror=alert('author')>"
RAW_MARKERS = ("<script>alert", "<img src=x", "onerror=alert('")


# ---------------------------------------------------------------------------
# Private database
# ---------------------------------------------------------------------------

@pytest.fixture
def db_url(tmp_path):
    url = f"sqlite:///{tmp_path / 'ui_cases.db'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    base = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    src = Source(name="Wire <b>Feed</b>", platform="news", source_type="public_web", url="https://example.invalid")
    s.add(src)
    s.flush()
    inv1 = Investigation(id=1, title=INV_TITLE_XSS, research_question="Does <b>routing</b> change?", status="OPEN")
    inv2 = Investigation(id=2, title="Other case", research_question="Unrelated question.", status="OPEN")
    s.add_all([inv1, inv2])
    s.flush()

    def _doc(text, author, i, inv_id=None, snippet=None):
        d = Document(
            source_id=src.id, title=text[:60], text=text, author=author, platform="news",
            url=f"https://example.invalid/{i}", publication_timestamp=base + timedelta(days=i),
            collection_timestamp=base + timedelta(days=i, hours=3), content_hash=compute_sha256(text),
        )
        s.add(d)
        s.flush()
        meta = {}
        if inv_id:
            meta["investigation_id"] = inv_id
        if snippet is not None:
            meta["is_snippet_only"] = snippet
        s.add(DocumentAppearance(
            document_id=d.id, source_id=src.id, url=d.url, author=author, platform="news",
            publication_timestamp=d.publication_timestamp, collection_timestamp=d.collection_timestamp,
            raw_metadata=__import__("json").dumps(meta),
        ))
        return d

    doc_a = _doc(DOC_A_TEXT, AUTHOR_XSS, 0, inv_id=1, snippet=True)
    doc_b = _doc("Other case document text about semiconductors.", "other_author", 1, inv_id=2)
    doc_c = _doc("Catalog document about undersea cables near the strait.", "catalog_author", 2)
    s.add_all([
        Evidence(evidence_id="EVID-000001", investigation_id=1, source_id=src.id, document_id=doc_a.id,
                 excerpt="Port authorities <script>alert('doc')</script> report", evidence_type="text_excerpt",
                 analyst_notes="<i>note</i>"),
        Evidence(evidence_id="EVID-000002", investigation_id=2, source_id=src.id, document_id=doc_b.id,
                 excerpt="Other case document text", evidence_type="text_excerpt"),
        Evidence(evidence_id="EVID-000003", investigation_id=None, source_id=src.id, document_id=doc_c.id,
                 excerpt="undersea cables", evidence_type="text_excerpt"),
    ])
    s.flush()
    f1 = AnalyticFinding(id=1, investigation_id=1, finding=FINDING_XSS, confidence="Moderate",
                         methodology="<u>method</u>", analyst_validated=False)
    f1.set_evidence_ids(["EVID-000001"])
    f2 = AnalyticFinding(id=2, investigation_id=1, finding="Cross-case citation finding.", confidence="Low",
                         analyst_validated=False)
    f2.set_evidence_ids(["EVID-000002"])
    s.add_all([f1, f2])
    s.commit()
    s.close()
    engine.dispose()
    return url


def _db(db_url):
    return sessionmaker(bind=create_engine(db_url))()


# ---------------------------------------------------------------------------
# AppTest harness
# ---------------------------------------------------------------------------

def _page_script(db_url, page, role, scoped, active_id):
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
        st.session_state["active_investigation_id"] = active_id
    fn = {
        "investigations": "render_investigations_view",
        "evidence": "render_evidence_view",
        "reports": "render_reports_view",
    }[page]
    getattr(importlib.import_module(f"app.ui.{page}"), fn)(session)


def _run(db_url, page, role="ADMIN", scoped=None, active_id=1, query_inv=None):
    at = AppTest.from_function(_page_script, args=(db_url, page, role, scoped, active_id), default_timeout=60)
    if query_inv is not None:
        at.query_params["inv"] = str(query_inv)
    at.run()
    assert len(at.exception) == 0, " | ".join(str(e.value)[:400] for e in at.exception)
    return at


def _html_bodies(at):
    return [m.value for m in at.markdown if m.proto.allow_html]


def _assert_no_raw_payload(at):
    for body in _html_bodies(at):
        for marker in RAW_MARKERS:
            assert marker not in body, f"unescaped payload {marker!r} rendered as HTML: {body[:300]}"


def _button(at, label_prefix):
    matches = [b for b in at.button if str(b.label).startswith(label_prefix)]
    assert matches, f"no button starting with {label_prefix!r}: {[b.label for b in at.button]}"
    return matches[0]


# ---------------------------------------------------------------------------
# Investigations page
# ---------------------------------------------------------------------------

def test_investigation_page_escapes_hostile_text(db_url):
    at = _run(db_url, "investigations")
    _assert_no_raw_payload(at)
    html = " ".join(_html_bodies(at))
    assert "&lt;img src=x onerror=alert(&#x27;finding&#x27;)&gt;" in html  # finding rendered, escaped
    assert "&lt;script&gt;alert(&quot;inv&quot;)&lt;/script&gt;" in html  # investigation title escaped
    assert "&lt;script&gt;alert(&#x27;doc&#x27;)&lt;/script&gt;" in html  # evidence excerpt escaped
    assert "REQUIRES VALIDATION" in html  # status system: icon + label


def test_manual_finding_offers_only_case_evidence_and_no_signoff(db_url):
    at = _run(db_url, "investigations")
    ms = [m for m in at.multiselect if "Cite evidence attached to case #1" in str(m.label)]
    assert len(ms) == 1
    opts = " ".join(ms[0].options)
    assert "EVID-000001" in opts
    assert "EVID-000002" not in opts and "EVID-000003" not in opts
    assert not any("valid" in str(c.label).lower() or "sign off" in str(c.label).lower() for c in at.checkbox)


def test_manual_finding_is_always_stored_unvalidated(db_url):
    at = _run(db_url, "investigations")
    [ta] = [t for t in at.text_area if t.label == "Finding statement"]
    ta.set_value("Manual analyst assertion about routing.")
    [ms] = [m for m in at.multiselect if "Cite evidence" in str(m.label)]
    ms.set_value(["EVID-000001"])
    _button(at, "Record draft finding").click().run()
    assert len(at.exception) == 0
    s = _db(db_url)
    f = s.query(AnalyticFinding).filter_by(finding="Manual analyst assertion about routing.").one()
    assert f.analyst_validated is False
    assert f.get_evidence_ids() == ["EVID-000001"]
    assert any("REQUIRES VALIDATION" in str(x.value) for x in at.success)


def test_analyst_validate_disabled_admin_enabled(db_url):
    at = _run(db_url, "investigations", role="ANALYST", scoped=[1])
    btn = _button(at, "✓ Validate finding #1")
    assert btn.disabled is True
    at_admin = _run(db_url, "investigations", role="ADMIN")
    assert _button(at_admin, "✓ Validate finding #1").disabled is False


def test_admin_validation_refusal_reason_is_shown(db_url):
    at = _run(db_url, "investigations")
    _button(at, "✓ Validate finding #2").click().run()
    errors = " ".join(str(e.value) for e in at.error)
    assert "Validation refused" in errors and "another investigation" in errors
    assert _db(db_url).query(AnalyticFinding).filter_by(id=2).one().analyst_validated is False


def test_admin_validation_succeeds_through_service(db_url):
    at = _run(db_url, "investigations")
    _button(at, "✓ Validate finding #1").click().run()
    assert len(at.exception) == 0
    assert _db(db_url).query(AnalyticFinding).filter_by(id=1).one().analyst_validated is True


def test_scoped_analyst_selector_lists_only_accessible_cases_without_loop(db_url):
    # Active id points at an unauthorized case: page must render (no rerun loop) without opening it.
    at = _run(db_url, "investigations", role="ANALYST", scoped=[1], active_id=2, query_inv=2)
    sel = at.selectbox(key="inv_page_case_selector")
    labels = " ".join(sel.options)
    assert "#1" in labels and "#2" not in labels
    assert sel.value == 0
    assert any("Requested case unavailable" in b for b in _html_bodies(at))
    assert "Other case" not in " ".join(_html_bodies(at))


def test_selector_change_updates_scope_and_query_param_once(db_url):
    at = _run(db_url, "investigations", active_id=None)
    at.selectbox(key="inv_page_case_selector").set_value(1).run()
    assert len(at.exception) == 0
    assert at.session_state["active_investigation_id"] == 1
    assert at.query_params.get("inv") in ("1", ["1"])
    assert at.selectbox(key="inv_page_case_selector").value == 1


def test_case_creation_records_open_and_selects_new_case(db_url):
    at = _run(db_url, "investigations", active_id=None)
    [title] = [t for t in at.text_input if t.label == "Investigation title"]
    [question] = [t for t in at.text_area if t.label == "Primary research question"]
    title.set_value("New <b>case</b>")
    question.set_value("What changed?")
    _button(at, "Open investigation").click().run()
    assert len(at.exception) == 0
    inv = _db(db_url).query(Investigation).filter_by(title="New <b>case</b>").one()
    assert inv.status == "OPEN"
    assert at.session_state["active_investigation_id"] == inv.id
    _assert_no_raw_payload(at)


def test_scoped_analyst_creating_inaccessible_case_gets_explanation(db_url):
    at = _run(db_url, "investigations", role="ANALYST", scoped=[1], active_id=1)
    [title] = [t for t in at.text_input if t.label == "Investigation title"]
    [question] = [t for t in at.text_area if t.label == "Primary research question"]
    title.set_value("Analyst case")
    question.set_value("Q?")
    _button(at, "Open investigation").click().run()
    assert len(at.exception) == 0
    # Service boundary (create_investigation) refuses case-scoped analysts with an explanation;
    # no orphaned, inaccessible case is created.
    assert any("scoped to specific investigations" in str(e.value) for e in at.error)
    assert at.session_state["active_investigation_id"] == 1


# ---------------------------------------------------------------------------
# Evidence page
# ---------------------------------------------------------------------------

def test_evidence_registry_scoped_to_case_and_catalog(db_url):
    at = _run(db_url, "evidence")
    _assert_no_raw_payload(at)
    tokens = list(at.dataframe[0].value["Token"])
    assert tokens == ["EVID-000001"]
    at.radio(key="ev_registry_scope_1").set_value("catalog").run()
    tokens = list(at.dataframe[0].value["Token"])
    assert tokens == ["EVID-000003"]
    assert all("EVID-000002" not in str(df.value) for df in at.dataframe)
    assert any("Showing 1 of 1" in str(c.value) for c in at.caption)


def test_evidence_card_shows_snippet_and_publication_vs_collection(db_url):
    at = _run(db_url, "evidence")
    html = " ".join(_html_bodies(at))
    assert "snippet only" in html
    assert "PUBLISHED" in html and "COLLECTED" in html
    assert "hash verified" in html


def test_mint_rejects_excerpt_not_in_source(db_url):
    at = _run(db_url, "evidence")
    [ta] = [t for t in at.text_area if t.label == "Verbatim excerpt"]
    ta.set_value("This sentence does not occur in the document.")
    _button(at, "⚡ Mint evidence token").click().run()
    assert any("Excerpt not found" in str(e.value) for e in at.error)
    assert _db(db_url).query(Evidence).count() == 3


def test_mint_valid_excerpt_attaches_to_active_case(db_url):
    at = _run(db_url, "evidence")
    [ta] = [t for t in at.text_area if t.label == "Verbatim excerpt"]
    ta.set_value("report anomalous routing changes")
    _button(at, "⚡ Mint evidence token").click().run()
    assert len(at.exception) == 0
    s = _db(db_url)
    new = s.query(Evidence).filter_by(excerpt="report anomalous routing changes").one()
    assert new.investigation_id == 1


# ---------------------------------------------------------------------------
# Reports page
# ---------------------------------------------------------------------------

def test_report_generation_receives_user_and_renders_safely(db_url, monkeypatch):
    import app.reporting.analyst_report as ar

    calls = []
    real = ar.generate_analyst_report

    def spy(session, investigation_id, user=None):
        calls.append((investigation_id, getattr(user, "username", None)))
        return real(session, investigation_id, user=user)

    monkeypatch.setattr(ar, "generate_analyst_report", spy)
    at = _run(db_url, "reports")
    _button(at, "📑 Generate Analyst Report").click().run()
    assert len(at.exception) == 0, [str(e.value)[:300] for e in at.exception]
    assert calls == [(1, "ui_admin")]
    _assert_no_raw_payload(at)
    html = " ".join(_html_bodies(at))
    assert "PUBLICATION RANGE" in html and "COLLECTION RANGE" in html
    # Report markdown is rendered without unsafe HTML.
    report_md = [m for m in at.markdown if "Intelligence Analyst Report" in m.value]
    assert report_md and all(not m.proto.allow_html for m in report_md)
    labels = " ".join(str(d.label) for d in at.download_button)
    for fmt in ("Markdown", "HTML", "JSON", "Findings"):
        assert fmt in labels


def test_case_bundle_export_admin_only(db_url):
    at = _run(db_url, "reports", role="ANALYST", scoped=[1])
    assert _button(at, "📦 Prepare case bundle").disabled is True
    at_admin = _run(db_url, "reports")
    assert _button(at_admin, "📦 Prepare case bundle").disabled is False


# ---------------------------------------------------------------------------
# Shared helpers & multilingual panel (pure unit tests)
# ---------------------------------------------------------------------------

def test_multilingual_fields_are_escaped():
    from app.ui.multilingual import _translation_html, _unavailable_html

    t = DocumentTranslation(
        source_language="ar", target_language="en", original_text_hash="a" * 64,
        translated_text="<script>alert('t')</script> text", translated_text_hash="b" * 64,
        translation_provider="<img src=x onerror=alert('p')>", translation_model="<b>m</b>",
        translation_status="TRANSLATED",
    )
    out = _translation_html(t)
    assert "<script>alert" not in out and "<img src=x" not in out and "<b>m</b>" not in out
    assert "Machine translation" in out and "not human-verified" in out
    t_fail = DocumentTranslation(source_language="ru", target_language="en", original_text_hash="c" * 64,
                                 translation_status="TRANSLATION_FAILED",
                                 error_message="<script>alert('err')</script>")
    out = _unavailable_html(t_fail, "<i>lang</i>")
    assert "<script>alert" not in out and "<i>lang</i>" not in out
    assert "preserved" in out


def test_excerpt_match_and_synthetic_hash_label():
    from app.ui.case_widgets import excerpt_match, integrity_badges_html

    assert excerpt_match("quick brown", "The quick brown fox") == "exact"
    assert excerpt_match("quick   brown\nfox", "The quick brown fox") == "normalized"
    assert excerpt_match("slow fox", "The quick brown fox") is None
    mismatch = {"hash_status": "mismatch", "excerpt_status": "exact"}
    assert "synthetic fixture hash scheme" in integrity_badges_html(mismatch, True)
    assert "hash mismatch" in integrity_badges_html(mismatch, False)
