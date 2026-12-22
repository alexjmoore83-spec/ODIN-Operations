"""
Home — the workstation's opening view.

Explains what the platform is for (analyst-in-the-loop OSINT: data -> computation -> evidence ->
AI synthesis -> human review -> reporting), shows the current analytical context and only
metrics that come from a query or computation (each labelled with what it is), and offers
clear entry points into the workspaces.

Synthetic fixtures are excluded from operational metrics by default; when the active case is
itself a synthetic fixture this is stated explicitly.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.orm import Session

from app.core.config import settings
from app.investigations.access import accessible_investigation_ids
from app.ui.components import (
    esc,
    kpi_html,
    render_callout,
    render_capability_tiles,
    render_empty_state,
    render_hero,
    render_investigation_banner,
    render_kpi_grid,
    render_section_header,
    status_badge_html,
)
from app.ui.context import accessible_investigations, get_active_investigation, get_ui_user
from app.ui import home_widgets as hw
from app.ui.theme import categorical_colors, style_plotly_figure

FLOW_STEPS = ("Data", "Computation", "Evidence", "AI Synthesis", "Human Review", "Reporting")

ENTRY_POINTS = [
    ("workspace", "🔬 Open workspace", "Three-panel case workstation"),
    ("evidence", "📁 Evidence locker", "Register & verify excerpts"),
    ("ai_analyst", "🤖 AI analyst", "Cited, audited drafts"),
    ("collection", "📡 Collection", "Bounded public-source runs"),
    ("reports", "📑 Reports", "Scoped analyst reports"),
]

CAPABILITIES = [
    ("🔬", "Workspace", "Evidence dossier, network / propagation / geo canvases, inspector and case-scoped AI in one view.",
     "Needs: an active investigation with attached evidence"),
    ("📢", "Narratives", "Narrative clusters and lifecycle trajectories computed from publication timestamps.",
     "Needs: clustered documents in scope"),
    ("🕸️", "Networks", "Author / entity graphs with centrality and community detection. Connectivity ≠ coordination.",
     "Needs: documents with authors or mentions"),
    ("🌊", "Propagation", "Observed cross-platform publication order and lags. Precedence ≠ causal transmission.",
     "Needs: timestamped documents on ≥ 2 platforms"),
    ("🗺️", "Geospatial", "Places mentioned in text, mapped from coordinates or a gazetteer. Mention ≠ verified location.",
     "Needs: documents naming places"),
    ("📁", "Evidence", "Registered EVID tokens with provenance, SHA-256 and excerpt re-verification.",
     "Needs: documents to excerpt from"),
    ("📡", "Collection", "Bounded, audited public-source collection (hard cap per run, kill switch).",
     "Needs: provider access; never runs automatically"),
    ("🤖", "AI Analyst", "Drafts answers from scoped context; citations audited against case evidence; output stays unvalidated.",
     "Needs: an investigation for citable answers"),
    ("📑", "Reports", "Analyst reports & executive briefs with data-scope disclosure and finding status.",
     "Needs: an investigation (findings optional)"),
]


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------

def render_home_dashboard(session: Session):
    user = get_ui_user()
    accessible = accessible_investigations(session)
    allowed_ids = accessible_investigation_ids(session, user)
    active_inv = get_active_investigation(session)

    render_hero(
        eyebrow="Analyst-in-the-loop OSINT workstation",
        title="Evidence first.",
        accent="Judgement stays human.",
        subtitle=(
            "Collect public-source material in bounded, audited runs; compute patterns you can inspect; "
            "bind every claim to a registered evidence token; let AI draft — never decide. "
            "A finding only counts as validated after a person reviews and signs it off."
        ),
        flow_steps=FLOW_STEPS,
    )

    _render_entry_points()

    if not accessible and active_inv is None:
        _render_getting_started(user)

    if active_inv is not None:
        counts = hw.case_scope_counts(session, active_inv)
        render_investigation_banner(
            inv=active_inv,
            evidence_count=counts["evidence"],
            findings_count=counts["findings"],
            validated_count=counts["validated"],
        )
        if counts["synthetic_case"]:
            render_callout(
                "This investigation is a synthetic test fixture. Its numbers describe generated demonstration data, "
                "not real-world activity, and must not be reported as findings.",
                kind="synthetic",
                title="Synthetic case.",
            )
        _render_case_kpis(counts)
    else:
        render_investigation_banner(inv=None)
        counts = hw.global_scope_counts(session, accessible)
        _render_global_kpis(counts)

    col_a, col_b = st.columns([1, 1])
    with col_a:
        _render_workflow_panel(session, active_inv, counts)
    with col_b:
        _render_collection_panel(session, active_inv, allowed_ids)

    _render_analytical_overview(session, active_inv, counts, accessible)

    render_section_header(
        "What each workspace does — and what it needs",
        "Capabilities are only as good as the data in scope; each tile states its prerequisite.",
    )
    render_capability_tiles(CAPABILITIES)

    st.markdown(hw.system_status_html(hw.system_status(user)), unsafe_allow_html=True)


def _render_getting_started(user) -> None:
    """Clean-install welcome: shown when no investigation exists (or none is accessible)."""
    from app.auth.rbac import is_admin

    scoped_analyst = (
        user is not None and not is_admin(user) and getattr(user, "authorized_investigation_ids", None) is not None
    )
    if scoped_analyst:
        render_callout(
            "Your account is limited to specific investigations and none is available yet. "
            "Ask an administrator to open a case and grant you access.",
            kind="info",
            title="No investigations assigned.",
        )
        return
    steps = [
        ("1", "Open an investigation", "Investigations → “+ New investigation”. Write a precise research question; "
         "every page, AI answer and report is scoped to the active case."),
        ("2", "Bring in public-source material", "Collection runs are manual, capped at 10 new documents per run, "
         "audited, and blocked while the kill switch is engaged."),
        ("3", "Register evidence", "Evidence → Mint: quote the source verbatim (the excerpt must occur in the "
         "document) and attach it to the case. Each token is bound to a SHA-256 content hash."),
        ("4", "Analyse and draft", "Narratives, Networks, Propagation and the AI Analyst compute and draft — "
         "outputs are indicators, never conclusions."),
        ("5", "Review and report", "Findings start as REQUIRES VALIDATION; only an administrator can validate. "
         "Reports disclose their data scope."),
    ]
    items = "".join(
        f'<div class="cap"><div class="h"><span class="status info" aria-hidden="true">{esc(n)}</span>{esc(t)}</div>'
        f'<div class="d">{esc(d)}</div></div>'
        for n, t, d in steps
    )
    st.markdown(
        f"""<div class="neo-panel accent" role="region" aria-label="Getting started">
