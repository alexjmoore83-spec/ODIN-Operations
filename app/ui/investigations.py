"""
Investigation Workspace.

Investigation-centred case management: case scope (shared with the sidebar), human validation of
findings (administrator sign-off through the workflow service), case evidence with provenance and
integrity, publication timeline, reports, and recording of draft findings.

Authorization: case lists come from ``accessible_investigations``; the active case from
``get_active_investigation``; all mutations go through ``app.investigations.workflow`` with
``user=get_ui_user()``. All dynamic text is HTML-escaped (see ``app.ui.case_widgets``).
"""

from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd
import plotly.express as px
import streamlit as st
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.rbac import can_validate_findings
from app.database.models import AnalyticFinding, Evidence, Investigation
from app.evidence.provenance import verify_evidence_integrity
from app.investigations.access import can_view_investigation
from app.investigations.workflow import (
    approve_and_validate_finding,
    attach_evidence_to_investigation,
    detach_evidence_from_investigation,
    record_analyst_finding,
    revoke_finding_validation,
)
from app.ui.case_widgets import (
    case_counts,
    case_evidence_rows,
    evidence_card_html,
    evidence_search_query,
    finding_card_html,
    findings_dataframe,
    flash,
    fmt_dt,
    render_case_selector,
    render_evidence_card,
    render_evidence_table,
    render_flash,
    render_report_panel,
    resolve_citations,
    rows_for_evidence,
    set_active_investigation,
    truncate,
)
from app.ui.components import (
    finding_status_html,
    kpi_html,
    render_callout,
    render_empty_state,
    render_investigation_banner,
    render_kpi_grid,
    render_section_header,
    render_workspace_header,
)
from app.ui.context import accessible_investigations, get_ui_user
from app.ui.theme import categorical_colors, style_plotly_figure

CATALOG_SEARCH_LIMIT = 20
EVIDENCE_CARD_LIMIT = 20
CONFIDENCE_LEVELS = ["Low", "Moderate", "High"]


def render_investigations_view(session: Session):
    render_workspace_header(
        title="Investigation Workspace",
        subtitle="Case scope, evidence grounding and human validation of analytic findings",
        badge="OSINT INVESTIGATION",
        eyebrow="CASES · FINDINGS · VALIDATION",
    )
    render_flash()
    user = get_ui_user()

    sel_col, new_col = st.columns([7, 3], vertical_alignment="bottom")
    with sel_col:
        active_inv = render_case_selector(session, key="inv_page_case_selector", label="Active investigation")
    with new_col:
        _render_create_case(session, user)

    if active_inv is None:
        _render_no_case_state(session)
        return

    counts = case_counts(active_inv)
    render_investigation_banner(
        inv=active_inv,
        evidence_count=counts["evidence"],
        findings_count=counts["findings"],
        validated_count=counts["validated"],
    )
    st.caption(
        "Tip: 🔬 WORKSPACE shows this case's evidence, network, propagation, geography and AI synthesis side by side."
    )

    tab_findings, tab_evidence, tab_timeline, tab_reports, tab_record = st.tabs([
        f"📑 Findings ({counts['findings']})",
        f"📁 Evidence ({counts['evidence']})",
        "⏳ Timeline",
        "📄 Reports & exports",
        "➕ Record finding",
    ])
    with tab_findings:
        _render_findings_tab(session, active_inv, user)
    with tab_evidence:
        _render_evidence_tab(session, active_inv)
    with tab_timeline:
        _render_timeline_tab(session, active_inv)
    with tab_reports:
        render_section_header("Reports & exports", "Deterministic products computed from this case's scope")
        render_report_panel(session, active_inv, key_prefix="inv_tab")
        st.caption("Administrator case-bundle export is available on the 📑 REPORTS page.")
    with tab_record:
        _render_record_finding_tab(session, active_inv, user)



# ---------------------------------------------------------------------------
# Case creation & empty state
# ---------------------------------------------------------------------------

