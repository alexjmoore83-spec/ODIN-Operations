"""
UI regression tests for Home, Workspace and AI Analyst (workstream UI-1).

Covers defects fixed in this workstream:
* Stored XSS: investigation titles, document authors/text, evidence excerpts, finding text and AI
  output were interpolated into ``unsafe_allow_html`` blocks unescaped (workspace.py ~L164/L268/
  L627/L748/L936; dashboard banner). Payloads are inserted into the hermetic fixture DB and the
  rendered markdown must contain ``&lt;img`` and never ``<img src=x``.
* Workspace AI tab re-validated citations without investigation / authorized tokens; it must use
  the ``citation_audit`` returned by ``AnalystAgent.answer_question(..., investigation_id, user)``.
* Workspace showed global data / auto-selected a case when none was active.
* Evidence inspector claimed "ATTACHED TO CASE #X" without checking ownership.
* Validate/revoke must pass ``user`` and stay disabled for non-admins.
* Hardcoded truth claims ("100% AUDIT VALIDITY", "AIR-GAPPED // VERIFIED") removed.
* Home entry points navigate; theme-sample disclosure helpers warn on small/historical/backfilled samples.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

BASE_DIR = Path(__file__).resolve().parent.parent
MAIN = str(BASE_DIR / "app" / "main.py")
PAYLOAD = "<img src=x onerror=alert(1)>"
RAW = "<img src=x"
ESCAPED = "&lt;img"
XSS_TOKEN = "EVID-990001"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _login_token(username: str, role: str, investigations=None) -> str:
    from app.auth.models import Role, User
    from app.auth.streamlit_auth import get_auth_service

    svc = get_auth_service()
    if not hasattr(svc.provider, "_users"):
        pytest.skip("Auth provider does not expose an in-memory user registry for test sessions.")
    user = User(
        username=username,
        role=Role(role),
        password_hash="x",
        is_active=True,
        authorized_investigation_ids=investigations,
    )
    svc.provider._users[username] = user
    return svc.create_session(user).token


@pytest.fixture(scope="module")
def admin_token():
    return _login_token("ui1_admin", "ADMIN")


@pytest.fixture(scope="module")
def xss_case():
    """A non-synthetic investigation whose every text field carries an HTML payload."""
    from app.database.models import AnalyticFinding, Document, Evidence, Investigation
    from app.database.session import SessionLocal

    s = SessionLocal()
    try:
        inv = Investigation(title=f"XSS case {PAYLOAD}", research_question=f"Question {PAYLOAD}", status="OPEN")
        s.add(inv)
        s.flush()
        doc = Document(
            title=f"Doc {PAYLOAD}",
            text=f"Body text {PAYLOAD} near the port of Rotterdam.",
            author=f"author{PAYLOAD}",
            platform="ui1_xss_platform",
            url="https://example.invalid/xss",
            publication_timestamp=datetime(2026, 9, 20, 10, 0, tzinfo=timezone.utc),
            collection_timestamp=datetime(2026, 9, 20, 11, 0, tzinfo=timezone.utc),
            content_hash="ui1-xss-content-hash-0001",
        )
        s.add(doc)
        s.flush()
        s.add(Evidence(
            evidence_id=XSS_TOKEN, investigation_id=inv.id, document_id=doc.id,
            excerpt=f"Excerpt {PAYLOAD}", evidence_type="text_excerpt", analyst_notes=f"Note {PAYLOAD}",
        ))
        f = AnalyticFinding(investigation_id=inv.id, finding=f"Finding {PAYLOAD}", confidence="Moderate",
                            methodology="Analyst", analyst_validated=False)
        f.set_evidence_ids([XSS_TOKEN])
        s.add(f)
        s.commit()
        ids = {"inv": inv.id, "doc": doc.id, "finding": f.id}
    finally:
        s.close()
    yield ids
    s = SessionLocal()
    try:
        s.query(Evidence).filter(Evidence.evidence_id == XSS_TOKEN).delete()
        s.query(AnalyticFinding).filter(AnalyticFinding.investigation_id == ids["inv"]).delete()
        s.query(Document).filter(Document.id == ids["doc"]).delete()
        s.query(Investigation).filter(Investigation.id == ids["inv"]).delete()
        s.commit()
    finally:
        s.close()


def _app(slug: str, token: str, inv=None, state=None) -> AppTest:
    at = AppTest.from_file(MAIN, default_timeout=90)
    at.query_params["nav"] = slug
    at.query_params["theme"] = "dark"
    if inv:
        at.query_params["inv"] = str(inv)
    at.session_state["auth_token"] = token
    for k, v in (state or {}).items():
        at.session_state[k] = v
    return at


def _md(at) -> str:
    return "\n".join(str(m.value) for m in at.markdown)


def _assert_ok(at):
    assert len(at.exception) == 0, " | ".join(str(e.value)[:400] for e in at.exception)


def _assert_escaped(text: str):
    assert RAW not in text, "unescaped payload rendered"
    assert ESCAPED in text, "payload not rendered (escaped) at all"


def _fake_ai_result(inv_id, synthetic=False):
    return {
        "question": "q",
        "tool_used": "search_documents",
        "retrieved_evidence": [{"evidence_id": XSS_TOKEN}],
        "unregistered_context": [{
            "reference_id": "DOC-77", "document_id": 1, "platform": "x", "author": f"a{PAYLOAD}",
            "published_at": "2026-09-20", "excerpt": f"context {PAYLOAD}", "is_synthetic": False,
        }],
        "investigation_id": inv_id,
        "context_scope": "investigation" if inv_id else "global_catalog",
        "scope_label": f"INVESTIGATION #{inv_id} scope label" if inv_id else "GLOBAL CATALOG CONTEXT",
        "contains_synthetic_data": synthetic,
        "synthesis": f"OBSERVED: claim {PAYLOAD} [{XSS_TOKEN}] and [UNSUPPORTED REFERENCE EXCLUDED].",
        "provider_name": "Mock", "service": "Mock", "model_used": "MockProvider", "model": "MockProvider",
        "latency_ms": 3.0, "runtime": "Mock/offline", "route": "Offline/Mock", "route_badge": "Offline/Mock",
        "fallback_used": False, "fallback_history": [], "success": True, "error": None,
        "citation_audit": {
            "valid_citations": [XSS_TOKEN], "invalid_citations": ["EVID-123456"],
            "unauthorized_citations": [], "invented_citations": ["EVID-123456"],
            "cross_investigation_citations": [], "was_sanitized": True,
            "uncited_observed_statements": [f"Uncited statement {PAYLOAD}"],
            "observed_fully_cited": False, "unregistered_references": ["DOC-77"],
        },
        "routing_telemetry": {"service": "Mock", "runtime": "Mock/offline", "route": "Offline/Mock", "model": "MockProvider"},
    }


# ---------------------------------------------------------------------------
# Home
# ---------------------------------------------------------------------------

def test_home_global_metrics_are_labelled_and_truthful(admin_token):
    at = _app("home", admin_token)
    at.run()
    _assert_ok(at)
    text = _md(at)
    assert "Analyst-in-the-loop OSINT workstation" in text
    assert "DB count" in text  # KPI kind labels
    assert "synthetic fixtures excluded" in text
    for forbidden in ("100% AUDIT VALIDITY", "AIR-GAPPED", "SHA-256 GROUNDED"):
        assert forbidden not in text


def test_home_escapes_case_payload_and_labels_computed_themes(admin_token, xss_case):
    at = _app("home", admin_token, inv=xss_case["inv"])
    at.run()
    _assert_ok(at)
    text = _md(at)
    _assert_escaped(text)
    assert "Integrity not checked this session" in " ".join(str(c.value) for c in at.caption)


def test_home_synthetic_case_shows_synthetic_notice(admin_token):
    at = _app("home", admin_token, inv=2)
    at.run()
    _assert_ok(at)
    assert "Synthetic case." in _md(at)


def test_home_integrity_check_reports_computed_result(admin_token):
    at = _app("home", admin_token, inv=2)
    at.run()
    at.button(key="home_btn_integrity").click().run()
    _assert_ok(at)
    text = _md(at)
    assert "COMPUTED" in text and "checked 4 of 4" in text


def test_home_entry_point_navigates_to_workspace(admin_token):
    at = _app("home", admin_token)
    at.run()
    at.button(key="home_nav_workspace").click().run()
    _assert_ok(at)
    assert at.sidebar.radio[0].value == "🔬 WORKSPACE"
    assert at.query_params.get("nav") in ("workspace", ["workspace"])


# ---------------------------------------------------------------------------
# Workspace
# ---------------------------------------------------------------------------

def test_workspace_without_case_shows_empty_state_not_global_data(admin_token):
    at = _app("workspace", admin_token)
    at.run()
    _assert_ok(at)
    text = _md(at)
    assert "No investigation selected" in text
    assert 'class="evid-chip"' not in text
    assert "AIR-GAPPED" not in text and "VERIFIED</strong>" not in text
    assert "AI PROVIDER MODE" in text  # truthful status strip


def test_workspace_in_page_case_selector_switches_scope_without_loop(admin_token):
    at = _app("workspace", admin_token)
    at.run()
    at.selectbox(key="ws_case_selector").set_value(2).run()
    _assert_ok(at)
    assert at.session_state["active_investigation_id"] == 2
    assert "Active investigation #2" in _md(at)
    # A further plain rerun must be stable (no rerun ping-pong with the sidebar scope selector).
    at.run()
    _assert_ok(at)
    assert at.session_state["active_investigation_id"] == 2


def test_workspace_scoped_analyst_cannot_open_unauthorized_case():
    token = _login_token("ui1_analyst_scoped", "ANALYST", investigations=[2])
    at = _app("workspace", token, inv=3)
    at.run()
    _assert_ok(at)
    text = _md(at)
    assert "Active investigation #3" not in text
    assert not any(str(o).startswith("#3") for o in at.selectbox(key="ws_case_selector").options)


def test_workspace_escapes_payloads_and_checks_evidence_ownership(admin_token, xss_case):
    at = _app("workspace", admin_token, inv=xss_case["inv"], state={
        "ws_canvas_mode_radio": "📑 FINDINGS",
        "selected_evidence_id": XSS_TOKEN,
        "inspector_active_mode": "EVIDENCE",
    })
    at.run()
    _assert_ok(at)
    text = _md(at)
    _assert_escaped(text)
    assert f"attached to case #{xss_case['inv']}" in text
    assert "Requires validation" in text or "REQUIRES VALIDATION" in text.upper()


def test_workspace_inspector_refuses_evidence_from_another_case(admin_token, xss_case):
    from app.database.models import Evidence
    from app.database.session import SessionLocal

    s = SessionLocal()
    try:
        other = s.query(Evidence).filter(Evidence.investigation_id == 2).first()
        other_token, other_excerpt = other.evidence_id, other.excerpt
    finally:
        s.close()
    at = _app("workspace", admin_token, inv=xss_case["inv"], state={
        "selected_evidence_id": other_token, "inspector_active_mode": "EVIDENCE",
    })
    at.run()
    _assert_ok(at)
    text = _md(at)
    assert "Outside case scope." in text
    assert other_excerpt not in text


def test_workspace_network_canvas_does_not_use_viridis(admin_token):
    at = _app("workspace", admin_token, inv=1)
    at.run()
    _assert_ok(at)
    specs = " ".join(str(getattr(c.proto, "spec", "")) for c in at.get("plotly_chart"))
    assert "Viridis" not in specs


def test_workspace_validate_disabled_for_analyst(xss_case):
    token = _login_token("ui1_analyst", "ANALYST", investigations=[xss_case["inv"]])
    at = _app("workspace", token, inv=xss_case["inv"], state={"ws_canvas_mode_radio": "📑 FINDINGS"})
    at.run()
    _assert_ok(at)
    btn = at.button(key=f"ws_val_f_{xss_case['finding']}")
    assert btn.disabled is True


def test_workspace_validate_passes_ui_user(admin_token, xss_case):
    calls = {}

    def spy(session, investigation_id, finding_id, user=None, **kw):
        calls.update(inv=investigation_id, finding=finding_id, user=user)
        return None, False, "spy: not applied"

    at = _app("workspace", admin_token, inv=xss_case["inv"], state={"ws_canvas_mode_radio": "📑 FINDINGS"})
    at.run()
    with patch("app.investigations.workflow.approve_and_validate_finding", side_effect=spy):
        at.button(key=f"ws_val_f_{xss_case['finding']}").click().run()
    _assert_ok(at)
    assert calls["inv"] == xss_case["inv"] and calls["finding"] == xss_case["finding"]
    assert getattr(calls["user"], "username", None) == "ui1_admin"


def test_workspace_ai_tab_uses_returned_audit_and_escapes(admin_token, xss_case):
    captured = {}

    def fake_answer(self, user_question, investigation_id=None, **kw):
        captured.update(q=user_question, inv=investigation_id, user=kw.get("user"))
        return _fake_ai_result(investigation_id)

    at = _app("workspace", admin_token, inv=xss_case["inv"])
    at.run()
    with patch("app.ai.analyst_agent.AnalystAgent.answer_question", fake_answer), \
            patch("app.evidence.citations.validate_citations", side_effect=AssertionError("UI must not re-validate")):
        at.text_input(key="ws_ai_query_input").input("What is established?")
        at.button(key="ws_btn_ai_submit").click().run()
    _assert_ok(at)
    assert captured["inv"] == xss_case["inv"]
    assert getattr(captured["user"], "username", None) == "ui1_admin"
    text = _md(at)
    _assert_escaped(text)
    assert "AI-generated · not validated" in text
    assert "Excluded citations" in text and "EVID-123456" in text
    assert "Observed statements without a valid citation" in text
    assert "unregistered context — not evidence" in text

    # Save -> draft finding that REQUIRES VALIDATION (real service call on the XSS case).
    at.button(key="ws_btn_save_synth").click().run()
    _assert_ok(at)
    assert any("REQUIRES VALIDATION" in str(s.value) for s in at.success)


# ---------------------------------------------------------------------------
# AI Analyst
# ---------------------------------------------------------------------------

def test_ai_analyst_passes_user_and_case_and_renders_audit(admin_token, xss_case):
    captured = {}

    def fake_answer(self, user_question, investigation_id=None, **kw):
        captured.update(inv=investigation_id, user=kw.get("user"))
        return _fake_ai_result(investigation_id, synthetic=True)

    at = _app("ai_analyst", admin_token, inv=xss_case["inv"])
    at.run()
    with patch("app.ai.analyst_agent.AnalystAgent.answer_question", fake_answer):
        at.chat_input[0].set_value("What is established?").run()
    _assert_ok(at)
    assert captured["inv"] == xss_case["inv"]
    assert getattr(captured["user"], "username", None) == "ui1_admin"
    text = _md(at)
    _assert_escaped(text)
    assert "AI-generated · not validated" in text
    assert f"INVESTIGATION #{xss_case['inv']} scope label" in text
    assert "Synthetic data." in text
    assert "Excluded citations" in text
    assert "HUMAN VALIDATED" not in text


def test_ai_analyst_global_scope_passes_no_investigation(admin_token):
    captured = {}

    def fake_answer(self, user_question, investigation_id=None, **kw):
        captured.update(inv=investigation_id, user=kw.get("user"))
        return _fake_ai_result(None)

    at = _app("ai_analyst", admin_token)
    at.run()
    with patch("app.ai.analyst_agent.AnalystAgent.answer_question", fake_answer):
        at.chat_input[0].set_value("Anything new?").run()
    _assert_ok(at)
    assert captured["inv"] is None and captured["user"] is not None
    assert not [b for b in at.button if (b.key or "").startswith("save_finding_btn_")]


def test_ai_analyst_handles_access_denied(admin_token, xss_case):
    from app.investigations.access import InvestigationAccessDenied

    def deny(self, *a, **kw):
        raise InvestigationAccessDenied("Access denied: test")

    at = _app("ai_analyst", admin_token, inv=xss_case["inv"])
    at.run()
    with patch("app.ai.analyst_agent.AnalystAgent.answer_question", deny):
        at.chat_input[0].set_value("q").run()
    _assert_ok(at)
    assert any("Access denied" in str(e.value) for e in at.error)


def test_ai_analyst_provider_failure_is_graceful(admin_token):
    def boom(self, *a, **kw):
        raise RuntimeError("provider exploded")

    at = _app("ai_analyst", admin_token)
    at.run()
    with patch("app.ai.analyst_agent.AnalystAgent.answer_question", boom):
        at.chat_input[0].set_value("q").run()
    _assert_ok(at)
    assert "AI request failed." in _md(at)


def test_ai_analyst_real_mock_provider_roundtrip(admin_token):
    """End-to-end with the default offline MockProvider on synthetic case #2."""
    at = _app("ai_analyst", admin_token, inv=2)
    at.run()
    at.chat_input[0].set_value("What does the attached evidence establish?").run()
    _assert_ok(at)
    text = _md(at)
    assert "AI-generated · not validated" in text
    assert "INVESTIGATION #2" in text


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def test_describe_sample_warns_on_small_historical_backfilled():
    from app.ui.home_widgets import describe_sample

    now = datetime(2026, 10, 10, 12, 0)
    pub = datetime(2026, 1, 1, 0, 0)
    rows = [(i, "t", "p", "a", (pub + timedelta(hours=i)).isoformat(), (pub + timedelta(days=60)).isoformat()) for i in range(5)]
    info = describe_sample(rows, scope_total=5, now=now)
    joined = " ".join(info["warnings"])
    assert info["n"] == 5
    assert "Small sample" in joined
    assert "Historical sample" in joined
    assert "Backfilled collection" in joined