<div class="neo-panel-title"><span>Welcome · clean workspace</span><span>NO INVESTIGATIONS YET</span></div>
<div style="font-size:0.9rem; color: var(--text-secondary); margin-bottom:10px;">This workstation holds no investigations,
evidence or findings. Nothing is pre-loaded, and nothing is collected automatically. Start with a case:</div>
<div class="cap-grid">{items}</div></div>""",
        unsafe_allow_html=True,
    )
    st.button(
        "🔎 Open the Investigations page to create a case",
        type="primary",
        key="home_btn_getting_started",
        on_click=hw.navigate_to,
        args=("investigations",),
    )


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def _render_entry_points():
    cols = st.columns(len(ENTRY_POINTS))
    for col, (slug, label, help_text) in zip(cols, ENTRY_POINTS):
        with col:
            st.button(
                label,
                key=f"home_nav_{slug}",
                help=help_text,
                use_container_width=True,
                type="primary" if slug == "workspace" else "secondary",
                on_click=hw.navigate_to,
                args=(slug,),
            )


def _render_case_kpis(c: Dict[str, Any]):
    synth_note = "synthetic case (fixture data)" if c["synthetic_case"] else None
    excluded = c["documents_synthetic_excluded"]
    docs_sub = (
        f"{c['documents_unregistered']:,} context-only (no evidence)"
        + (f" · {excluded:,} synthetic excluded" if excluded else "")
    )
    pub_range = (
        f"{c['pub_min']:%Y-%m-%d} → {c['pub_max']:%Y-%m-%d}" if c["pub_min"] and c["pub_max"] else "no dated documents"
    )
    render_kpi_grid([
        kpi_html("Evidence tokens", f"{c['evidence']:,}", "attached to this case (citable)", kind="DB count"),
        kpi_html("Documents in scope", f"{c['documents']:,}", docs_sub, kind="computed", accent="var(--accent-teal)"),
        kpi_html("Findings", f"{c['findings']:,}", f"{c['requires_validation']:,} require validation",
                 kind="DB count", accent="var(--accent-purple)"),
        kpi_html("Human validated", f"{c['validated']:,}", "admin sign-off recorded", kind="DB count",
                 accent="var(--success-emerald)"),
        kpi_html("Platforms", f"{c['platforms']:,}", f"published {pub_range}", kind="computed",
                 accent="var(--accent-amber)"),
    ] + ([kpi_html("Data origin", "Synthetic", synth_note, kind="flag", accent="var(--accent-magenta)")] if synth_note else []))


def _render_global_kpis(c: Dict[str, Any]):
    render_kpi_grid([
        kpi_html("Operational documents", f"{c['operational_docs']:,}",
                 f"{c['synthetic_docs']:,} synthetic fixtures excluded", kind="DB count"),
        kpi_html("Operational sources", f"{c['sources_operational']:,}", "excludes synthetic sources", kind="DB count",
                 accent="var(--accent-teal)"),
        kpi_html("Investigations", f"{c['accessible_cases']:,}",
                 f"{c['synthetic_cases']:,} synthetic fixture case(s) · accessible to you", kind="DB count",
                 accent="var(--accent-blue)"),
        kpi_html("Case evidence", f"{c['evidence_operational']:,}",
                 f"{c['evidence_unattached']:,} unattached catalog · {c['evidence_synthetic_excluded']:,} synthetic excluded",
                 kind="DB count", accent="var(--accent-cyan)"),
        kpi_html("Findings validated", f"{c['findings_validated']:,} / {c['findings_operational']:,}",
                 f"{c['findings_synthetic_excluded']:,} synthetic-case findings excluded", kind="DB count",
                 accent="var(--success-emerald)"),
    ])
    if c["operational_docs"] == 0 and c["synthetic_docs"] > 0:
        render_callout(
            f"The catalog contains only synthetic fixtures ({c['synthetic_docs']:,} documents). They are excluded from "
            "operational metrics; select a synthetic case in the sidebar to explore them with an explicit notice.",
            kind="synthetic",
            title="No operational data yet.",
        )


def _bar_html(validated: int, pending: int) -> str:
    total = max(validated + pending, 1)
    v_pct = round(100 * validated / total, 1)
    return (
        '<div role="img" aria-label="Validated versus requiring validation" '
        'style="display:flex; height:8px; border-radius:999px; overflow:hidden; background: var(--bg-sunken); '
        'border:1px solid var(--border-subtle); margin:8px 0 6px 0;">'
        f'<div style="width:{v_pct}%; background: var(--success-emerald);"></div>'
        f'<div style="width:{100 - v_pct}%; background: rgb(var(--amber-rgb) / 0.55);"></div></div>'
    )


def _render_workflow_panel(session: Session, active_inv: Any, counts: Dict[str, Any]):
    if active_inv is not None:
        validated, pending = counts["validated"], counts["requires_validation"]
        ev_count = counts["evidence"]
        scope = f"CASE #{active_inv.id}"
    else:
        validated = counts["findings_validated"]
        pending = max(counts["findings_operational"] - validated, 0)
        ev_count = counts["evidence_operational"]
        scope = "OPERATIONAL CASES"
    st.markdown(
        f"""<div class="neo-panel accent" role="region" aria-label="Evidence and review workflow">