def _render_create_case(session: Session, user: Any) -> None:
    with st.popover("＋ New investigation", width="stretch"):
        with st.form("inv_create_case_form", clear_on_submit=True):
            title = st.text_input("Investigation title", max_chars=255)
            question = st.text_area("Primary research question", max_chars=4000)
            st.caption("New cases open with status OPEN and become the active case.")
            submitted = st.form_submit_button("Open investigation", type="primary")
        if submitted:
            _create_case(session, user, title, question)


def _create_case(session: Session, user: Any, title: str, question: str) -> None:
    title = (title or "").strip()
    question = (question or "").strip()
    if not title or not question:
        st.error("Both a title and a research question are required.")
        return
    from app.investigations.workflow import create_investigation

    inv, ok, msg = create_investigation(session, title, question, user=user)
    if not ok or inv is None:
        st.error(msg)
        return

    if can_view_investigation(user, inv.id):
        set_active_investigation(inv.id)
        flash("success", f"Investigation #{inv.id} opened with status OPEN and set as the active case.")
        st.rerun()
    else:
        st.warning(
            f"Investigation #{inv.id} was created with status OPEN, but your account is scoped to specific "
            f"investigations and is not yet authorized for #{inv.id}, so it cannot be opened here. "
            "Ask an administrator to add it to your authorized investigations."
        )


def _render_no_case_state(session: Session) -> None:
    render_investigation_banner(None)
    invs = accessible_investigations(session)
    if not invs:
        render_empty_state(
            "No investigations available",
            "Your account has no accessible investigations. Open a new investigation or ask an administrator for access.",
            "🔎",
        )
        return
    render_empty_state(
        "Select an investigation",
        "Choose a case above (or in the sidebar) to review findings, evidence and reports.",
        "🔎",
    )
    ids = [i.id for i in invs]
    ev_counts = dict(
        session.query(Evidence.investigation_id, func.count(Evidence.id))
        .filter(Evidence.investigation_id.in_(ids))
        .group_by(Evidence.investigation_id)
        .all()
    )
    f_rows = (
        session.query(AnalyticFinding.investigation_id, AnalyticFinding.analyst_validated, func.count(AnalyticFinding.id))
        .filter(AnalyticFinding.investigation_id.in_(ids))
        .group_by(AnalyticFinding.investigation_id, AnalyticFinding.analyst_validated)
        .all()
    )
    val: Dict[int, int] = {}
    draft: Dict[int, int] = {}
    for inv_id, is_val, n in f_rows:
        (val if is_val else draft)[inv_id] = (val if is_val else draft).get(inv_id, 0) + n
    render_section_header("Accessible investigations", f"{len(invs)} case(s) visible to your account", badge="DB COUNT")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Case": f"#{i.id}",
                    "Title": i.title,
                    "Status": i.status,
                    "Opened": i.created_at,
                    "Evidence": ev_counts.get(i.id, 0),
                    "Validated findings": val.get(i.id, 0),
                    "Draft findings": draft.get(i.id, 0),
                }
                for i in invs
            ]
        ),
        hide_index=True,
        width="stretch",
        column_config={
            "Title": st.column_config.TextColumn("Title", width="large"),
            "Opened": st.column_config.DatetimeColumn("Opened", format="YYYY-MM-DD HH:mm"),
        },
    )


# ---------------------------------------------------------------------------
# Findings & validation
# ---------------------------------------------------------------------------

