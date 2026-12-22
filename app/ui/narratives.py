"""
Narrative Lifecycle view.

Narrative clusters scoped to the authorized active investigation (or an explicitly labelled
global catalog with synthetic fixtures excluded), with a publication-time lifecycle curve,
platform mix, lexical stance partition, extracted entities and optional sub-themes.

Analytical honesty: lifecycle stages are computed from *publication* timestamps of the
documents we collected; the page shows the date range, document count, publication vs
collection windows and warns when timestamps look backfilled or defaulted. Volume in the
collected corpus is not real-world prevalence or acceleration.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

import streamlit as st
from sqlalchemy.orm import Session

from app.database.models import Document, NarrativeDocument
from app.investigations.scoping import (
    exclude_synthetic_documents,
    get_investigation_document_ids,
    get_investigation_narratives,
    get_operational_narratives,
    is_synthetic_investigation,
    is_synthetic_narrative,
)
from app.ui.chart_kit import (
    is_text_marked_synthetic,
    build_category_bar,
    build_lifecycle_figure,
    build_stacked_outcome_bar,
    chart_caption,
    compute_narrative_profile,
    compute_sub_themes,
    docs_to_records,
    fmt_day,
    mono_chips_html,
    render_panel_title,
    render_timestamp_warnings,
    timestamp_profile,
)
from app.ui.components import (
    clean_html,
    esc,
    kpi_html,
    render_callout,
    render_empty_state,
    render_kpi_grid,
    render_section_header,
    render_workspace_header,
    status_badge_html,
)
from app.ui.context import get_active_investigation, get_ui_user
from app.ui.theme import get_theme_mode

NARRATIVE_DOC_LIMIT = 3000


def _load_narrative_records(
    session: Session,
    narrative_id: int,
    scope_ids: Optional[Set[int]],
    include_synthetic: bool,
    limit: int = NARRATIVE_DOC_LIMIT,
) -> Tuple[List[Dict[str, Any]], int]:
    """Narrative documents in scope via ONE joined query (no per-association lazy loads)."""
    q = (
        session.query(Document)
        .join(NarrativeDocument, NarrativeDocument.document_id == Document.id)
        .filter(NarrativeDocument.narrative_id == narrative_id)
    )
    if not include_synthetic:
        q = exclude_synthetic_documents(q)
    docs = q.order_by(Document.publication_timestamp.desc()).all()
    if scope_ids is not None:
        docs = [d for d in docs if d.id in scope_ids]
    if not include_synthetic:
        docs = [d for d in docs if not is_text_marked_synthetic(d)]
    return docs_to_records(docs[:limit], text_limit=2000), len(docs)


def _doc_card_html(item: Dict[str, Any], accent: str) -> str:
    text = str(item.get("text") or "")
    text = text[:320] + ("…" if len(text) > 320 else "")
    return clean_html(f"""
    <div class="neo-panel" style="border-left: 3px solid {accent}; padding: 10px 14px; margin-bottom: 10px;">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:4px;">
            <span class="evid-chip">DOC-{esc(item.get('id'))}</span>
            <span class="mono" style="font-size:0.70rem; color: var(--text-dim);">{esc(item.get('platform', 'unknown'))} · published {esc(fmt_day(item.get('published_at')))}</span>
        </div>
        <div style="font-size:0.80rem; font-weight:700; color: var(--text-secondary); margin-bottom:4px;">@{esc(item.get('author', 'unknown'))}</div>
        <div style="font-size:0.88rem; color: var(--text-primary); line-height:1.45;">“{esc(text)}”</div>
    </div>
    """)


def render_narratives_view(session: Session):
    theme_mode = get_theme_mode()
    render_workspace_header(
        title="Narrative Lifecycle Analysis",
        subtitle="Narrative clusters, publication-time lifecycle, platform mix and lexical stance partition",
        badge="OSINT NARRATIVE ANALYSIS",
        eyebrow="ANALYSIS · NARRATIVES",
    )

    requested_id = st.session_state.get("active_investigation_id")
    active_inv = get_active_investigation(session)
    if requested_id and active_inv is None:
        render_callout("The requested investigation is not accessible to your account. Showing the global catalog instead.",
                       kind="warning", title="Scope changed")

    use_global = active_inv is None
    if active_inv is not None:
        use_global = st.checkbox(
            "Show global catalog narratives instead (unscoped, synthetic fixtures excluded)",
            value=False,
            key=f"narr_show_all_toggle_{active_inv.id}",
        )

    if not use_global:
        narratives = get_investigation_narratives(session, active_inv.id)
        scope_ids: Optional[Set[int]] = get_investigation_document_ids(session, active_inv.id)
        include_synthetic = is_synthetic_investigation(active_inv)
        scope_key = f"case{active_inv.id}"
        scope_badge = status_badge_html("info", f"CASE #{active_inv.id}")
        scope_title = active_inv.title or ""
    else:
        narratives = get_operational_narratives(session, user=get_ui_user(), enforce_visibility=True)
        scope_ids = None
        include_synthetic = False
        scope_key = "global"
        scope_badge = status_badge_html("not_established", "GLOBAL CATALOG · UNSCOPED")
        scope_title = "Global operational catalog. Not scoped to an investigation."

    synth_badge = status_badge_html("synthetic") if include_synthetic else ""
    st.markdown(
        clean_html(f"""
        <div class="neo-panel" style="border-left: 3px solid var(--accent-cyan); padding: 10px 14px; margin-bottom: 10px;">
            <div style="display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; align-items:center;">
                <span style="font-weight:700; color: var(--text-primary);">{esc(scope_title)}</span>
                <span style="display:flex; gap:6px; flex-wrap:wrap;">{scope_badge}{synth_badge}</span>
            </div>
            <div class="mono" style="margin-top:6px; font-size:0.72rem; color: var(--text-dim);">
                NARRATIVE CLUSTERS IN SCOPE <strong style="color: var(--text-secondary);">{len(narratives)}</strong>
            </div>
        </div>
        """),
        unsafe_allow_html=True,
    )
    if include_synthetic:
        render_callout("This investigation is a synthetic test fixture. Every chart on this page describes generated data, "
                       "not real-world activity.", kind="synthetic", title="Synthetic data")
    elif use_global:
        render_callout("Global catalog view: narratives and documents are not scoped to an investigation. Synthetic "
                       "fixtures (clusters and documents) are excluded.", kind="info", title="Global catalog")

    if not narratives:
        if not use_global:
            render_empty_state(
                f"No narratives in investigation #{active_inv.id}",
                "No narrative cluster is associated with documents in this investigation.",
                icon="📢",
            )
        else:
            render_empty_state(
                "No operational narratives indexed",
                "No non-synthetic narrative clusters are indexed. Ingest documents or run collection to track narrative lifecycles.",
                icon="📢",
            )
        return

    by_id = {n.id: n for n in narratives}
    selected_id = st.selectbox(
        "Narrative cluster",
        list(by_id.keys()),
        format_func=lambda nid: f"#{nid} · {by_id[nid].name}",
        key=f"narr_selector_{scope_key}",
    )
    narrative = by_id[selected_id]

    records, total_docs = _load_narrative_records(session, narrative.id, scope_ids, include_synthetic)
    if is_synthetic_narrative(narrative):
        render_callout("This narrative cluster is labelled as a synthetic benchmark fixture.", kind="synthetic")
    if not records:
        render_empty_state(
            "No documents for this narrative in scope",
            "This cluster has no documents within the current scope"
            + (" after excluding synthetic fixtures." if not include_synthetic else "."),
            icon="📭",
        )
        return

    profile = compute_narrative_profile(narrative.id, narrative.name, narrative.description, records)
    lc = profile["lifecycle"]
    ts = timestamp_profile(records)
    shown = len(records)
    n_label = f"{shown:,} of {total_docs:,}" if total_docs > shown else f"{shown:,}"

    # --- KPI row (each tile states its epistemic kind) ---------------------------------
    render_kpi_grid([
        kpi_html("Documents in scope", n_label, "narrative ∩ scope", kind="DB count"),
        kpi_html("Publication window", f"{fmt_day(lc.get('first_observed'))} → {fmt_day(lc.get('latest_observed'))}",
                 f"{lc.get('duration_days', 0)} days span", kind="observed", accent="var(--accent-teal)"),
        kpi_html("Lifecycle stage", lc.get("lifecycle_phase", "n/a"), "from publication timestamps",
                 kind="computed", accent="var(--accent-blue)"),
        kpi_html("Trajectory", lc.get("current_trajectory", "n/a"), "last 3 daily bins", kind="computed",
                 accent="var(--accent-blue)"),
        kpi_html("Peak day", fmt_day(lc.get("peak_timestamp")) if lc.get("peak_timestamp") else "n/a",
                 f"{lc.get('peak_volume', 0)} documents that day", kind="computed", accent="var(--accent-amber)"),
        kpi_html("Platforms", len(profile.get("platform_distribution", {})), "distinct platforms", kind="DB count",
                 accent="var(--accent-purple)"),
    ])
    render_timestamp_warnings(ts)
    if lc.get("records_without_valid_timestamp"):
        render_callout(f"{lc['records_without_valid_timestamp']} document(s) had unparseable publication timestamps and are excluded from the lifecycle.",
                       kind="info")

    keywords_html = mono_chips_html(profile.get("keywords", []), limit=10) or '<span style="color: var(--text-dim);">none</span>'
    st.markdown(
        clean_html(f"""
        <div class="neo-panel" style="padding: 10px 14px;">
            <div class="neo-panel-title"><span>Cluster description</span>{status_badge_html('interpreted', 'STORED LABEL')}</div>
            <div style="font-size:0.88rem; color: var(--text-secondary); line-height:1.5;">{esc(narrative.description)}</div>
            <div style="margin-top:8px; font-size:0.72rem; color: var(--text-dim);">TF-IDF KEYWORDS (COMPUTED) {keywords_html}</div>
        </div>
        """),
        unsafe_allow_html=True,
    )

    # --- Lifecycle + platform mix ------------------------------------------------------
    render_section_header("Lifecycle trajectory", "Daily document volume by publication date. The peak and stage are computed from these bins.")
    col_tl, col_plat = st.columns([7, 4])
    with col_tl:
        render_panel_title("Documents per day", "computed", "COMPUTED")
        timeline = lc.get("timeline", [])
        if timeline:
            st.plotly_chart(
                build_lifecycle_figure(timeline, lc.get("peak_timestamp"), lc.get("peak_volume"), theme_mode),
                width="stretch",
                key=f"narr_lifecycle_{scope_key}_{narrative.id}",
            )
            chart_caption(
                f"n = {shown:,} documents",
                f"published {fmt_day(ts['pub_min'])} → {fmt_day(ts['pub_max'])} (UTC)",
                f"collected {fmt_day(ts['coll_min'])} → {fmt_day(ts['coll_max'])}",
                "x = publication date, not collection date",
            )
        else:
            render_empty_state("No dated documents", "No document in scope has a usable publication timestamp.", icon="🕒")
    with col_plat:
        render_panel_title("Platform mix", "observed", "DB COUNT")
        plat_dist = profile.get("platform_distribution", {})
        if plat_dist:
            st.plotly_chart(build_category_bar(plat_dist, theme_mode, x_title="Documents"), width="stretch",
                            key=f"narr_platforms_{scope_key}_{narrative.id}")
            chart_caption(f"{len(plat_dist)} platforms", f"n = {sum(plat_dist.values()):,} documents")

    # --- Stance partition --------------------------------------------------------------
    render_section_header(
        "Stance partition (lexical heuristic)",
        "Keyword and contradiction-marker matching, not a validated stance classifier. Read the documents before relying on it.",
    )
    sup, opp, neu = profile.get("supporting_count", 0), profile.get("opposing_count", 0), profile.get("neutral_count", 0)
    st.plotly_chart(
        build_stacked_outcome_bar(
            [("Asserts cluster keywords", sup, "accent_cyan"),
             ("Contradiction / rebuttal markers", opp, "success_emerald"),
             ("Neutral / uncategorised", neu, "text_dim")],
            theme_mode, x_title="Documents",
        ),
        width="stretch",
        key=f"narr_stance_{scope_key}_{narrative.id}",
    )
    tab_supp, tab_opp, tab_ent, tab_theme = st.tabs([
        f"Asserting ({sup})",
        f"Rebuttals ({opp})",
        f"Entities ({len(profile.get('top_entities', []))})",
        "Sub-themes",
    ])
    with tab_supp:
        items = profile.get("representative_supporting", [])
        if items:
            st.caption(f"Showing {len(items)} representative documents of {sup}.")
            for item in items:
                st.markdown(_doc_card_html(item, "var(--accent-cyan)"), unsafe_allow_html=True)
        else:
            st.info("No document matched two or more cluster keywords.")
    with tab_opp:
        items = profile.get("representative_opposing", [])
        if items:
            st.caption(f"Showing {len(items)} representative documents of {opp}.")
            for item in items:
                st.markdown(_doc_card_html(item, "var(--success-emerald)"), unsafe_allow_html=True)
        else:
            st.info("No contradiction or rebuttal markers were found in the documents in scope.")
    with tab_ent:
        ents = profile.get("top_entities", [])
        if ents:
            rows = []
            for ent in ents:
                ent_str = str(ent.get("entity", ""))
                parts = ent_str.split(":", 1)
                rows.append({
                    "Type": parts[0] if len(parts) > 1 else "ENTITY",
                    "Entity": parts[1] if len(parts) > 1 else ent_str,
                    "Mentions in scope (computed)": int(ent.get("count", 0)),
                })
            st.dataframe(rows, width="stretch", hide_index=True)
            st.caption("Rule-based entity extraction. Its accuracy has not been validated.")
        else:
            st.info("No entities extracted.")
    with tab_theme:
        st.caption("Sub-themes cluster this narrative's documents with TF-IDF/SVD + KMeans (computed on request, then cached).")
        if st.checkbox("Compute sub-theme breakdown", value=False, key=f"narr_subthemes_{scope_key}_{narrative.id}"):
            themes = compute_sub_themes(records[:600], n_themes=4)
            if themes:
                st.dataframe(
                    [{
                        "Theme (top keywords)": t.get("title"),
                        "Documents": t.get("total_volume"),
                        "Recent 72 h": t.get("recent_volume"),
                        "Prior 72 h": t.get("prior_volume"),
                        "Velocity": t.get("velocity_display"),
                        "Acceleration": t.get("acceleration_display"),
                        "Sample": t.get("sample_size_status"),
                        "Activity index (0–1)": t.get("emerging_score"),
                    } for t in themes],
                    width="stretch",
                    hide_index=True,
                )
            render_callout(
                "These counts measure frequency in the collected corpus. They do not measure real-world acceleration: "
                "changes in collection volume or sources move these numbers too. Windows use publication time "
                "relative to the newest document in scope, not to today. Validation found that unrelated topics "
                "sharing surface keywords can merge (collision merge rate 0.225 on synthetic data).",
                kind="warning",
                title="Corpus frequency ≠ real-world trend",
            )

    # --- Method & limitations ----------------------------------------------------------
    render_section_header("Method and limitations")
    render_callout(
        "Lifecycle stages are computed from the publication timestamps of the collected documents, in daily bins: "
        "Emergence if there are fewer than 10 documents or the span is 2 days or less; otherwise based on the peak position and recent trend. "
        "On synthetic validation, peak day and volume were exact (80/80). Stage labels have only been validated on clean, "
        "generated curve shapes, not on noisy real series. Volume reflects what was collected, which is not the same as real-world prevalence. "
        "The profile's fixed default confidence value (0.85) is not computed from these data and is therefore not shown.",
        kind="info",
        title="How to read this page",
    )
    st.caption(f"Collection limitation: {profile.get('limitations', '')}")