<div class="neo-panel-title"><span>Evidence &amp; review workflow</span><span>{esc(scope)} · DB COUNT</span></div>
<div style="display:flex; gap:8px; flex-wrap:wrap;">
{status_badge_html('validated', f'{validated} validated')}
{status_badge_html('draft', f'{pending} require validation')}
{status_badge_html('info', f'{ev_count} evidence tokens')}
</div>
{_bar_html(validated, pending)}
<div style="font-size:0.76rem; color: var(--text-dim); line-height:1.45;">
AI syntheses saved as findings always start as <b>requires validation</b>; only an administrator can mark a finding validated.
</div></div>""",
        unsafe_allow_html=True,
    )
    if active_inv is None:
        st.caption("Integrity re-verification is available when an investigation is active.")
        return

    state_key = f"home_integrity_{active_inv.id}"
    if st.button(
        f"Re-verify evidence integrity (≤ {hw.INTEGRITY_CHECK_LIMIT} items)",
        key="home_btn_integrity",
        use_container_width=True,
        help="Recomputes SHA-256 of each source document and locates each excerpt in its source text.",
    ):
        st.session_state[state_key] = hw.run_integrity_check(session, active_inv.id)
    summary = st.session_state.get(state_key)
    if not summary:
        st.caption("Integrity not checked this session — no integrity claim is made until you run the check.")
        return
    badges = [
        status_badge_html("validated", f"{summary['hash_verified']} hash verified"),
        status_badge_html("validated", f"{summary['excerpt_located']} excerpt located"),
    ]
    if summary["hash_mismatch"]:
        badges.append(status_badge_html("unsupported", f"{summary['hash_mismatch']} hash mismatch"))
    if summary["hash_mismatch_synthetic_scheme"]:
        badges.append(status_badge_html("synthetic", f"{summary['hash_mismatch_synthetic_scheme']} synthetic fixture hash scheme"))
    if summary["excerpt_not_found"]:
        badges.append(status_badge_html("unsupported", f"{summary['excerpt_not_found']} excerpt not in source"))
    if summary["hash_unavailable"] or summary["excerpt_unchecked"]:
        badges.append(status_badge_html("not_established", f"{summary['hash_unavailable']} hash / {summary['excerpt_unchecked']} excerpt unavailable"))
    st.markdown(
        f"""<div class="telemetry-box" style="margin-top:6px;">