def _render_findings_tab(session: Session, inv: Investigation, user: Any) -> None:
    findings: List[AnalyticFinding] = sorted(inv.findings, key=lambda f: f.id or 0, reverse=True)
    all_tokens = [t for f in findings for t in f.get_evidence_ids()]
    resolved = resolve_citations(session, inv.id, all_tokens)
    n_val = sum(1 for f in findings if f.analyst_validated)
    n_in_case = sum(1 for t in all_tokens if resolved.get(t, {}).get("status") == "in_case")

    render_kpi_grid([
        kpi_html("Findings", len(findings), "recorded in this case", kind="DB count", accent="var(--accent-purple)"),
        kpi_html("Human validated", n_val, "administrator sign-off", kind="DB count", accent="var(--success-emerald)"),
        kpi_html("Requires validation", len(findings) - n_val, "drafts awaiting review", kind="DB count",
                 accent="var(--accent-amber)"),
        kpi_html("Citations in case", f"{n_in_case}/{len(all_tokens)}", "cited tokens attached to this case",
                 kind="computed"),
    ])

    can_val = bool(user is not None and can_validate_findings(user))
    if not can_val:
        render_callout(
            "Validation sign-off is administrator-only. You can record draft findings; an administrator "
            "must validate them before they carry analytic weight in reports.",
            kind="info",
            title="Read-only review.",
        )

    if not findings:
        render_empty_state(
            "No findings recorded",
            "Record a draft finding (➕ tab) or save an AI synthesis from 🤖 AI ANALYST. All findings start as REQUIRES VALIDATION.",
            "📝",
        )
        return

    flt = st.radio(
        "Show",
        ["All", "Requires validation", "Human validated"],
        horizontal=True,
        key=f"inv_findings_filter_{inv.id}",
        label_visibility="collapsed",
    )
    shown = [
        f for f in findings
        if flt == "All" or (flt == "Human validated") == bool(f.analyst_validated)
    ]
    with st.expander(f"Findings register · {len(findings)} total", expanded=False):
        st.dataframe(
            findings_dataframe(findings),
            hide_index=True,
            width="stretch",
            column_config={
                "Finding": st.column_config.TextColumn("Finding", width="large"),
                "Recorded": st.column_config.DatetimeColumn("Recorded", format="YYYY-MM-DD HH:mm"),
            },
        )
    st.caption(f"Showing {len(shown)} of {len(findings)} finding(s), newest first.")

    for f in shown:
        st.markdown(finding_card_html(f, resolved), unsafe_allow_html=True)
        tokens = f.get_evidence_ids()
        viewable = [t for t in tokens if resolved.get(t, {}).get("row")]
        if viewable:
            with st.expander(f"Inspect cited evidence · {len(viewable)} record(s)", expanded=False):
                for tok in viewable:
                    info = resolved[tok]
                    integrity = verify_evidence_integrity(session, tok)
                    tag = "in this case" if info["status"] == "in_case" else "unassigned catalog"
                    render_evidence_card(info["row"], integrity, scope_tag=tag)
        _render_finding_actions(session, inv, f, resolved, user, can_val)


def _render_finding_actions(
    session: Session,
    inv: Investigation,
    f: AnalyticFinding,
    resolved: Dict[str, Dict[str, Any]],
    user: Any,
    can_val: bool,
) -> None:
    if user is None:
        deny_help = "Validation requires an authenticated administrator account."
    else:
        deny_help = "Administrator privileges required to validate or revoke findings."
    col_btn, col_note = st.columns([3, 7])
    if not f.analyst_validated:
        problems = [
            t for t in f.get_evidence_ids()
            if resolved.get(t, {}).get("status") in ("other_case", "missing")
        ]
        with col_btn:
            clicked = st.button(
                f"✓ Validate finding #{f.id}",
                key=f"btn_approve_finding_{f.id}",
                type="primary",
                disabled=not can_val,
                help=None if can_val else deny_help,
                width="stretch",
            )
        with col_note:
            if problems:
                st.caption(
                    f"⚠ Cites {', '.join(problems)} which are not attached to this case or not in the registry; "
                    "the validation service will refuse sign-off."
                )
            elif not can_val:
                st.caption(f"🔒 {deny_help}")
        if clicked and can_val:
            _, ok, msg = approve_and_validate_finding(session, inv.id, f.id, user=user)
            if ok:
                flash("success", msg)
                st.rerun()
            else:
                st.error(f"Validation refused: {msg}")
    else:
        with col_btn:
            clicked = st.button(
                f"↩ Revoke validation #{f.id}",
                key=f"btn_revoke_finding_{f.id}",
                disabled=not can_val,
                help=None if can_val else deny_help,
                width="stretch",
            )
        with col_note:
            if not can_val:
                st.caption(f"🔒 {deny_help}")
        if clicked and can_val:
            _, ok, msg = revoke_finding_validation(session, inv.id, f.id, user=user)
            if ok:
                flash("info", msg)
                st.rerun()
            else:
                st.error(f"Revocation refused: {msg}")


