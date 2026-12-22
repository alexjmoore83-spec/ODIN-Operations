"""
Building blocks for the investigation Workspace (and the shared AI-result renderer used by the
AI Analyst page).

Every function here operates on an investigation the caller has already authorized via
``app.ui.context.get_active_investigation``; queries are scoped to that case. All dynamic text
is escaped (component helpers or ``esc``); AI output is rendered only through
``render_ai_output_html``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import networkx as nx
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.orm import Session, joinedload

from app.database.models import AnalyticFinding, Document, Evidence, Investigation
from app.evidence.provenance import get_evidence_provenance, verify_evidence_integrity
from app.investigations.scoping import is_synthetic_document
from app.investigations.workspace_state import (
    set_selected_geo_feature,
    set_selected_network_node,
    set_selected_propagation_event,
)
from app.ui.components import (
    rich_text_html,
    clean_html,
    esc,
    finding_status_html,
    kpi_html,
    render_ai_output_html,
    render_callout,
    render_citation_chip,
    render_empty_state,
    render_evidence_card_html,
    render_kpi_grid,
    render_taxonomy_pill,
    status_badge_html,
)
from app.ui.theme import categorical_colors, network_style, style_plotly_figure

MAX_GRAPH_NODES = 150


def md(html_text: str, container: Any = None) -> None:
    """Render component-built (already escaped) HTML."""
    (container or st).markdown(clean_html(html_text), unsafe_allow_html=True)


def panel_title(title: str, meta: str = "", accent: str = "var(--accent-cyan)") -> None:
    md(
        f'<div class="neo-panel-title" style="border-bottom:1px solid var(--border-subtle); padding-bottom:6px;">'
        f'<span style="color:{accent};">{esc(title)}</span><span>{esc(meta)}</span></div>'
    )


def taxonomy_legend_html() -> str:
    """OBSERVED / COMPUTED / INTERPRETED / NOT ESTABLISHED legend with one-line definitions."""
    items = [
        ("OBSERVED", "stated in a cited source"),
        ("COMPUTED", "derived by a reproducible calculation"),
        ("INTERPRETED", "analytic judgement — needs review"),
        ("NOT ESTABLISHED", "evidence insufficient"),
    ]
    cells = "".join(
        f'<span style="display:inline-flex; gap:6px; align-items:center; margin-right:12px;">'
        f'{render_taxonomy_pill(t)}<span style="font-size:0.70rem; color: var(--text-dim);">{esc(d)}</span></span>'
        for t, d in items
    )
    return f'<div role="note" aria-label="Epistemic taxonomy" style="display:flex; flex-wrap:wrap; gap:6px 0; margin:4px 0 10px 0;">{cells}</div>'


# =============================================================================
# Case data
# =============================================================================

def load_case_evidence(session: Session, investigation_id: int) -> List[Evidence]:
    """Evidence attached to the case with documents + sources eagerly loaded (no N+1)."""
    return (
        session.query(Evidence)
        .options(joinedload(Evidence.document).joinedload(Document.source), joinedload(Evidence.source))
        .filter(Evidence.investigation_id == investigation_id)
        .order_by(Evidence.collected_at.desc(), Evidence.id.desc())
        .all()
    )


def load_case_findings(session: Session, investigation_id: int) -> List[AnalyticFinding]:
    return (
        session.query(AnalyticFinding)
        .filter(AnalyticFinding.investigation_id == investigation_id)
        .order_by(AnalyticFinding.id.asc())
        .all()
    )


def evidence_doc_records(evidence_items: Sequence[Evidence]) -> List[Dict[str, Any]]:
    """Plain records of evidence-linked documents (one per document) for the canvases."""
    seen = set()
    out = []
    for ev in evidence_items:
        d = ev.document
        if d is None or d.id in seen:
            continue
        seen.add(d.id)
        out.append({
            "id": d.id,
            "document_id": d.id,
            "evidence_id": ev.evidence_id,
            "author": d.author or "unknown",
            "text": d.text or "",
            "platform": d.platform,
            "published_at": d.publication_timestamp,
            "metadata": {},
        })
    return out


# =============================================================================
# Canvases
# =============================================================================

def render_canvas_network(doc_records: List[Dict[str, Any]], active_inv: Investigation) -> None:
    from app.network.communities import detect_communities
    from app.network.graph_builder import build_network_graph

    if not doc_records:
        render_empty_state("No network data in this case", "Attach evidence linked to authored documents to build the entity graph.", "🕸️")
        return
    G = build_network_graph(doc_records, min_edge_weight=1)
    if len(G) == 0:
        render_empty_state("No relational structure", "Evidence-linked documents contain no mentions or co-occurrences.", "🕸️")
        return

    truncated = False
    if len(G) > MAX_GRAPH_NODES:
        keep = sorted(G.nodes(), key=lambda n: G.degree(n), reverse=True)[:MAX_GRAPH_NODES]
        G = G.subgraph(keep).copy()
        truncated = True

    nodes_by_degree = sorted(G.nodes(), key=lambda n: (-G.degree(n), str(n)))
    c1, c2, c3 = st.columns([3, 2, 4])
    with c1:
        layout_mode = st.selectbox("Layout", ["Force-directed", "Circular", "Kamada-Kawai"], key="ws_net_layout")
    with c2:
        ego = st.checkbox("1-hop ego view", value=False, key="ws_net_ego")
    with c3:
        selected = st.session_state.get("selected_network_node")
        idx = nodes_by_degree.index(selected) if selected in nodes_by_degree else 0
        focus = st.selectbox("Focus entity", nodes_by_degree, index=idx, key=f"ws_net_focus_{active_inv.id}")

    if focus and st.session_state.get("selected_network_node") != focus:
        if st.button(f"🎯 Inspect @{focus}", key="ws_btn_focus_node", use_container_width=True):
            set_selected_network_node(st.session_state, focus)
            st.rerun()

    G_r = G.subgraph([focus] + list(G.neighbors(focus))).copy() if (ego and focus in G) else G
    communities = detect_communities(G_r).get("node_to_community", {})

    if layout_mode == "Circular":
        pos = nx.circular_layout(G_r)
    elif layout_mode == "Kamada-Kawai" and len(G_r) > 1:
        try:
            pos = nx.kamada_kawai_layout(G_r)
        except Exception:
            pos = nx.spring_layout(G_r, k=0.4, iterations=35, seed=42)
    else:
        pos = nx.spring_layout(G_r, k=0.4, iterations=35, seed=42)

    ns = network_style()
    palette = ns["categorical"]
    edge_x, edge_y = [], []
    for u, v in G_r.edges():
        if u in pos and v in pos:
            edge_x += [pos[u][0], pos[v][0], None]
            edge_y += [pos[u][1], pos[v][1], None]
    traces = [go.Scatter(
        x=edge_x, y=edge_y, mode="lines", hoverinfo="none", showlegend=False,
        line=dict(width=1.1, color=ns["edge_color"]), opacity=ns["edge_opacity"],
    )]

    highlight = st.session_state.get("selected_network_node") or focus
    if highlight in pos:
        hx, hy = pos[highlight]
        traces.append(go.Scatter(
            x=[hx], y=[hy], mode="markers", hoverinfo="skip", showlegend=False,
            marker=dict(size=46, color=ns["focus_halo"], line=dict(width=0)),
        ))

    by_comm: Dict[int, List[Any]] = {}
    for n in G_r.nodes():
        by_comm.setdefault(int(communities.get(n, 0)), []).append(n)
    small = len(G_r) < 15
    for ci, (comm, members) in enumerate(sorted(by_comm.items())):
        color = palette[ci % len(palette)]
        traces.append(go.Scatter(
            x=[pos[n][0] for n in members],
            y=[pos[n][1] for n in members],
            mode="markers+text",
            name=f"Community {comm + 1} ({len(members)})",
            text=[f"@{esc(n)}" if (n == highlight or small or G_r.degree(n) >= 2) else "" for n in members],
            textposition="top center",
            textfont=dict(color=ns["node_label"], size=9),
            hovertext=[f"@{esc(n)}<br>community {comm + 1}<br>degree {G_r.degree(n)}" for n in members],
            hoverinfo="text",
            marker=dict(
                size=[max(12 + 3 * G_r.degree(n), 24 if n == highlight else 0) for n in members],
                color=color,
                line=dict(
                    width=[3 if n == highlight else 1.2 for n in members],
                    color=[ns["focus_ring"] if n == highlight else ns["node_outline"] for n in members],
                ),
            ),
        ))

    fig = go.Figure(traces)
    fig.update_layout(
        title=dict(text=f"Entity graph · {G_r.number_of_nodes()} nodes · {G_r.number_of_edges()} edges", font=dict(size=12)),
        showlegend=True,
        legend=dict(orientation="h", yanchor="top", y=-0.02, x=0, title=dict(text="Communities (computed) ")),
        margin=dict(b=10, l=10, r=10, t=34),
        xaxis=dict(showgrid=False, zeroline=False, showticklabels=False),
        yaxis=dict(showgrid=False, zeroline=False, showticklabels=False),
        height=420,
    )
    style_plotly_figure(fig)
    st.plotly_chart(fig, width="stretch", key="ws_net_chart")
    st.caption(
        f"Built from {len(doc_records)} evidence-linked document(s) in case #{active_inv.id}"
        + (f"; showing the {MAX_GRAPH_NODES} highest-degree nodes" if truncated else "")
        + ". Connectivity and community membership are computed; they do not establish coordination, intent or automation."
    )


def render_canvas_propagation(doc_records: List[Dict[str, Any]], active_inv: Investigation) -> None:
    from app.network.propagation import analyze_cross_platform_propagation

    if not doc_records:
        render_empty_state("No propagation data in this case", "Attach evidence with timestamps on two or more platforms.", "🌊")
        return
    prop = analyze_cross_platform_propagation(doc_records)
    sankey = prop.get("sankey_data", {}) or {}
    nodes, links = sankey.get("nodes", []), sankey.get("links", [])
    first_ts = prop.get("first_observed_timestamp")
    render_kpi_grid([
        kpi_html("First observed on", prop.get("first_observed_platform") or "n/a", "earliest publication in case", kind="observed"),
        kpi_html("First timestamp", (first_ts or "n/a")[:16], "publication time, UTC", kind="observed", accent="var(--accent-teal)"),
        kpi_html("Fastest growing", prop.get("fastest_growing_platform") or "n/a", "relative volume", kind="computed", accent="var(--accent-amber)"),
        kpi_html("Platform hops", len(links), "observed order, not transmission", kind="computed", accent="var(--accent-purple)"),
    ])
    if nodes and links:
        palette = categorical_colors()
        ns = network_style()
        fig = go.Figure(go.Sankey(
            node=dict(
                pad=15, thickness=16, line=dict(color=ns["node_outline"], width=1.0),
                label=[esc(n.get("name", "")) for n in nodes],
                color=[palette[i % len(palette)] for i in range(len(nodes))],
            ),
            link=dict(
                source=[l["source"] for l in links], target=[l["target"] for l in links],
                value=[l["value"] for l in links], color=ns["focus_halo"],
            ),
        ))
        fig.update_layout(height=260, margin=dict(l=10, r=10, t=10, b=10))
        style_plotly_figure(fig)
        st.plotly_chart(fig, width="stretch", key="ws_prop_sankey")
        options = {
            f"{l['source_name']} → {l['target_name']} (+{l['lag_hours']} h, {l['value']} docs)": l for l in links
        }
        label = st.selectbox("Inspect platform transition", list(options.keys()), key="ws_prop_link_sel")
        if st.button("🎯 Inspect transition", key="ws_btn_inspect_trans", use_container_width=True):
            set_selected_propagation_event(st.session_state, dict(options[label]))
            st.rerun()
    else:
        st.info("Only one platform is represented; no cross-platform transitions can be computed.")
    st.caption(
        f"{len(doc_records)} evidence-linked document(s). Order reflects publication timestamps in collected material; "
        "it does not establish that content travelled from one platform to another."
    )


def render_canvas_geospatial(doc_records: List[Dict[str, Any]], active_inv: Investigation) -> None:
    from app.osint.geolocation import extract_geospatial_features

    features = extract_geospatial_features(doc_records) if doc_records else []
    if not features:
        render_empty_state("No places mentioned", "Evidence-linked documents contain no coordinates or gazetteer place names.", "🗺️")
        return
    loci: Dict[Any, Dict[str, Any]] = {}
    for f in features:
        k = (round(f["lat"], 3), round(f["lon"], 3), f["name"])
        rec = loci.setdefault(k, {
            "name": f["name"], "lat": f["lat"], "lon": f["lon"], "location_type": f.get("location_type"),
            "country": f.get("country"), "region": f.get("region"), "observations": 0, "evidence_ids": [],
        })
        rec["observations"] += 1
        if f.get("evidence_id") and f["evidence_id"] not in rec["evidence_ids"]:
            rec["evidence_ids"].append(f["evidence_id"])
    unique = list(loci.values())

    c1, c2 = st.columns([5, 5])
    with c1:
        proj = st.selectbox("Projection", ["Natural Earth", "Orthographic", "Equirectangular"], key="ws_geo_proj")
    with c2:
        options = {f"{l['name']} ({l['observations']} mention(s))": l for l in unique}
        chosen = st.selectbox("Focus place", list(options.keys()), key="ws_geo_locus_sel")
    if chosen and st.button(f"🎯 Inspect {options[chosen]['name']}", key="ws_btn_inspect_locus", use_container_width=True):
        set_selected_geo_feature(st.session_state, dict(options[chosen]))
        st.rerun()

    ns = network_style()
    fig = go.Figure(go.Scattergeo(
        lat=[l["lat"] for l in unique], lon=[l["lon"] for l in unique],
        mode="markers+text",
        text=[esc(l["name"].split(" (")[0]) for l in unique],
        hovertext=[f"{esc(l['name'])}<br>{l['observations']} mention(s)" for l in unique],
        hoverinfo="text",
        textposition="top center", textfont=dict(size=10, color=ns["node_label"]),
        marker=dict(size=[10 + 2 * l["observations"] for l in unique], color=categorical_colors()[0],
                    line=dict(width=1.5, color=ns["node_outline"])),
    ))
    fig.update_geos(projection_type={"Natural Earth": "natural earth", "Orthographic": "orthographic"}.get(proj, "equirectangular"))
    fig.update_layout(margin=dict(l=5, r=5, t=10, b=5), height=340)
    style_plotly_figure(fig)
    st.plotly_chart(fig, width="stretch", key="ws_geo_map")
    st.caption("Places are mentioned in text (gazetteer/coordinate extraction). A mention is not a verified physical location.")


def render_canvas_findings(session: Session, active_inv: Investigation, findings: Sequence[AnalyticFinding], user: Any) -> None:
    from app.auth.rbac import can_validate_findings
    from app.investigations.workflow import approve_and_validate_finding, revoke_finding_validation

    if not findings:
        render_empty_state("No findings recorded", "Use the AI tab in the right panel to draft a synthesis, then save it as a finding for review.", "📑")
        return
    can_val = bool(user is not None and can_validate_findings(user))
    validated = sum(1 for f in findings if f.analyst_validated)
    md(
        f'<div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:8px;">'
        f'{status_badge_html("validated", f"{validated} validated")}'
        f'{status_badge_html("draft", f"{len(findings) - validated} require validation")}</div>'
    )
    if not can_val:
        st.caption("Validation and revocation require an administrator account; the buttons are disabled for your role.")
    for f in findings:
        cites = f.get_evidence_ids()
        chips = " ".join(render_citation_chip(c) for c in cites) or '<span style="color: var(--text-dim);">none</span>'
        method = f.methodology or ""
        ai_badge = status_badge_html("interpreted", "AI-drafted") if "AI" in method else ""
        md(f"""
        <div class="evid-card" style="border-left-color: {'var(--success-emerald)' if f.analyst_validated else 'var(--accent-amber)'};">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
                <span style="font-weight:800; color: var(--text-primary); font-size:0.88rem;">Finding #{esc(f.id)}</span>
                <span style="display:flex; gap:6px;">{ai_badge}{finding_status_html(bool(f.analyst_validated))}</span>
            </div>
            <div class="excerpt">{rich_text_html(f.finding)}</div>
            <div style="font-size:0.72rem; color: var(--text-muted);" class="mono">
                CONFIDENCE <strong style="color: var(--accent-cyan);">{esc(f.confidence)}</strong> · METHOD {esc(method or 'n/a')} · CITATIONS {chips}
            </div>
        </div>
        """)
        if not f.analyst_validated:
            if st.button(f"✅ Validate finding #{f.id}", key=f"ws_val_f_{f.id}", type="primary", disabled=not can_val,
                         help=None if can_val else "Administrator privileges required to validate findings."):
                _, ok, msg = approve_and_validate_finding(session, active_inv.id, f.id, user=user)
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()
        else:
            if st.button(f"↩️ Revoke validation #{f.id}", key=f"ws_rev_f_{f.id}", disabled=not can_val,
                         help=None if can_val else "Administrator privileges required to revoke finding validation."):
                _, ok, msg = revoke_finding_validation(session, active_inv.id, f.id, user=user)
                (st.info if ok else st.error)(msg)
                if ok:
                    st.rerun()


# =============================================================================
# Inspector
# =============================================================================

def integrity_badges_html(integrity: Dict[str, Any], synthetic_doc: bool) -> str:
    hs = integrity.get("hash_status", "unavailable")
    xs = integrity.get("excerpt_status", "unavailable")
    if hs == "verified":
        hb = status_badge_html("validated", "hash verified")
    elif hs == "mismatch" and synthetic_doc:
        hb = status_badge_html("synthetic", "synthetic fixture hash scheme")
    elif hs == "mismatch":
        hb = status_badge_html("unsupported", "hash mismatch")
    elif hs == "erased":
        hb = status_badge_html("not_established", "source erased on request")
    else:
        hb = status_badge_html("not_established", "hash unavailable")
    xb = {
        "exact": status_badge_html("validated", "excerpt in source"),
        "normalized": status_badge_html("validated", "excerpt in source (normalized)"),
        "not_found": status_badge_html("unsupported", "excerpt not in source"),
        "erased": status_badge_html("not_established", "excerpt erased"),
    }.get(xs, status_badge_html("not_established", "excerpt unchecked"))
    return f'<div style="display:flex; gap:6px; flex-wrap:wrap; margin:6px 0;">{hb}{xb}</div>'


def render_inspector(session: Session, active_inv: Investigation, case_doc_ids: Sequence[int], findings: Sequence[AnalyticFinding]) -> None:
    sel_ev = st.session_state.get("selected_evidence_id")
    sel_node = st.session_state.get("selected_network_node")
    sel_geo = st.session_state.get("selected_geo_feature")
    sel_prop = st.session_state.get("selected_propagation_event")
    available = [
        lbl for lbl, present in (
            ("📁 Evidence", sel_ev), ("🕸️ Node", sel_node), ("🗺️ Place", sel_geo), ("🌊 Transition", sel_prop)
        ) if present
    ]
    if not available:
        render_empty_state(
            "Inspector idle",
            "Press 🎯 Inspect on a dossier item, or select an entity, place or platform transition in the canvas.",
            "🔍",
        )
        return
    mode_map = {"EVIDENCE": "📁 Evidence", "NETWORK_NODE": "🕸️ Node", "GEO_FEATURE": "🗺️ Place", "PROPAGATION_EVENT": "🌊 Transition"}
    desired = mode_map.get(st.session_state.get("inspector_active_mode"))
    focus = available[0]
    if len(available) > 1:
        focus = st.radio("Inspect", available, index=available.index(desired) if desired in available else 0,
                         horizontal=True, key="ws_inspector_focus", label_visibility="collapsed")
    if focus == "📁 Evidence":
        render_evidence_inspector(session, active_inv, sel_ev, findings)
    elif focus == "🕸️ Node":
        render_network_node_inspector(session, active_inv, sel_node, case_doc_ids)
    elif focus == "🗺️ Place":
        render_geo_locus_inspector(sel_geo)
    else:
        render_propagation_inspector(sel_prop)


def render_evidence_inspector(session: Session, active_inv: Investigation, evidence_id: str, findings: Sequence[AnalyticFinding]) -> None:
    prov = get_evidence_provenance(session, evidence_id)
    if not prov:
        render_callout(f"Evidence {evidence_id} was not found in the registry.", kind="warning")
        return
    owner = prov.get("investigation_id")
    if owner is not None and owner != active_inv.id:
        render_callout(
            f"{evidence_id} is not attached to case #{active_inv.id}; its details are not shown in this workspace.",
            kind="danger", title="Outside case scope.",
        )
        if st.button("✕ Clear evidence focus", key="ws_clr_ev_focus", use_container_width=True):
            st.session_state["selected_evidence_id"] = None
            st.rerun()
        return
    attach_badge = (
        status_badge_html("success", f"attached to case #{active_inv.id}") if owner == active_inv.id
        else status_badge_html("warning", "unattached catalog evidence — not citable for this case")
    )
    doc = None
    if prov.get("document_id"):
        doc = session.query(Document).options(joinedload(Document.source)).filter_by(id=prov["document_id"]).first()
    synthetic_doc = bool(doc is not None and is_synthetic_document(doc))
    integrity = verify_evidence_integrity(session, evidence_id)
    citing = [f for f in findings if evidence_id in f.get_evidence_ids()]

    md(f'<div style="display:flex; gap:6px; flex-wrap:wrap; margin:6px 0;">{attach_badge}'
       f'{status_badge_html("synthetic") if synthetic_doc else ""}</div>')
    md(render_evidence_card_html(
        evidence_id, prov.get("excerpt") or "", prov, prov.get("evidence_type") or "text_excerpt",
        prov.get("analyst_notes"), scope_tag=f"case #{active_inv.id}" if owner == active_inv.id else "catalog",
    ))
    md(integrity_badges_html(integrity, synthetic_doc))
    if synthetic_doc and integrity.get("hash_status") == "mismatch":
        st.caption("Synthetic seed documents are hashed over text + counter + timestamp; this mismatch is expected and is not tampering.")
    with st.expander("Integrity check details", expanded=False):
        for m in integrity.get("messages", []):
            st.text(f"• {m}")
        st.caption(f"Checked {integrity.get('checked_at', '')}")
    md(
        '<div class="telemetry-box">CITING FINDINGS '
        + (" ".join(f'<span class="evid-chip">#{esc(f.id)}</span>' for f in citing) or "none")
        + f" · APPEARANCES {esc(prov.get('appearances_count', 1))}</div>"
    )
    if doc is not None:
        from app.ui.multilingual import is_multilingual_document, render_multilingual_content_view

        if is_multilingual_document(doc):
            render_multilingual_content_view(doc, excerpt=prov.get("excerpt"), key_prefix=f"ws_ev_insp_{evidence_id}")
    if st.button("✕ Clear evidence focus", key="ws_clr_ev_focus", use_container_width=True):
        st.session_state["selected_evidence_id"] = None
        st.rerun()


def render_network_node_inspector(session: Session, active_inv: Investigation, node_id: str, case_doc_ids: Sequence[int]) -> None:
    ids = list(case_doc_ids)
    authored = (
        session.query(Document.id).filter(Document.author == node_id, Document.id.in_(ids)).all() if ids else []
    )
    authored_ids = [r[0] for r in authored]
    tokens = sorted(
        r[0] for r in session.query(Evidence.evidence_id)
        .filter(Evidence.investigation_id == active_inv.id, Evidence.document_id.in_(authored_ids)).all()
    ) if authored_ids else []
    chips = " ".join(render_citation_chip(t) for t in tokens) or '<span style="color: var(--text-dim);">no case evidence authored by this account</span>'
    md(f"""
    <div class="neo-panel" style="border-left:3px solid var(--accent-teal);">
        <div style="font-size:1.02rem; font-weight:800; color: var(--accent-teal);">@{esc(node_id)}</div>
        <div class="telemetry-box" style="margin:6px 0;">
            <div>SCOPE <strong style="color: var(--text-secondary);">case #{esc(active_inv.id)} evidence-linked documents</strong></div>
            <div>AUTHORED DOCUMENTS IN CASE <strong style="color: var(--accent-cyan);">{len(authored_ids)}</strong></div>
            <div>CASE EVIDENCE TOKENS <strong style="color: var(--success-emerald);">{len(tokens)}</strong></div>
        </div>
        <div>{chips}</div>
        <div style="font-size:0.72rem; color: var(--text-dim); margin-top:6px;">Node = account/entity string as recorded; identity is not verified.</div>
    </div>
    """)
    if st.button("✕ Clear node focus", key="ws_clr_node_focus", use_container_width=True):
        st.session_state["selected_network_node"] = None
        st.rerun()


def render_geo_locus_inspector(locus: Dict[str, Any]) -> None:
    ev_list = sorted(locus.get("evidence_ids") or [])
    chips = " ".join(render_citation_chip(t) for t in ev_list) or '<span style="color: var(--text-dim);">no linked evidence token</span>'
    try:
        lat, lon = float(locus.get("lat", 0.0)), float(locus.get("lon", 0.0))
    except (TypeError, ValueError):
        lat, lon = 0.0, 0.0
    md(f"""
    <div class="neo-panel" style="border-left:3px solid var(--accent-amber);">
        <div style="font-size:1.02rem; font-weight:800; color: var(--accent-amber);">{esc(locus.get('name', 'Place'))}</div>
        <div class="telemetry-box" style="margin:6px 0;">
            <div>LAT / LON <strong style="color: var(--text-primary);">{lat:.4f}°, {lon:.4f}°</strong></div>
            <div>TYPE <strong>{esc(locus.get('location_type') or 'n/a')}</strong> · {esc(locus.get('country') or 'n/a')} / {esc(locus.get('region') or 'n/a')}</div>
            <div>MENTIONS <strong style="color: var(--accent-cyan);">{esc(locus.get('observations', 1))}</strong></div>
        </div>
        <div>{chips}</div>
        <div style="font-size:0.72rem; color: var(--text-dim); margin-top:6px;">Mentioned in text; not a verified location.</div>
    </div>
    """)
    if st.button("✕ Clear place focus", key="ws_clr_geo_focus", use_container_width=True):
        st.session_state["selected_geo_feature"] = None
        st.rerun()


def render_propagation_inspector(event: Dict[str, Any]) -> None:
    md(f"""
    <div class="neo-panel" style="border-left:3px solid var(--accent-purple);">
        <div style="font-size:0.95rem; font-weight:800; color: var(--accent-purple);">
            <code>{esc(event.get('source_name'))}</code> → <code>{esc(event.get('target_name'))}</code>
        </div>
        <div class="telemetry-box" style="margin:6px 0;">
            <div>DOCUMENTS <strong style="color: var(--accent-cyan);">{esc(event.get('value'))}</strong></div>
            <div>OBSERVED LAG <strong style="color: var(--accent-amber);">+{esc(event.get('lag_hours'))} h</strong> (earliest publication on each platform)</div>
        </div>
        <div style="font-size:0.72rem; color: var(--text-dim);">Observed publication order — not evidence that content was transmitted between platforms.</div>
    </div>
    """)
    if st.button("✕ Clear transition focus", key="ws_clr_prop_focus", use_container_width=True):
        st.session_state["selected_propagation_event"] = None
        st.rerun()


# =============================================================================
# AI results (shared by Workspace AI tab and the AI Analyst page)
# =============================================================================

_AUDIT_LIST_KEYS = (
    "valid_citations", "invalid_citations", "unauthorized_citations", "invented_citations",
    "cross_investigation_citations", "uncited_observed_statements", "unregistered_references",
)


def ai_result_to_message(res: Dict[str, Any], question: str, scope_key: str) -> Dict[str, Any]:
    """Convert an ``AnalystAgent.answer_question`` result into a plain, session-safe message dict."""
    from app.ai.telemetry import format_authoritative_telemetry

    audit_raw = dict(res.get("citation_audit") or {})
    audit = {k: [str(x) for x in (audit_raw.get(k) or [])] for k in _AUDIT_LIST_KEYS}
    audit["was_sanitized"] = bool(audit_raw.get("was_sanitized"))
    audit["observed_fully_cited"] = bool(audit_raw.get("observed_fully_cited"))
    # Preserve the scope the citations were actually checked against; the footer badge reads it. Dropping it made
    # case-scoped answers display "citations checked against evidence registry (global scope)".
    audit["investigation_id"] = audit_raw.get("investigation_id")
    unreg = [
        {
            "reference_id": str(u.get("reference_id") or ""),
            "document_id": u.get("document_id"),
            "platform": str(u.get("platform") or ""),
            "author": str(u.get("author") or ""),
            "published_at": str(u.get("published_at") or ""),
            "excerpt": str(u.get("excerpt") or "")[:280],
            "is_synthetic": bool(u.get("is_synthetic")),
        }
        for u in (res.get("unregistered_context") or [])
        if isinstance(u, dict)
    ]
    try:
        tel = format_authoritative_telemetry(res)
    except Exception:
        tel = dict(res.get("routing_telemetry") or {})
    return {
        "role": "assistant",
        "question": question,
        "scope_key": scope_key,
        "investigation_id": res.get("investigation_id"),
        "synthesis": str(res.get("synthesis") or ""),
        "audit": audit,
        "unregistered_context": unreg,
        "scope_label": str(res.get("scope_label") or ""),
        "contains_synthetic_data": bool(res.get("contains_synthetic_data")),
        "evidence_count": len(res.get("retrieved_evidence") or []),
        "tool_used": res.get("tool_used"),
        "provider": str(tel.get("service") or res.get("provider_name") or "unknown"),
        "model": str(tel.get("model") or res.get("model_used") or "unknown"),
        "route": str(tel.get("route_badge") or tel.get("route") or res.get("route") or "n/a"),
        "runtime": str(tel.get("runtime") or res.get("runtime") or "n/a"),
        "latency_ms": float(res.get("latency_ms") or 0.0),
        "success": bool(res.get("success", True)),
        "error": str(res.get("error") or "") or None,
        "routing_telemetry": tel,
    }


def _redact_provider_error(error: Any) -> str:
    """
    Remove credentials from a provider/gateway error before it is stored in session history or shown.

    Covers URL-borne keys (``?key=...``), bearer tokens and ``api_key=`` fragments via the platform log
    redactor, plus any configured provider key supplied verbatim (including keys the pattern cannot recognise).
    """
    from app.core.config import settings
    from app.core.logging import redact_text

    text = redact_text(str(error))
    for name in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_CLOUD_API_KEY", "OPENAI_COMPAT_API_KEY", "NVIDIA_API_KEY"):
        key = getattr(settings, name, "") or ""
        if len(key) > 5 and key in text:
            text = text.replace(key, "[REDACTED]")
    return text


def ai_failure_message(question: str, scope_key: str, error: str, investigation_id: Optional[int]) -> Dict[str, Any]:
    error = _redact_provider_error(error)
    return {
        "role": "assistant", "question": question, "scope_key": scope_key, "investigation_id": investigation_id,
        "synthesis": "", "audit": {k: [] for k in _AUDIT_LIST_KEYS}, "unregistered_context": [],
        "scope_label": "", "contains_synthetic_data": False, "evidence_count": 0, "tool_used": None,
        "provider": "n/a", "model": "n/a", "route": "n/a", "runtime": "n/a", "latency_ms": 0.0,
        "success": False, "error": error, "routing_telemetry": {},
    }


def render_ai_message(session: Session, msg: Dict[str, Any], key_prefix: str, show_provenance: bool = True) -> None:
    """Render a stored AI message: escaped output block + audit details + provenance."""
    if not msg.get("success", True):
        render_callout(
            f"The AI provider did not return a usable answer ({msg.get('error') or 'unknown error'}). "
            "Nothing was saved. Retry, or check provider settings (the offline MockProvider is the default).",
            kind="warning", title="AI request failed.",
        )
        if not msg.get("synthesis"):
            return
    if msg.get("contains_synthetic_data"):
        render_callout("The context for this answer includes synthetic fixture data.", kind="synthetic", title="Synthetic data.")
    audit = msg.get("audit") or {}
    valid = audit.get("valid_citations") or []
    md(render_ai_output_html(
        msg.get("synthesis", ""), provider=msg.get("provider", ""), model=msg.get("model", ""),
        latency_ms=msg.get("latency_ms"), citations=valid, audit=audit, scope_label=msg.get("scope_label") or None,
    ))

    excluded = audit.get("invalid_citations") or []
    uncited = audit.get("uncited_observed_statements") or []
    unreg = msg.get("unregistered_context") or []
    unreg_refs = audit.get("unregistered_references") or []
    if excluded:
        reasons = []
        for tok in excluded:
            why = (
                "belongs to another investigation" if tok in (audit.get("cross_investigation_citations") or [])
                else "not supplied in this scope" if tok in (audit.get("unauthorized_citations") or [])
                else "does not exist in the registry" if tok in (audit.get("invented_citations") or [])
                else "rejected"
            )
            reasons.append(f'<li>{render_citation_chip(tok)} <span style="color: var(--text-dim);">{esc(why)}</span></li>')
        md(f'<div class="callout danger" role="note"><span class="i" aria-hidden="true">⛔</span><div><b>Excluded citations</b> '
           f'(replaced in the text with “unsupported reference excluded”):<ul style="margin:4px 0 0 0;">{"".join(reasons)}</ul></div></div>')
    if uncited:
        items = "".join(f"<li>{esc(s)}</li>" for s in uncited[:12])
        md(f'<div class="callout warning" role="note"><span class="i" aria-hidden="true">⚠</span><div><b>Observed statements without a valid citation</b> '
           f'— treat as NOT ESTABLISHED until sourced:<ul style="margin:4px 0 0 0;">{items}</ul></div></div>')
    if unreg or unreg_refs:
        with st.expander(f"Unregistered context — not evidence ({len(unreg) or len(unreg_refs)})", expanded=False):
            st.caption("DOC-n references are in-scope documents without an evidence token. They informed the draft but cannot be cited; register them in the Evidence locker first.")
            if unreg:
                for u in unreg:
                    md(f'<div class="telemetry-box" style="margin-bottom:6px;">'
                       f'{status_badge_html("not_established", "unregistered context — not evidence")} '
                       f'<strong>{esc(u["reference_id"])}</strong> · {esc(u["platform"])} · @{esc(u["author"])} · {esc(u["published_at"])}'
                       f'{" " + status_badge_html("synthetic") if u.get("is_synthetic") else ""}'
                       f'<div style="margin-top:4px; color: var(--text-muted);">{esc(u["excerpt"])}</div></div>')
            else:
                md(" ".join(status_badge_html("not_established", f"{r} · unregistered context — not evidence") for r in unreg_refs))

    if show_provenance and valid:
        with st.expander(f"Cited evidence provenance ({len(valid)})", expanded=False):
            for tok in valid[:20]:
                prov = get_evidence_provenance(session, tok)
                if not prov:
                    st.caption(f"{tok}: provenance unavailable")
                    continue
                md(render_evidence_card_html(
                    tok, prov.get("excerpt") or "", prov, prov.get("evidence_type") or "text_excerpt",
                    prov.get("analyst_notes"),
                    scope_tag=f"case #{prov['investigation_id']}" if prov.get("investigation_id") else "catalog",
                ))
    tel = msg.get("routing_telemetry") or {}
    if tel:
        with st.expander("Routing telemetry", expanded=False):
            st.json(tel)