<div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:6px;">{''.join(badges)}</div>
COMPUTED {esc(summary['checked_at'])} · checked {esc(summary['checked'])} of {esc(summary['total'])} evidence item(s)
</div>""",
        unsafe_allow_html=True,
    )
    if summary["hash_mismatch_synthetic_scheme"]:
        st.caption(
            "Synthetic seed documents were hashed over text + counter + timestamp, so a mismatch on them is "
            "expected and is not evidence of tampering."
        )


def _render_collection_panel(session: Session, active_inv: Any, allowed_ids: Optional[set]):
    run = hw.latest_collection_run(session, active_inv.id if active_inv is not None else None, allowed_ids)
    scope = f"CASE #{active_inv.id}" if active_inv is not None else "ACCESSIBLE SCOPE"
    if run is None:
        st.markdown(
            f"""<div class="neo-panel" role="region" aria-label="Last collection run">
<div class="neo-panel-title"><span>Last collection run</span><span>{esc(scope)}</span></div>
<div style="font-size:0.84rem; color: var(--text-secondary);">No collection run recorded in this scope.</div>
<div style="font-size:0.76rem; color: var(--text-dim); margin-top:4px;">Collection only runs when an analyst starts it
(hard cap per run; kill switch {esc('ENGAGED' if getattr(settings, 'COLLECTION_KILL_SWITCH', False) else 'off')}).</div>
</div>""",
            unsafe_allow_html=True,
        )
        return

    status = str(run.get("status") or "UNKNOWN")
    status_kind = {"SUCCESS": "success", "PARTIAL_SUCCESS": "warning", "FAILED": "danger", "RUNNING": "info"}.get(status.upper(), "info")
    share = run.get("snippet_only_share")
    share_txt = f"{share * 100:.0f}%" if isinstance(share, (int, float)) else "not recorded"
    if isinstance(share, (int, float)) and run.get("snippet_split_source") == "derived":
        share_txt += " (derived from provenance)"

    def _n(v):
        return "not recorded" if v is None else v
    limit_txt = (
        f"reached (cap {run.get('max_new_documents')}, {run.get('unprocessed_due_to_limit', 0)} left unprocessed)"
        if run.get("limit_reached") else
        (f"not reached (cap {run.get('max_new_documents')})" if run.get("max_new_documents") is not None else "no cap recorded")
    )
    identity = (
        status_badge_html("validated", "counts reconcile")
        if run.get("identity_holds") else status_badge_html("unsupported", f"discrepancy {run.get('discrepancy', 0):+d}")
    )
    rows = [
        ("Discovered", run.get("discovered")),
        ("New documents", run.get("new_documents")),
        ("Full text / snippet-only", f"{_n(run.get('new_full_text_documents'))} / {_n(run.get('new_snippet_only_documents'))}"),
        ("Snippet-only share", share_txt),
        ("Duplicates reconciled", run.get("duplicates_reconciled")),
        ("Rejected / filtered", f"{run.get('rejected')} / {run.get('filtered_out')}"),
        ("Limit", limit_txt),
    ]
    cells = "".join(f"<div>{esc(k.upper())} <strong style=\"color: var(--text-secondary);\">{esc(v)}</strong></div>" for k, v in rows)
    started = run.get("started_at")
    st.markdown(
        f"""<div class="neo-panel" role="region" aria-label="Last collection run">