# ---------------------------------------------------------------------------
# Case evidence
# ---------------------------------------------------------------------------

def _render_evidence_tab(session: Session, inv: Investigation) -> None:
    rows = case_evidence_rows(session, inv.id)

    with st.expander("📎 Attach evidence from the global catalog (unassigned records only)", expanded=not rows):
        term = st.text_input(
            "Search unassigned catalog evidence",
            placeholder="EVID token, excerpt keyword, type, author or source…",
            key=f"inv_catalog_search_{inv.id}",
        )
        total = evidence_search_query(session, None, term, eager=False).count()
        items = (
            evidence_search_query(session, None, term)
            .order_by(Evidence.collected_at.desc(), Evidence.id.desc())
            .limit(CATALOG_SEARCH_LIMIT)
            .all()
        )
        st.caption(
            f"Showing {len(items)} of {total} unassigned catalog record(s). Evidence attached to other cases is never listed."
        )
        for row in rows_for_evidence(session, items):
            c_card, c_btn = st.columns([8, 2])
            with c_card:
                st.markdown(evidence_card_html(row, None, scope_tag="unassigned catalog"), unsafe_allow_html=True)
            with c_btn:
                if st.button("📎 Attach", key=f"btn_attach_{row['evidence_id']}", width="stretch"):
                    _, ok, msg = attach_evidence_to_investigation(session, inv.id, row["evidence_id"], user=get_ui_user())
                    if ok:
                        flash("success", msg)
                        st.rerun()
                    else:
                        st.warning(msg)

    render_section_header("Case evidence", f"{len(rows)} record(s) attached to case #{inv.id}", badge="DB COUNT")
    if not rows:
        render_empty_state(
            "No evidence attached",
            "Attach catalog evidence above or mint new evidence from a source document on the 📁 EVIDENCE page.",
            "📎",
        )
        return

    render_evidence_table(rows, case_id=inv.id, height=min(420, 38 + 35 * len(rows)))

    flt = st.text_input(
        "Filter evidence cards",
        placeholder="token, excerpt, author, platform…",
        key=f"inv_ev_card_filter_{inv.id}",
    )
    if flt and flt.strip():
        q = flt.strip().lower()
        matching = [
            r for r in rows
            if any(q in str(r.get(k) or "").lower() for k in ("evidence_id", "excerpt", "author", "platform", "source_name"))
        ]
    else:
        matching = rows
    shown = matching[:EVIDENCE_CARD_LIMIT]
    st.caption(f"Showing {len(shown)} of {len(matching)} matching record(s) as cards (integrity re-verified on display).")
    for row in shown:
        c_card, c_btn = st.columns([8.5, 1.5])
        with c_card:
            render_evidence_card(row, verify_evidence_integrity(session, row["evidence_id"]), scope_tag="in this case")
        with c_btn:
            if st.button("✕ Detach", key=f"btn_rm_{row['evidence_id']}", width="stretch",
                         help="Detach from this case (the evidence record is preserved)"):
                _, ok, msg = detach_evidence_from_investigation(session, inv.id, row["evidence_id"], user=get_ui_user())
                if ok:
                    flash("success", msg)
                    st.rerun()
                else:
                    st.error(msg)


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------

