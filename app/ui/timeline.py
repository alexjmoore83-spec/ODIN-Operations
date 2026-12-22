"""
Cross-platform propagation view.

Distinguishes what is OBSERVED (first/last appearance and document counts per platform, from
publication timestamps of collected documents) from what is INFERRED (links from the earliest
observed platform to later ones, a star model derived from timing only). First observed is not
the true origin: when the originating source was not collected, the earliest *collected*
platform is shown instead, and the data cannot reveal that.
"""

from __future__ import annotations

import streamlit as st
from sqlalchemy.orm import Session

from app.ui.context import get_ui_user
from app.database.models import NarrativeDocument
from app.investigations.scoping import get_investigation_narratives, get_operational_narratives
from app.ui.chart_kit import (
    build_propagation_sequence_figure,
    build_sankey_figure,
    build_trajectory_figure,
    chart_caption,
    color_map_for,
    compute_propagation,
    evidence_tokens_by_document,
    fmt_day,
    fmt_lag,
    fmt_minute,
    render_panel_title,
    render_scope_strip,
    render_timestamp_warnings,
    resolve_scope,
)
from app.ui.components import (
    clean_html,
    esc,
    kpi_html,
    render_callout,
    render_citation_chip,
    render_empty_state,
    render_kpi_grid,
    render_section_header,
    render_workspace_header,
    status_badge_html,
)
from app.ui.theme import get_theme_mode