<div class="neo-panel-title"><span>Last collection run</span><span>{esc(scope)} · RECONCILED</span></div>
<div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:8px;">{status_badge_html(status_kind, status)} {identity}
{status_badge_html('info', 'legacy record') if run.get('legacy_run') else ''}</div>
<div class="telemetry-box" style="display:grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap:3px 12px;">{cells}</div>
<div style="font-size:0.72rem; color: var(--text-dim); margin-top:6px;" class="mono">RUN {esc(run.get('run_id'))} · STARTED {esc(started.strftime('%Y-%m-%d %H:%M UTC') if started else 'n/a')} · BY {esc(run.get('operator'))}</div>
</div>""",
        unsafe_allow_html=True,
    )
    for note in (run.get("notes") or [])[:3]:
        st.caption(f"Note: {note}")


def _render_analytical_overview(session: Session, active_inv: Any, counts: Dict[str, Any], accessible: List[Any]):
    if active_inv is not None:
        render_section_header(
            f"Analytical overview · case #{active_inv.id}",
            "Computed over the investigation's authoritative document scope.",
            badge="CASE SCOPE",
        )
        doc_ids = counts["doc_ids"]
        include_synth = counts["synthetic_case"]
        scope_total = counts["documents"]
        ev_case_ids = [active_inv.id]
    else:
        render_section_header(
            "Analytical overview · operational catalog",
            "Global, unscoped catalog with synthetic fixtures excluded. Select an investigation to scope.",
            badge="GLOBAL",
        )
        doc_ids = None
        include_synth = False
        scope_total = counts["operational_docs"]
        ev_case_ids = [i.id for i in accessible if not _is_synthetic(i)]

    left, right = st.columns([6, 4])
    with left:
        _render_themes(session, doc_ids, include_synth, scope_total)
        _render_narratives(session, active_inv, doc_ids)
    with right:
        _render_platform_charts(session, doc_ids, ev_case_ids, active_inv)


def _is_synthetic(inv: Any) -> bool:
    from app.investigations.scoping import is_synthetic_investigation

    return is_synthetic_investigation(inv)


def _render_themes(session: Session, doc_ids: Optional[List[int]], include_synth: bool, scope_total: int):
    st.markdown(
        f"""<div class="neo-panel-title" style="margin-top:2px;"><span>Theme frequency in sample</span>
<span>{status_badge_html('computed', 'computed')}</span></div>""",
        unsafe_allow_html=True,
    )
    rows = hw.load_theme_sample(session, doc_ids, include_synth)
    if len(rows) < 2:
        render_empty_state(
            "Not enough documents for theme computation",
            f"{len(rows)} document(s) in scope. At least 2 dated documents are needed; ingest or attach material first.",
            "🧭",
        )
        return
    sample = hw.describe_sample(rows, scope_total=scope_total)
    themes = hw.compute_theme_profile(hw.theme_sample_key(rows), hw.THEME_WINDOW_HOURS, tuple(rows))
    earliest = sample["earliest"].strftime("%Y-%m-%d %H:%M") if sample["earliest"] else "n/a"
    latest = sample["latest"].strftime("%Y-%m-%d %H:%M") if sample["latest"] else "n/a"
    st.markdown(
        f"""<div class="telemetry-box" style="margin-bottom:8px;">SAMPLE OF <strong style="color: var(--text-secondary);">{esc(sample['n'])}</strong>