def _render_timeline_tab(session: Session, inv: Investigation) -> None:
    render_section_header("Evidence publication timeline", "Source-reported publication time of attached evidence")
    rows = case_evidence_rows(session, inv.id)
    dated = [r for r in rows if r.get("publication_timestamp")]
    if not dated:
        render_empty_state("No timeline data", "Attach evidence linked to source documents to populate the timeline.", "⏳")
        return
    df = pd.DataFrame(
        [
            {
                "Evidence": r["evidence_id"],
                "Published (source)": r["publication_timestamp"],
                "Collected (platform)": r["document_collected_at"],
                "Platform": r["platform"],
                "Author": r["author"],
                "Excerpt": truncate(r["excerpt"], 90),
            }
            for r in dated
        ]
    )
    df["Published (source)"] = pd.to_datetime(df["Published (source)"], errors="coerce", utc=True)
    df["Collected (platform)"] = pd.to_datetime(df["Collected (platform)"], errors="coerce", utc=True)
    df = df.sort_values("Published (source)")
    fig = px.scatter(
        df,
        x="Published (source)",
        y="Platform",
        color="Platform",
        hover_data=["Evidence", "Author", "Excerpt"],
        color_discrete_sequence=categorical_colors(),
    )
    fig.update_traces(marker=dict(size=11, line=dict(width=1)))
    lo, hi = df["Published (source)"].min(), df["Published (source)"].max()
    fig.update_layout(
        height=300,
        title=f"Evidence by publication time · n={len(df)} · {fmt_dt(lo.to_pydatetime() if pd.notna(lo) else None)} → "
        f"{fmt_dt(hi.to_pydatetime() if pd.notna(hi) else None)} UTC",
        xaxis_title="Publication time (UTC, as reported by source)",
        yaxis_title="Platform",
        legend_title_text="Platform",
    )
    style_plotly_figure(fig)
    st.plotly_chart(fig, width="stretch")
    if len(dated) < len(rows):
        st.caption(f"{len(rows) - len(dated)} evidence record(s) without a linked source publication time are not plotted.")
    st.dataframe(
        df,
        hide_index=True,
        width="stretch",
        column_config={
            "Published (source)": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm"),
            "Collected (platform)": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm"),
            "Excerpt": st.column_config.TextColumn(width="large"),
        },
    )


# ---------------------------------------------------------------------------
# Record a draft finding (service boundary; never validated at creation)
# ---------------------------------------------------------------------------

def _render_record_finding_tab(session: Session, inv: Investigation, user: Any) -> None:
    render_section_header("Record analytic finding", "Analyst-authored draft · requires administrator validation")
    st.markdown(
        f'<div style="display:flex; gap:8px; align-items:center; margin-bottom:6px; font-size:0.8rem; '
        f'color: var(--text-muted);">New findings are stored as {finding_status_html(False)}</div>',
        unsafe_allow_html=True,
    )
    case_rows = case_evidence_rows(session, inv.id)
    excerpt_by_token = {r["evidence_id"]: r["excerpt"] for r in case_rows}
    if not case_rows:
        st.caption("No evidence is attached to this case yet; findings can be recorded without citations.")

    with st.form(f"inv_record_finding_form_{inv.id}", clear_on_submit=True):
        text = st.text_area(
            "Finding statement",
            placeholder="State the observed pattern and its supporting context…",
            max_chars=10000,
        )
        c1, c2 = st.columns(2)
        with c1:
            confidence = st.selectbox("Analytic confidence", CONFIDENCE_LEVELS, index=1)
        with c2:
            methodology = st.text_input("Methodology basis", placeholder="e.g. cross-platform temporal sequencing")
        tokens = st.multiselect(
            f"Cite evidence attached to case #{inv.id}",
            options=list(excerpt_by_token.keys()),
            format_func=lambda t: f"{t} — {truncate(excerpt_by_token.get(t, ''), 70)}",
            help="Only evidence attached to this case can be cited. Attach catalog evidence in the Evidence tab first.",
        )
        submitted = st.form_submit_button("Record draft finding", type="primary")

    if submitted:
        _, ok, msg = record_analyst_finding(
            session,
            inv.id,
            text,
            evidence_tokens=tokens,
            confidence=confidence,
            methodology=methodology,
            user=user,
        )
        if ok:
            flash("success", msg)
            st.rerun()
        else:
            st.error(msg)
