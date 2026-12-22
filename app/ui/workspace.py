"""
Investigation Workspace — the case-centred, three-panel analyst workstation.

Layout: conspicuous case banner · left evidence dossier · centre analytical canvas (network,
propagation, geospatial, findings) · right inspector + case-scoped AI · truthful status strip.

Everything is scoped to the *authorized* active investigation (``get_active_investigation``).
Without one, the page shows an empty state with a selector — never global data.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import streamlit as st
from sqlalchemy.orm import Session

from app.ai.analyst_agent import AnalystAgent
from app.database.models import AnalyticFinding, Evidence, Investigation
from app.investigations.access import (
    InvestigationAccessDenied,
    accessible_investigation_ids,
    can_view_investigation,
)
from app.investigations.scoping import get_investigation_document_ids, is_synthetic_investigation
from app.investigations.workflow import (
    attach_evidence_to_investigation,
    detach_evidence_from_investigation,
    save_synthesis_as_finding,
    search_available_evidence,
)
from app.investigations.workspace_state import (
    init_workspace_state,
    set_active_analysis_canvas,
    set_selected_evidence,
    switch_active_investigation,
)
from app.ui import home_widgets as hw
from app.ui import workspace_widgets as ww
from app.ui.components import (
    esc,
    render_callout,
    render_empty_state,
    render_investigation_banner,
    render_workspace_header,
    status_badge_html,
)
from app.ui.context import accessible_investigations, auth_disabled, get_active_investigation, get_ui_user

CANVAS_MODES = ["🕸️ NETWORK", "🌊 PROPAGATION", "🗺️ GEOSPATIAL", "📑 FINDINGS"]
DOSSIER_PAGE = 25
AI_HISTORY_KEY = "ws_ai_chat_history"


def render_multi_panel_workspace(session: Session):
    """Render the integrated multi-panel investigation workstation."""
    init_workspace_state(st.session_state)
    user = get_ui_user()

    render_workspace_header(
        title="Investigation Workspace",
        subtitle="Evidence dossier · analytical canvas · inspector & case-scoped AI — one authorized case at a time",
        badge="OSINT",
        eyebrow="Case workstation",
    )

    invs = accessible_investigations(session)
    active_inv = get_active_investigation(session)
    _render_case_selector(session, invs, active_inv, user)

    if active_inv is None:
        render_empty_state(
            "No investigation selected",
            "The workspace only shows data for an active investigation you are authorized for. "
            "Pick one in the selector above or in the sidebar's 'Investigation context'."
            if invs else
            "You have no authorized investigations. Ask an administrator for access, or create a case if your role allows it.",
            "🔬",
        )
        st.markdown(hw.system_status_html(hw.system_status(user)), unsafe_allow_html=True)
        return

    evidence = ww.load_case_evidence(session, active_inv.id)
    findings = ww.load_case_findings(session, active_inv.id)
    doc_records = ww.evidence_doc_records(evidence)
    case_doc_ids = [r["id"] for r in doc_records]

    _render_case_banner(session, active_inv, evidence, findings, doc_records, user)

    flash = st.session_state.pop("ws_flash", None)
    if flash:
        st.success(flash)

    p_left, p_center, p_right = st.columns([3.2, 5.4, 3.8], gap="medium")
    with p_left:
        _render_dossier(session, active_inv, evidence)
    with p_center:
        canvas = _render_canvas(session, active_inv, doc_records, findings, user)
    with p_right:
        tab_inspect, tab_ai = st.tabs(["🔍 INSPECTOR", "🤖 CASE AI"])
        with tab_inspect:
            ww.render_inspector(session, active_inv, case_doc_ids, findings)
        with tab_ai:
            _render_ai_tab(session, active_inv, user)

    st.markdown(
        hw.system_status_html(
            hw.system_status(user),
            extra=[("CASE", f"#{active_inv.id}"), ("CANVAS", canvas.split(" ", 1)[-1])],
        ),
        unsafe_allow_html=True,
    )


# =============================================================================
# Case selection & banner
# =============================================================================

def _on_case_change():
    new_id = st.session_state.get("ws_case_selector")
    switch_active_investigation(st.session_state, new_id)
    if new_id:
        st.query_params["inv"] = str(new_id)
    elif "inv" in st.query_params:
        del st.query_params["inv"]


def _can_create_case(session: Session, user: Any) -> bool:
    if user is None:
        return auth_disabled()
    # Only accounts with unscoped access can see a newly created case afterwards.
    return accessible_investigation_ids(session, user) is None


def _render_case_selector(session: Session, invs: Sequence[Investigation], active_inv: Optional[Investigation], user: Any):
    labels = {i.id: f"#{i.id} · {i.title[:70]} [{i.status}]" for i in invs}
    current = active_inv.id if active_inv is not None else None
    if st.session_state.get("ws_case_selector") != current:
        st.session_state["ws_case_selector"] = current

    c_sel, c_new = st.columns([8, 2])
    with c_sel:
        st.selectbox(
            "Active investigation",
            [None] + [i.id for i in invs],
            key="ws_case_selector",
            format_func=lambda v: "— Select an authorized investigation —" if v is None else labels.get(v, f"#{v}"),
            on_change=_on_case_change,
            label_visibility="collapsed",
        )
    with c_new:
        can_create = _can_create_case(session, user)
        with st.popover("+ New case", use_container_width=True, disabled=not can_create,
                        help=None if can_create else "Your account is scoped to specific investigations; ask an administrator to create and assign a case."):
            title = st.text_input("Title", key="ws_new_title")
            question = st.text_area("Research question", key="ws_new_q")
            if st.button("Create case", type="primary", use_container_width=True, key="ws_btn_create_case"):
                if not (title.strip() and question.strip()):
                    st.warning("Title and research question are both required.")
                else:
                    from app.investigations.workflow import create_investigation

                    created, ok, msg = create_investigation(session, title, question, user=user)
                    if not ok or created is None:
                        st.error(msg)
                        return
                    switch_active_investigation(st.session_state, created.id)
                    st.query_params["inv"] = str(created.id)
                    st.rerun()


def _render_case_banner(session, active_inv, evidence, findings, doc_records, user):
    validated = sum(1 for f in findings if f.analyst_validated)
    render_investigation_banner(active_inv, len(evidence), len(findings), validated)

    scope_ids = get_investigation_document_ids(session, active_inv.id)
    ev_doc_ids = {r["id"] for r in doc_records}
    dates = [r["published_at"] for r in doc_records if r.get("published_at")]
    window = f"{min(dates):%Y-%m-%d} → {max(dates):%Y-%m-%d} UTC" if dates else "no dated evidence"
    sources = {
        (ev.document.source.name if ev.document is not None and ev.document.source is not None else (ev.document.platform if ev.document is not None else "no document"))
        for ev in evidence
    }
    who = getattr(user, "username", None) or ("local analyst" if user is None else "unknown")
    cells = [
        ("PUBLISHED (EVIDENCE)", window),
        ("DOCS IN SCOPE", f"{len(scope_ids)}"),
        ("CONTEXT-ONLY DOCS", f"{len(scope_ids - ev_doc_ids)}"),
        ("SOURCES", f"{len(sources)}"),
        ("ACCESS", f"authorized · {who}"),
    ]
    ww.md(
        '<div class="telemetry-box" style="display:flex; flex-wrap:wrap; gap:4px 18px; margin:-6px 0 12px 0;">'
        + "".join(f'<span>{esc(k)} <strong style="color: var(--text-secondary);">{esc(v)}</strong></span>' for k, v in cells)
        + "</div>"
    )
    if is_synthetic_investigation(active_inv):
        render_callout(
            "Synthetic test fixture: evidence, graphs and AI output below describe generated data, not real events.",
            kind="synthetic", title="Synthetic case.",
        )


# =============================================================================
# Left panel — evidence dossier
# =============================================================================

def _render_dossier(session: Session, active_inv: Investigation, evidence: List[Evidence]):
    ww.panel_title(f"📁 Evidence dossier · {len(evidence)}", "attached · citable")
    term = st.text_input(
        "Filter evidence", placeholder="EVID, author or keyword…", key="ws_dossier_filter", label_visibility="collapsed"
    ).strip().lower()

    with st.popover("📎 Attach catalog evidence", use_container_width=True):
        st.caption("Unattached evidence from the global catalog (not part of any investigation).")
        q = st.text_input("Search", key="ws_attach_search", label_visibility="collapsed", placeholder="Search unattached EVID…")
        candidates = search_available_evidence(session, active_inv.id, search_term=q, limit=10, user=get_ui_user(), system_context=(get_ui_user() is None and auth_disabled()))
        if not candidates:
            st.info("No unattached evidence records match.")
        for c in candidates:
            ww.md(
                f'<div style="font-size:0.78rem; margin-top:4px;"><span class="evid-chip">{esc(c.evidence_id)}</span> '
                f'<span style="color: var(--text-muted);">{esc((c.excerpt or "")[:90])}…</span></div>'
            )
            if st.button("Attach", key=f"ws_attach_{c.evidence_id}", use_container_width=True):
                _, ok, msg = attach_evidence_to_investigation(session, active_inv.id, c.evidence_id, user=get_ui_user())
                if ok:
                    st.session_state["ws_flash"] = msg
                    st.rerun()
                st.warning(msg)

    def _match(ev: Evidence) -> bool:
        if not term:
            return True
        doc = ev.document
        hay = " ".join([ev.evidence_id or "", ev.excerpt or "", (doc.author if doc is not None else "") or ""]).lower()
        return term in hay

    items = [ev for ev in evidence if _match(ev)]
    if not items:
        render_empty_state(
            "No evidence matches" if evidence else "No evidence attached",
            "Clear the filter." if evidence else "Attach catalog evidence above or register excerpts in the Evidence locker.",
            "📁",
        )
        return

    limit = int(st.session_state.get("ws_dossier_limit", DOSSIER_PAGE))
    selected = st.session_state.get("selected_evidence_id")
    for ev in items[:limit]:
        doc = ev.document
        author = f"@{doc.author}" if doc is not None and doc.author else "unknown author"
        src = (doc.source.name if doc is not None and doc.source is not None else (doc.platform if doc is not None else "no document"))
        pub = f"{doc.publication_timestamp:%Y-%m-%d %H:%M}" if doc is not None and doc.publication_timestamp else "n/a"
        is_sel = ev.evidence_id == selected
        excerpt = ev.excerpt or ""
        style = (
            "border-color: var(--accent-cyan); box-shadow: var(--glow-sm); background: var(--bg-elevated);"
            if is_sel else ""
        )
        ww.md(f"""
        <div class="evid-card" style="padding:8px 10px; margin-bottom:4px; {style}">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                <span>{'<span class="evid-chip">' + esc(ev.evidence_id) + '</span>'} {status_badge_html('info', 'inspecting') if is_sel else ''}</span>
                <span class="mono" style="font-size:0.66rem; color: var(--text-dim); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:45%;">{esc(src)}</span>
            </div>
            <div style="font-size:0.78rem; color: var(--text-primary); line-height:1.35; margin:4px 0;">“{esc(excerpt[:120])}{'…' if len(excerpt) > 120 else ''}”</div>
            <div class="mono" style="display:flex; justify-content:space-between; font-size:0.66rem; color: var(--text-muted);">
                <span>{esc(author)}</span><span>PUB {esc(pub)}</span>
            </div>
        </div>
        """)
        b1, b2 = st.columns([6, 4])
        with b1:
            if st.button("🎯 Inspecting" if is_sel else "🎯 Inspect", key=f"ws_sel_{ev.evidence_id}",
                         use_container_width=True, type="primary" if is_sel else "secondary"):
                set_selected_evidence(st.session_state, ev.evidence_id)
                st.rerun()
        with b2:
            if st.button("Detach", key=f"ws_det_{ev.evidence_id}", use_container_width=True,
                         help="Remove from this case (the evidence record is preserved)."):
                _, ok, msg = detach_evidence_from_investigation(session, active_inv.id, ev.evidence_id, user=get_ui_user())
                if ok:
                    if st.session_state.get("selected_evidence_id") == ev.evidence_id:
                        st.session_state["selected_evidence_id"] = None
                    st.session_state["ws_flash"] = msg
                    st.rerun()
                st.warning(msg)
    if len(items) > limit:
        st.caption(f"Showing {limit} of {len(items)} evidence item(s).")
        if st.button("Show more", key="ws_dossier_more", use_container_width=True):
            st.session_state["ws_dossier_limit"] = limit + DOSSIER_PAGE
            st.rerun()


# =============================================================================
# Centre panel — analytical canvas
# =============================================================================

def _render_canvas(session, active_inv, doc_records, findings, user) -> str:
    ww.panel_title("🔬 Analytical canvas", f"{len(doc_records)} evidence-linked documents", accent="var(--accent-teal)")
    if st.session_state.get("ws_canvas_mode_radio") not in CANVAS_MODES:
        cur = st.session_state.get("active_analysis_canvas")
        st.session_state["ws_canvas_mode_radio"] = cur if cur in CANVAS_MODES else CANVAS_MODES[0]
    chosen = st.radio("Canvas", CANVAS_MODES, horizontal=True, key="ws_canvas_mode_radio", label_visibility="collapsed")
    set_active_analysis_canvas(st.session_state, chosen)

    if chosen == "🕸️ NETWORK":
        ww.render_canvas_network(doc_records, active_inv)
    elif chosen == "🌊 PROPAGATION":
        ww.render_canvas_propagation(doc_records, active_inv)
    elif chosen == "🗺️ GEOSPATIAL":
        ww.render_canvas_geospatial(doc_records, active_inv)
    else:
        ww.render_canvas_findings(session, active_inv, findings, user)
    return chosen


# =============================================================================
# Right panel — case-scoped AI
# =============================================================================

def _render_ai_tab(session: Session, active_inv: Investigation, user: Any):
    ww.md(ww.taxonomy_legend_html())
    q = st.text_input(
        "Ask about this case", placeholder=f"e.g. What does the evidence in case #{active_inv.id} establish?",
        key="ws_ai_query_input",
    )
    if st.button("🚀 Synthesize", key="ws_btn_ai_submit", use_container_width=True, type="primary"):
        if not (q or "").strip():
            st.warning("Enter a question first.")
        else:
            msg = _ask_case_ai(session, active_inv, user, q.strip())
            if msg is not None:
                st.session_state.setdefault(AI_HISTORY_KEY, []).append(msg)
                st.rerun()

    history = [m for m in st.session_state.get(AI_HISTORY_KEY, []) if m.get("investigation_id") == active_inv.id]
    if not history:
        st.caption(
            "Answers are drafted from this case's scoped context only. Citations are audited against evidence "
            "attached to this case; the draft is never treated as validated."
        )
        return
    latest = history[-1]
    st.caption(f"Q: {latest.get('question', '')}")
    ww.render_ai_message(session, latest, key_prefix="ws_ai")
    _render_save_synthesis(session, active_inv, user, latest)


def _ask_case_ai(session: Session, active_inv: Investigation, user: Any, question: str) -> Optional[Dict[str, Any]]:
    scope_key = f"case:{active_inv.id}"
    try:
        with st.spinner("Building scoped context and querying the AI gateway…"):
            res = AnalystAgent(session=session).answer_question(question, investigation_id=active_inv.id, user=user)
    except InvestigationAccessDenied as exc:
        st.error(str(exc))
        return None
    except Exception as exc:  # provider/gateway failure: show it, never crash the workspace
        return ww.ai_failure_message(question, scope_key, f"{type(exc).__name__}: {exc}", active_inv.id)
    msg = ww.ai_result_to_message(res, question, scope_key)
    msg["investigation_id"] = active_inv.id
    st.session_state["last_ai_telemetry"] = msg["routing_telemetry"]
    return msg


def _render_save_synthesis(session: Session, active_inv: Investigation, user: Any, msg: Dict[str, Any]):
    synth = (msg.get("synthesis") or "").strip()
    if not msg.get("success", True) or not synth:
        return
    finding = None
    if msg.get("saved_finding_id"):
        finding = session.query(AnalyticFinding).filter_by(id=msg["saved_finding_id"], investigation_id=active_inv.id).first()
    if finding is None:
        finding = session.query(AnalyticFinding).filter_by(investigation_id=active_inv.id, finding=synth).first()
    if finding is not None:
        state = status_badge_html("validated") if finding.analyst_validated else status_badge_html("draft", "requires validation")
        ww.md(f'<div class="telemetry-box">SAVED AS FINDING <strong>#{esc(finding.id)}</strong> {state}</div>')
        return
    if st.button("💾 Save synthesis as finding", key="ws_btn_save_synth", use_container_width=True,
                 help="Stored as a draft finding (REQUIRES VALIDATION); invalid citations are neutralised before storage."):
        if not can_view_investigation(user, active_inv.id):
            st.error(f"Access denied: you are not authorized for Investigation #{active_inv.id}.")
            return
        new_f, saved, text = save_synthesis_as_finding(
            session, active_inv.id, synth, user=user, system_context=(user is None and auth_disabled())
        )
        if new_f is not None:
            msg["saved_finding_id"] = new_f.id
        if saved:
            st.session_state["ws_flash"] = f"Saved as Finding #{new_f.id} — status: REQUIRES VALIDATION."
            st.rerun()
        st.warning(text)