of {esc(f'{scope_total:,}' if scope_total is not None else 'n/a')} documents (most recent by publication time) ·
PUBLISHED {esc(earliest)} → {esc(latest)} UTC · WINDOW {esc(hw.THEME_WINDOW_HOURS)} h before the latest publication vs the {esc(hw.THEME_WINDOW_HOURS)} h before that</div>""",
        unsafe_allow_html=True,
    )
    for w in sample["warnings"]:
        render_callout(w, kind="warning")
    if themes:
        df = pd.DataFrame([
            {
                "Theme (keyword label)": t["title"],
                "Docs in sample": t["total_volume"],
                "Recent window": t["recent_volume"],
                "Prior window": t["prior_volume"],
                "Change (computed)": t["velocity_display"],
                "Platforms": t["cross_platform_count"],
                "Keywords": ", ".join(t["keywords"][:3]),
            }
            for t in themes
        ])
        st.dataframe(df, width="stretch", hide_index=True)
    st.caption(
        "COMPUTED from publication timestamps over the sample above. 'Change' compares document counts in the two "
        "windows ('New' = no documents in the prior window). Theme frequency in a collected sample is not a measure "
        "of real-world acceleration, reach, veracity or coordination."
    )


def _render_narratives(session: Session, active_inv: Any, doc_ids: Optional[List[int]]):
    st.markdown(
        '<div class="neo-panel-title" style="margin-top:16px;"><span>Narrative lifecycles</span>'
        f'<span>{status_badge_html("computed", "computed")}</span></div>',
        unsafe_allow_html=True,
    )
    data = hw.narrative_table(session, active_inv, doc_ids if active_inv is not None else None)
    if not data["rows"]:
        st.info(
            f"No narrative clusters touch investigation #{active_inv.id}." if active_inv is not None
            else "No operational narrative clusters (synthetic clusters are excluded from the global view)."
        )
        return
    st.dataframe(pd.DataFrame(data["rows"]), width="stretch", hide_index=True)
    st.caption(
        f"Showing {data['shown']} of {data['total']} narrative(s). Lifecycle phase and trajectory are computed from "
        "daily publication counts of in-scope documents only."
    )


def _render_platform_charts(session: Session, doc_ids: Optional[List[int]], ev_case_ids: List[int], active_inv: Any):
    colors = categorical_colors()
    ev_rows = hw.platform_evidence_counts(session, ev_case_ids)
    st.markdown(
        '<div class="neo-panel-title"><span>Evidence by platform</span><span>DB COUNT</span></div>',
        unsafe_allow_html=True,
    )
    if ev_rows:
        fig = go.Figure(go.Pie(
            labels=[p for p, _ in ev_rows],
            values=[n for _, n in ev_rows],
            hole=0.62,
            marker=dict(colors=colors[: len(ev_rows)] if len(ev_rows) <= len(colors) else None),
            sort=False,
            textinfo="value",
            hovertemplate="%{label}: %{value} evidence item(s)<extra></extra>",
        ))
        fig.update_layout(
            height=250,
            margin=dict(l=8, r=8, t=8, b=8),
            showlegend=True,
            legend=dict(orientation="h", yanchor="top", y=-0.05, x=0.5, xanchor="center"),
            annotations=[dict(text=f"{sum(n for _, n in ev_rows)}<br>items", showarrow=False, font=dict(size=13))],
        )
        style_plotly_figure(fig)
        st.plotly_chart(fig, width="stretch", key="home_ev_pie")
    else:
        st.info(
            f"No evidence attached to investigation #{active_inv.id} yet." if active_inv is not None
            else "No evidence attached to operational (non-synthetic) investigations yet."
        )

    dp_rows = hw.platform_document_counts(session, doc_ids)
    st.markdown(
        '<div class="neo-panel-title" style="margin-top:12px;"><span>Documents by platform</span><span>DB COUNT · TOP 8</span></div>',
        unsafe_allow_html=True,
    )
    if dp_rows:
        dp_rows = list(reversed(dp_rows))
        fig_bar = go.Figure(go.Bar(
            x=[n for _, n in dp_rows],
            y=[p for p, _ in dp_rows],
            orientation="h",
            marker=dict(color=colors[0]),
            hovertemplate="%{y}: %{x} document(s)<extra></extra>",
        ))
        fig_bar.update_layout(
            height=60 + 28 * len(dp_rows),
            margin=dict(l=8, r=8, t=8, b=8),
            xaxis_title="Documents (count)",
            yaxis_title="Platform",
        )
        style_plotly_figure(fig_bar)
        st.plotly_chart(fig_bar, width="stretch", key="home_doc_bar")
    else:
        st.info("No documents in this scope.")
