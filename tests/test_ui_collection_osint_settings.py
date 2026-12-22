"""
UI-3 tests: Collection, OSINT tools, Settings, login gate.

Safety: no test performs real collection or network access. Collection services are patched
on their classes (AppTest runs the script in-process), archive writes are patched, and model
discovery / connection tests are never clicked.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from streamlit.testing.v1 import AppTest

from app.core.config import settings
from app.collection.orchestrator import SystemContext

BASE_DIR = Path(__file__).resolve().parent.parent
MAIN = str(BASE_DIR / "app" / "main.py")

XSS = '<script>alert("ui3")</script><img src=x onerror=alert(2)>'


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _token(username: str, role: str, investigations=None, display_name=None) -> str:
    from app.auth.models import Role, User
    from app.auth.streamlit_auth import get_auth_service

    svc = get_auth_service()
    kwargs: Dict[str, Any] = dict(
        username=username, role=Role(role), password_hash="x", is_active=True,
        authorized_investigation_ids=investigations,
    )
    if display_name is not None:
        kwargs["display_name"] = display_name
    user = User(**kwargs)
    svc.provider._users[username] = user  # test-only registration
    return svc.create_session(user).token


def _run(slug: str, token: str | None, inv: int | None = None) -> AppTest:
    at = AppTest.from_file(MAIN, default_timeout=120)
    at.query_params["nav"] = slug
    at.query_params["theme"] = "dark"
    if inv:
        at.query_params["inv"] = str(inv)
    if token:
        at.session_state["auth_token"] = token
    at.run()
    assert len(at.exception) == 0, " | ".join(str(e.value)[:300] for e in at.exception)
    return at


def _dump(at: AppTest) -> str:
    """Every proto in the rendered tree (main + sidebar), as text."""
    out: List[str] = []

    def walk(node):
        proto = getattr(node, "proto", None)
        if proto is not None:
            out.append(str(proto))
        for child in getattr(node, "children", {}).values():
            walk(child)

    walk(at._tree)
    return "\n".join(out)


def _html_markdown(at: AppTest) -> List[str]:
    return [m.value for m in at.markdown if getattr(m, "allow_html", False)]


def _fake_run(run_id="RUN-UI3-FAKE", status="PARTIAL_SUCCESS"):
    meta = {
        "initiated_by": "ui3", "max_new_documents": 10, "limit_reached": True,
        "records_unprocessed_due_to_limit": 2, "records_rejected": 0,
        "records_ingested_new_full_text": 8, "records_ingested_new_snippet_only": 2,
        "source_requests_attempted": 1, "successful_retrievals": 1, "failed_retrievals": 0,
    }
    return SimpleNamespace(
        run_id=run_id, status=status, items_discovered=13, items_new=10, items_duplicate=1,
        items_failed=0, items_updated=0, duration_seconds=0.1, get_audit_metadata=lambda: meta,
    )


@pytest.fixture(scope="module")
def admin_token():
    return _token("ui3_admin", "ADMIN")


@pytest.fixture
def db():
    from app.database.session import SessionLocal

    s = SessionLocal()
    yield s
    s.close()


@pytest.fixture
def jobs(db):
    """Three jobs: case 2, case 3 and global; removed afterwards."""
    from app.database.models import CollectionJob

    created = []
    for inv, name in ((2, "ui3 job case2"), (3, "ui3 job case3"), (None, "ui3 job global")):
        j = CollectionJob(name=name, investigation_id=inv, schedule="manual", enabled=False)
        j.set_queries([XSS if inv == 2 else "harmless query"])
        j.set_providers(["google_news"])
        db.add(j)
        created.append(j)
    db.commit()
    ids = {inv: j.id for inv, j in zip((2, 3, None), created)}
    yield ids
    for j in created:
        db.delete(db.get(CollectionJob, j.id))
    db.commit()


@pytest.fixture
def watchlist(db):
    from app.watchlists.service import WatchlistService

    wl = WatchlistService(db).create_watchlist(name="ui3 watchlist", investigation_id=2, queries=["cable"], providers=["google_news"], system_context=SystemContext("test-setup"))
    yield wl.id
    WatchlistService(db).delete_watchlist(wl.id, system_context=SystemContext("test-setup"))


# ---------------------------------------------------------------------------
# Collection: buttons call services with the user
# ---------------------------------------------------------------------------

def test_run_job_button_passes_authenticated_user(monkeypatch, admin_token, jobs):
    from app.collection.orchestrator import CollectionOrchestrator

    calls = []

    def fake_run_job(self, job_id, user=None, system_context=None):
        calls.append({"job_id": job_id, "user": user, "system_context": system_context})
        return _fake_run()

    monkeypatch.setattr(CollectionOrchestrator, "run_job", fake_run_job)
    monkeypatch.setattr(CollectionOrchestrator, "execute_collection", lambda *a, **k: pytest.fail("no live collection"))
    at = _run("collection", admin_token)
    at.button(key=f"btn_run_job_{jobs[2]}").click().run()
    assert len(at.exception) == 0
    assert len(calls) == 1
    assert calls[0]["job_id"] == jobs[2]
    assert getattr(calls[0]["user"], "username", None) == "ui3_admin"
    assert calls[0]["system_context"] is None
    text = _dump(at)
    assert "RUN-UI3-FAKE" in text and "PARTIAL_SUCCESS" in text  # flash + reconciliation rendered


def test_run_watchlist_button_passes_authenticated_user(monkeypatch, admin_token, watchlist):
    from app.watchlists.service import WatchlistService

    calls = []

    def fake_run_watchlist(self, watchlist_id, user=None, system_context=None, max_new_documents=None):
        calls.append({"id": watchlist_id, "user": user, "ctx": system_context})
        return _fake_run("WLRUN-UI3-FAKE", "SUCCESS")

    monkeypatch.setattr(WatchlistService, "run_watchlist", fake_run_watchlist)
    at = _run("collection", admin_token)
    at.button(key=f"btn_run_wl_{watchlist}").click().run()
    assert len(at.exception) == 0
    assert calls and calls[0]["id"] == watchlist
    assert getattr(calls[0]["user"], "username", None) == "ui3_admin"


def test_scoped_analyst_sees_only_authorized_and_global_items(admin_token, jobs, watchlist):
    token = _token("ui3_scoped", "ANALYST", investigations=[2])
    at = _run("collection", token)
    buttons = {b.key: b for b in at.button}
    assert f"btn_run_job_{jobs[3]}" not in buttons, "case-3 job must be hidden from a case-2 analyst"
    assert f"btn_run_job_{jobs[2]}" in buttons and not buttons[f"btn_run_job_{jobs[2]}"].disabled
    assert f"btn_run_job_{jobs[None]}" in buttons and buttons[f"btn_run_job_{jobs[None]}"].disabled  # global read-only
    assert f"btn_run_wl_{watchlist}" in buttons
    assert "Case-scoped analyst" in _dump(at)


def test_scoped_analyst_cannot_delete_or_schedule_foreign_watchlist(db, admin_token):
    from app.watchlists.service import WatchlistService

    wl = WatchlistService(db).create_watchlist(name="ui3 case3 wl", investigation_id=3, queries=["x"], system_context=SystemContext("test-setup"))
    try:
        token = _token("ui3_scoped2", "ANALYST", investigations=[2])
        at = _run("collection", token)
        keys = {b.key for b in at.button}
        assert f"btn_delete_wl_{wl.id}" not in keys and f"btn_toggle_wl_sched_{wl.id}" not in keys
    finally:
        WatchlistService(db).delete_watchlist(wl.id, system_context=SystemContext("test-setup"))


def test_kill_switch_disables_runs(monkeypatch, admin_token, jobs):
    monkeypatch.setattr(settings, "COLLECTION_KILL_SWITCH", True)
    at = _run("collection", admin_token)
    assert at.button(key=f"btn_run_job_{jobs[2]}").disabled
    assert at.button(key="btn_ondemand_collect").disabled
    assert "KILL SWITCH ENGAGED" in _dump(at)


def test_job_query_xss_payload_is_escaped(admin_token, jobs):
    at = _run("collection", admin_token)
    html_blocks = _html_markdown(at)
    assert not any(XSS in h for h in html_blocks), "raw payload reached unsafe_allow_html markdown"
    assert not any("<script>" in h for h in html_blocks)
    assert any("&lt;script&gt;" in h for h in html_blocks)


# ---------------------------------------------------------------------------
# Collection: on-demand form
# ---------------------------------------------------------------------------

def test_on_demand_limit_capped_at_ten_and_requires_confirmation(admin_token):
    at = _run("collection", admin_token)
    ni = at.number_input(key="input_ondemand_max_new_docs")
    assert ni.max == 10 and 1 <= ni.value <= 10 and ni.min == 1
    assert at.button(key="btn_ondemand_collect").disabled  # no scope, no query, no confirmation
    labels = [c.label for c in at.checkbox]
    assert "I understand this performs live public-source collection" in labels


def test_on_demand_calls_service_with_user_scope_and_cap(monkeypatch, admin_token):
    from app.collection.orchestrator import CollectionOrchestrator

    calls = []

    def fake_execute(self, queries, provider_keys, job_id=None, investigation_id=None, parameters=None,
                     user=None, system_context=None, initiated_by=None, max_new_documents=None):
        calls.append(dict(queries=queries, providers=provider_keys, inv=investigation_id, user=user,
                          ctx=system_context, cap=max_new_documents))
        return _fake_run("RUN-UI3-ONDEMAND", "SUCCESS")

    monkeypatch.setattr(CollectionOrchestrator, "execute_collection", fake_execute)
    at = _run("collection", admin_token)
    at.selectbox(key="sb_ondemand_scope").set_value(2)
    at.text_input(key="input_ondemand_query").input("baltic cable")
    at.checkbox(key="chk_ondemand_confirm_0").check()
    at.run()
    btn = at.button(key="btn_ondemand_collect")
    assert not btn.disabled
    btn.click().run()
    assert len(at.exception) == 0
    assert len(calls) == 1
    c = calls[0]
    assert c["inv"] == 2 and c["queries"] == ["baltic cable"] and c["providers"] == ["google_news"]
    assert getattr(c["user"], "username", None) == "ui3_admin" and c["ctx"] is None
    assert isinstance(c["cap"], int) and 1 <= c["cap"] <= 10
    # confirmation must be given again for the next run
    assert "chk_ondemand_confirm_1" in {cb.key for cb in at.checkbox}


def test_on_demand_kill_switch_error_is_explained(monkeypatch, admin_token):
    from app.collection.orchestrator import CollectionKillSwitchEngagedError, CollectionOrchestrator

    def boom(self, *a, **k):
        raise CollectionKillSwitchEngagedError("engaged")

    monkeypatch.setattr(CollectionOrchestrator, "execute_collection", boom)
    at = _run("collection", admin_token)
    at.selectbox(key="sb_ondemand_scope").set_value(2)
    at.text_input(key="input_ondemand_query").input("x")
    at.checkbox(key="chk_ondemand_confirm_0").check()
    at.run()
    at.button(key="btn_ondemand_collect").click().run()
    assert len(at.exception) == 0
    assert "Kill switch engaged." in _dump(at)


def test_describe_collection_error_mapping():
    from app.collection.orchestrator import CollectionKillSwitchEngagedError, InvalidCollectionLimitError
    from app.collection.security import UnauthorizedCollectionError
    from app.ui.collection_widgets import describe_collection_error

    assert describe_collection_error(CollectionKillSwitchEngagedError("x"))[0] == "danger"
    assert describe_collection_error(UnauthorizedCollectionError("nope"))[1] == "Not authorized."
    kind, title, msg = describe_collection_error(InvalidCollectionLimitError("too many"))
    assert kind == "warning" and "1-10" in msg


def test_access_policy_semantics():
    from app.auth.models import Role, User
    from app.ui.collection_widgets import build_access_policy

    scoped = User(username="p_scoped", role=Role.ANALYST, password_hash="x", is_active=True, authorized_investigation_ids=[2])
    admin = User(username="p_admin", role=Role.ADMIN, password_hash="x", is_active=True)
    inactive = User(username="p_off", role=Role.ADMIN, password_hash="x", is_active=False)
    p = build_access_policy(None, scoped)
    assert p.mode == "scoped_analyst"
    assert p.can_view(None) and p.can_view(2) and not p.can_view(3)
    assert p.can_act(2) and not p.can_act(3) and not p.can_act(None)
    a = build_access_policy(None, admin)
    assert a.can_act(None) and a.can_act(3)
    off = build_access_policy(None, inactive)
    assert not off.can_act(None) and not off.can_act(2)


def test_outcome_breakdown_and_figure_use_reconciled_metrics():
    from app.collection.metrics import reconcile_collection_run_metrics
    from app.ui.collection_widgets import build_outcome_figure, outcome_breakdown
    from app.ui.theme import categorical_colors

    run = {
        "run_id": "R1", "status": "PARTIAL_SUCCESS", "items_discovered": 15, "items_new": 10, "items_duplicate": 2,
        "audit_metadata": {"records_unprocessed_due_to_limit": 2, "records_rejected": 0, "max_new_documents": 10,
                           "limit_reached": True, "records_ingested_new_full_text": 7, "records_ingested_new_snippet_only": 3},
    }
    m = reconcile_collection_run_metrics(run)
    bd = {k: c for k, _l, c, _e in outcome_breakdown(m)}
    assert bd["new_full_text_documents"] == 7 and bd["new_snippet_only_documents"] == 3
    assert bd["unaccounted"] == 1 and not m["identity_holds"]  # 15 discovered, 14 accounted
    fig = build_outcome_figure([("R1", m)], "dark")
    assert fig.layout.barmode == "stack"
    palette = set(categorical_colors("dark"))
    assert all(tr.marker.color in palette for tr in fig.data)


# ---------------------------------------------------------------------------
# Settings: secrets never reach the browser
# ---------------------------------------------------------------------------

FAKE_KEYS = {
    "GEMINI_API_KEY": "gm-FAKE-SECRET-ui3-1111",
    "OPENROUTER_API_KEY": "or-FAKE-SECRET-ui3-2222",
    "OLLAMA_CLOUD_API_KEY": "ol-FAKE-SECRET-ui3-3333",
    "OPENAI_COMPAT_API_KEY": "oc-FAKE-SECRET-ui3-4444",
    "NVIDIA_API_KEY": "nv-FAKE-SECRET-ui3-5555",
}


@pytest.fixture
def fake_keys(monkeypatch):
    from app.ai.gateway import reload_ai_gateway

    for k, v in FAKE_KEYS.items():
        monkeypatch.setattr(settings, k, v)
    yield FAKE_KEYS
    monkeypatch.undo()
    reload_ai_gateway()


def test_settings_page_never_renders_api_keys(fake_keys, admin_token):
    at = _run("settings", admin_token)
    rendered = _dump(at)
    for secret in fake_keys.values():
        assert secret not in rendered
        assert secret[-4:] + '"' not in rendered  # not even a last-4 hint in a value
    for ti in at.text_input:
        assert ti.value not in fake_keys.values()
    key_inputs = [ti for ti in at.text_input if "API key" in (ti.label or "")]
    assert len(key_inputs) == 5 and all(ti.value == "" for ti in key_inputs)
    assert "configured" in rendered


def test_settings_apply_keeps_keys_when_blank_and_never_echoes_new_key(fake_keys, admin_token):
    at = _run("settings", admin_token)
    at.button(key="btn_apply_ai_cfg").click().run()
    assert len(at.exception) == 0
    assert settings.GEMINI_API_KEY == fake_keys["GEMINI_API_KEY"]  # blank input keeps configured key
    new_secret = "gm-NEW-SECRET-ui3-9999"
    at.text_input(key="cfg_gem_key_1").input(new_secret)
    at.run()
    at.button(key="btn_apply_ai_cfg").click().run()
    assert len(at.exception) == 0
    assert settings.GEMINI_API_KEY == new_secret
    assert new_secret not in _dump(at)
    assert all(ti.value == "" for ti in at.text_input if "API key" in (ti.label or ""))  # inputs reset


def test_settings_defence_in_depth_denies_non_admin():
    from app.auth.models import Role, User

    def script():
        from app.database.session import SessionLocal
        from app.ui.settings_view import render_settings_view

        render_settings_view(SessionLocal())

    at = AppTest.from_function(script, default_timeout=60)
    at.session_state["_ui_current_user"] = User(username="ui3_an", role=Role.ANALYST, password_hash="x", is_active=True)
    at.run()
    assert len(at.exception) == 0
    assert "Access denied." in _dump(at)
    assert len(at.text_input) == 0 and len(at.button) == 0


def test_settings_url_and_key_helpers():
    from app.ui.settings_view import contrast_rows, key_status, redact, resolve_new_key, validate_base_url
    from app.ui import tokens as T

    assert validate_base_url("https://api.example.com/v1")[0]
    assert validate_base_url("http://127.0.0.1:11434/v1")[0]
    assert validate_base_url("http://localhost:8000")[0]
    assert not validate_base_url("http://evil.example.com/v1")[0]
    assert not validate_base_url("https://user:pw@example.com")[0]
    assert not validate_base_url("javascript:alert(1)")[0]
    assert key_status("abc") == "configured" and key_status("") == "not configured"
    assert resolve_new_key("old", "", False) == ("old", "unchanged")
    assert resolve_new_key("old", " new ", False) == ("new", "replaced")
    assert resolve_new_key("old", "new", True) == ("", "cleared")
    assert "sk-12345678" not in redact("bearer sk-12345678 failed", ["sk-12345678"])
    rows = contrast_rows("dark")
    assert rows and all(abs(r["Ratio"] - round(T.contrast_ratio(r["FG"], r["BG"]), 2)) < 1e-9 for r in rows)


# ---------------------------------------------------------------------------
# OSINT tools
# ---------------------------------------------------------------------------

def test_upload_uses_anonymous_tempfile_and_deletes_it(monkeypatch):
    import app.ui.osint_view as ov

    seen = {}

    def fake_extract(path):
        p = Path(path)
        seen["path"] = p
        seen["existed"] = p.exists()
        return {"filename": p.name, "size_bytes": p.stat().st_size, "created_timestamp": "x", "modified_timestamp": "y"}

    monkeypatch.setattr(ov, "extract_file_metadata", fake_extract)
    meta = ov.analyze_uploaded_file("../../../../etc/cron.d/evil.txt", b"hello")
    p = seen["path"]
    assert seen["existed"] and not p.exists(), "temp file must be deleted after analysis"
    assert p.parent.resolve() == Path(tempfile.gettempdir()).resolve()
    assert "evil" not in p.name and ".." not in str(p) and p.suffix == ".txt"
    assert meta["filename"] == "evil.txt" and "created_timestamp" not in meta


def test_upload_rejects_bad_suffix_and_oversize(monkeypatch):
    import app.ui.osint_view as ov

    monkeypatch.setattr(ov, "extract_file_metadata", lambda p: pytest.fail("must not analyse rejected uploads"))
    with pytest.raises(ov.UploadRejected):
        ov.analyze_uploaded_file("shell.php", b"<?php")
    with pytest.raises(ov.UploadRejected):
        ov.analyze_uploaded_file("image.png/../x.sh", b"#!")
    with pytest.raises(ov.UploadRejected):
        ov.analyze_uploaded_file("big.txt", b"x" * (ov.MAX_UPLOAD_BYTES + 1))
    with pytest.raises(ov.UploadRejected):
        ov.analyze_uploaded_file("empty.txt", b"")


def test_osint_geolocation_renders_themed_map(admin_token):
    at = _run("osint", admin_token)
    at.button(key="btn_osint_geo").click().run()
    assert len(at.exception) == 0
    assert at.get("plotly_chart"), "candidate map must be a themed Plotly chart"
    assert "Heuristic · unverified." in _dump(at)


def test_osint_archive_writes_only_via_archive_module(monkeypatch, admin_token):
    import app.ui.osint_view as ov

    calls = []

    def fake_snapshot(url, content, source_name, external_archive_url=None):
        calls.append((url, content, source_name))
        return {"snapshot_id": "SNAP-UI3", "content_hash": "0" * 64}

    monkeypatch.setattr(ov, "create_archive_snapshot", fake_snapshot)
    at = _run("osint", admin_token)
    at.text_input(key="osint_snap_url").input("javascript:alert(1)")
    at.text_area(key="osint_snap_text").input("body")
    next(b for b in at.button if b.label == "Write local snapshot").click().run()
    assert not calls
    at.text_input(key="osint_snap_url").input("https://example.org/a")
    next(b for b in at.button if b.label == "Write local snapshot").click().run()
    assert calls == [("https://example.org/a", "body", "Unspecified source")]


# ---------------------------------------------------------------------------
# Login gate & sidebar
# ---------------------------------------------------------------------------

def test_login_gate_is_truthful_and_keeps_authenticate_button():
    at = AppTest.from_file(MAIN, default_timeout=60)
    at.run()
    assert len(at.exception) == 0
    labels = [b.label for b in at.button]
    assert any("Authenticate" in (lbl or "") for lbl in labels)
    text = _dump(at)
    assert "Multi-factor" not in text
    assert "rate-limited" in text
    assert "Public-source &amp; synthetic data only" in text or "Public-source & synthetic data only" in text
    assert len(at.sidebar.radio) == 0


def test_sidebar_user_controls_escape_display_name():
    token = _token("ui3_xss_user", "ANALYST", investigations=[2], display_name=XSS)
    at = _run("osint", token)
    sidebar_html = " ".join(m.value for m in at.sidebar.markdown)
    assert XSS not in sidebar_html and "<script>" not in sidebar_html
    assert "&lt;script&gt;" in sidebar_html
    assert "ANALYST" in sidebar_html and "1 authorized investigation(s)" in sidebar_html