def test_describe_sample_quiet_for_recent_adequate_sample():
    from app.ui.home_widgets import describe_sample

    now = datetime(2026, 10, 10, 12, 0)
    rows = [(i, "t", "p", "a", (now - timedelta(hours=i)).isoformat(), (now - timedelta(hours=i) + timedelta(minutes=5)).isoformat()) for i in range(40)]
    assert describe_sample(rows, now=now)["warnings"] == []


def test_system_status_reflects_settings_not_hardcoded():
    from types import SimpleNamespace

    from app.auth.models import Role
    from app.ui.home_widgets import system_status

    st_ = system_status(SimpleNamespace(username="alice", role=Role.ANALYST))
    assert st_["user"] == "alice"
    assert "analyst" in st_["role"].lower()
    assert "Mock" in st_["provider_mode"] or "specific" in st_["provider_mode"] or "→" in st_["provider_mode"]
    assert "VERIFIED" not in " ".join(st_.values())


def test_scoped_ai_answer_keeps_its_scope_in_the_message_and_the_badge():
    """Regression (found in a browser screenshot): a case-scoped answer was labelled 'global scope'."""
    from app.ui.components import render_ai_output_html
    from app.ui.workspace_widgets import ai_result_to_message

    res = {"synthesis": "ok [EVID-000001]", "citation_audit": {"valid_citations": ["EVID-000001"], "investigation_id": 7}}
    msg = ai_result_to_message(res, "q", "case:7")
    assert msg["audit"]["investigation_id"] == 7
    html = render_ai_output_html(msg["synthesis"], citations=["EVID-000001"], audit=msg["audit"])
    assert "checked against case evidence" in html and "global scope" not in html

    unscoped = ai_result_to_message({"synthesis": "ok [EVID-000001]", "citation_audit": {"valid_citations": ["EVID-000001"], "investigation_id": None}}, "q", "global")
    html2 = render_ai_output_html(unscoped["synthesis"], citations=["EVID-000001"], audit=unscoped["audit"])
    assert "global scope" in html2