def render_propagation_view(session: Session):
    theme_mode = get_theme_mode()
    render_workspace_header(
        title="Cross-Platform Propagation",
        subtitle="Observed first appearances per platform, the lags between them, and links inferred from timing",
        badge="OSINT PROPAGATION DYNAMICS",
        eyebrow="ANALYSIS · PROPAGATION",
    )

    scope = resolve_scope(session, "prop", limit=1500)
    ts = render_scope_strip(scope)
    if not scope.records:
        render_empty_state(
            "No documents in scope",
            f"Investigation #{scope.investigation_id} has no documents yet." if scope.mode == "case"
            else "The global catalog contains no non-synthetic documents.",
        )
        return

    narratives = (
        get_investigation_narratives(session, scope.investigation_id) if scope.mode == "case"
        else get_operational_narratives(session, user=get_ui_user(), enforce_visibility=True)
    )
    options = [0] + [n.id for n in narratives]
    names = {n.id: n.name for n in narratives}
    narrative_id = st.selectbox(
        "Narrative",
        options,
        format_func=lambda i: f"All documents in scope ({scope.label})" if i == 0 else f"#{i} · {names.get(i, '')}",
        key=f"prop_narrative_selector_{scope.key}",
    )
    records = scope.records
    if narrative_id:
        member_ids = {d for (d,) in session.query(NarrativeDocument.document_id).filter(NarrativeDocument.narrative_id == narrative_id).all()}
        records = [r for r in records if r["id"] in member_ids]

    if not records:
        render_empty_state("No documents for this narrative in scope", "Pick another narrative or switch to all documents in scope.")
        return

    with st.expander("Filters", expanded=True):
        f1, f2, f3 = st.columns([5, 3, 2])
        with f1:
            all_platforms = sorted({r["platform"] for r in records})
            selected_platforms = st.multiselect("Platforms", all_platforms, default=all_platforms, key=f"prop_platforms_{scope.key}_{narrative_id}")
        with f2:
            scale = st.radio("Trajectory scale", ["Daily volume", "Cumulative volume"], horizontal=True, key=f"prop_scale_{scope.key}")
        with f3:
            evidence_only = st.checkbox("Only documents with EVID", value=False, key=f"prop_evonly_{scope.key}")

    tokens_by_doc = evidence_tokens_by_document(session, [r["id"] for r in records], scope.investigation_id)
    filtered = [
        r for r in records
        if (not selected_platforms or r["platform"] in selected_platforms) and (not evidence_only or tokens_by_doc.get(r["id"]))
    ]
    if not filtered:
        render_empty_state("No documents match the filters", "Select more platforms or turn off the evidence-only filter.")
        return

    prop = compute_propagation(filtered)
    obs = prop.get("observations", [])
    links = prop.get("sankey_data", {}).get("links", [])
    cmap = color_map_for([o["platform"] for o in obs], theme_mode)

    render_kpi_grid([
        kpi_html("Earliest observed platform", prop.get("first_observed_platform") or "n/a", "earliest in collected data",
                 kind="observed"),
        kpi_html("First observed", fmt_minute(prop.get("first_observed_timestamp")), "publication time", kind="observed",
                 accent="var(--accent-teal)"),
        kpi_html("Platforms observed", len(obs), f"{len(filtered):,} documents", kind="DB count", accent="var(--accent-blue)"),
        kpi_html("Inferred links", len(links), "timing-only star model", kind="inferred", accent="var(--accent-purple)"),
        kpi_html("Largest volume increase", prop.get("fastest_growing_platform") or "n/a",
                 "peak daily count minus first-day count", kind="computed", accent="var(--accent-amber)"),
    ])
    render_timestamp_warnings(ts)
    render_callout(
        "The earliest observed platform is only the earliest platform we collected from. If the real origin was "
        "not collected, it cannot appear here, and nothing in the data shows that it is missing. On synthetic "
        "validation, true-origin inference was correct 104/107 times when the origin was collected and 1/43 when "
        "it was not.",
        kind="warning",
        title="First observed ≠ true origin",
    )

    # --- Observed vs inferred sequence --------------------------------------------------
    render_section_header("Propagation sequence", "Solid markers = observed (publication timestamps). Dashed lines = inferred from timing only.")
    if obs:
        render_panel_title("Observed first appearances and inferred links", "observed", "OBSERVED + INFERRED")
        st.plotly_chart(
            build_propagation_sequence_figure(obs, links, theme_mode, color_map=cmap),
            width="stretch",
            key=f"prop_sequence_{scope.key}_{narrative_id}",
        )
        chart_caption(
            "◆ observed first appearance",
            "bar = observed first → last document",
            "dashed = inferred link (lag in hours from earliest observed platform)",
            f"n = {len(filtered):,} documents · published {fmt_day(ts['pub_min'])} → {fmt_day(ts['pub_max'])} (UTC)",
        )
    else:
        render_empty_state("No dated documents", "No document in the filtered set has a usable publication timestamp.", icon="🕒")

    col_seq, col_lag = st.columns([6, 5])
    with col_seq:
        render_panel_title("Observed order per platform", "observed", "OBSERVED")
        if obs:
            st.dataframe(
                [{
                    "Platform": o["platform"],
                    "First observed (UTC)": fmt_minute(o["first_seen"]),
                    "Last observed (UTC)": fmt_minute(o["last_seen"]),
                    "Documents": o["count"],
                    "Lag after earliest (hours)": o["lag_hours"],
                    "Earliest document": f"DOC-{o['first_doc_id']}",
                } for o in obs],
                width="stretch",
                hide_index=True,
            )
    with col_lag:
        render_panel_title("Transition lags (inferred links)", "interpreted", "INFERRED")
        if links:
            st.dataframe(
                [{
                    "Inferred link": f"{l['source_name']} → {l['target_name']}",
                    "Lag (hours)": l["lag_hours"],
                    "Lag (days)": round(float(l["lag_hours"]) / 24.0, 2),
                    "Documents on target": l["value"],
                } for l in links],
                width="stretch",
                hide_index=True,
            )
            st.caption("Each link starts at the earliest observed platform. It records that the target appeared later; it does not show that content travelled along that path.")
        else:
            st.caption("Only one platform was observed, so there are no links to infer.")

    with st.expander("Inferred flow model (Sankey)", expanded=False):
        sankey = prop.get("sankey_data", {})
        if sankey.get("nodes") and links:
            st.plotly_chart(build_sankey_figure(sankey["nodes"], links, theme_mode, color_map=cmap), width="stretch",
                            key=f"prop_sankey_{scope.key}_{narrative_id}")
            st.caption("INFERRED star model: band width = documents observed on the target platform. This is not an observed transfer volume.")
        else:
            st.caption("At least two observed platforms are needed for a flow model.")

    # --- Trajectories -----------------------------------------------------------------
    render_section_header("Platform trajectories", "Daily document counts per platform by publication date (observed)")
    tl = prop.get("timeline_by_platform", {})
    if tl:
        cumulative = scale.startswith("Cumulative")
        st.plotly_chart(build_trajectory_figure(tl, cumulative=cumulative, theme_mode=theme_mode, color_map=cmap),
                        width="stretch", key=f"prop_traj_{scope.key}_{narrative_id}")
        chart_caption("y = " + ("cumulative documents" if cumulative else "documents per day"), "x = publication date (UTC)",
                      "drag the range slider to zoom")
    else:
        render_empty_state("No timeline data", "No daily counts could be computed.")

    # --- Earliest observations --------------------------------------------------------
    render_section_header("Earliest observed document per platform", "Primary documents behind each observed first appearance, with case evidence tokens")
    by_id = {r["id"]: r for r in filtered}
    cols = st.columns(2)
    for idx, o in enumerate(obs):
        r = by_id.get(o["first_doc_id"], {})
        tokens = tokens_by_doc.get(o["first_doc_id"], [])
        chips = "".join(render_citation_chip(t) for t in tokens) or '<span style="color: var(--text-dim);">No EVID attached in this scope</span>'
        text = str(r.get("text") or "")
        with cols[idx % 2]:
            st.markdown(
                clean_html(f"""
                <div class="neo-panel" style="border-left: 3px solid var(--accent-teal); padding: 10px 14px; margin-bottom: 10px;">
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:4px;">
                        <span style="font-weight:700; color: var(--accent-cyan);">{esc(o['platform'])} · DOC-{esc(o['first_doc_id'])}</span>
                        {status_badge_html('observed', 'FIRST OBSERVED')}
                    </div>
                    <div class="mono" style="font-size:0.70rem; color: var(--text-dim); margin-bottom:6px;">PUBLISHED {esc(fmt_minute(o['first_seen']))} · COLLECTED {esc(fmt_minute(r.get('collected_at')))} · {esc(fmt_lag(o['lag_hours']))} AFTER EARLIEST</div>
                    <div style="font-size:0.84rem; color: var(--text-primary); line-height:1.45; margin-bottom:6px;">“{esc(text[:220])}{'…' if len(text) > 220 else ''}”</div>
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
                        <span style="font-size:0.72rem; color: var(--text-muted);">Author <strong style="color: var(--text-secondary);">@{esc(o.get('first_author'))}</strong></span>
                        <div>{chips}</div>
                    </div>
                </div>
                """),
                unsafe_allow_html=True,
            )

    render_callout(
        "Sequential platform appearances are based on observed publication timestamps within monitored public collection "
        "channels. Temporal precedence establishes observation order; it does not prove direct causal transmission "
        "or deliberate multi-platform coordination without corroborating metadata or forensic infrastructure links.",
        kind="info",
        title="Temporal precedence and causality",
    )
