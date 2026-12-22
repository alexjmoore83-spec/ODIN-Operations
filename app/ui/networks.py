"""
Network view: link analysis of accounts, hashtags and domains.

Scoped to the authorized active investigation (or an explicitly labelled global catalog with
synthetic fixtures excluded). Graph metrics are computed once per (documents, min weight) and
cached; the rendered graph is bounded to the top-N nodes by degree with a
"showing N of M" note. All metrics are labelled COMPUTED; structural position is never
presented as intent. The coordination panel shows *indicators* (similarity + timing) that
require analyst review and may include legitimate wire syndication.
"""

from __future__ import annotations

from typing import Any, Dict, List

import streamlit as st
from sqlalchemy.orm import Session

from app.normalization.entity_normalizer import normalize_account_handle
from app.ui.chart_kit import (
    build_network_figure,
    chart_caption,
    compute_coordination_indicators,
    compute_layout,
    compute_network_bundle,
    evidence_tokens_by_document,
    fmt_day,
    mono_chips_html,
    render_panel_title,
    render_scope_strip,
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

_METRICS = {
    "Degree centrality": "degree_c",
    "Betweenness centrality": "betweenness",
    "PageRank": "pagerank",
    "Eigenvector centrality": "eigenvector",
}
_LAYOUTS = {"Force-directed (spring)": "spring", "Circular": "circular", "Kamada-Kawai": "kamada_kawai"}


def render_networks_view(session: Session):
    theme_mode = get_theme_mode()
    render_workspace_header(
        title="Network & Link Analysis",
        subtitle="Accounts, hashtags and domains linked by co-occurrence in collected documents",
        badge="OSINT NETWORK ANALYSIS",
        eyebrow="ANALYSIS · NETWORKS",
    )

    scope = resolve_scope(session, "net", limit=800)
    ts = render_scope_strip(scope)
    if not scope.records:
        render_empty_state(
            "No documents in scope",
            f"Investigation #{scope.investigation_id} has no documents yet." if scope.mode == "case"
            else "The global catalog contains no non-synthetic documents.",
        )
        return

    platforms = sorted({r["platform"] for r in scope.records if r.get("platform")})
    with st.expander("Graph controls", expanded=True):
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            platform_filter = st.selectbox("Platform", ["All platforms"] + platforms, key=f"net_platform_{scope.key}")
        with c2:
            min_weight = st.slider("Minimum link weight", min_value=1, max_value=5, value=1, key=f"net_minw_{scope.key}",
                                   help="Links below this interaction count are removed before metrics are computed.")
        with c3:
            metric_label = st.selectbox("Node size", list(_METRICS.keys()), key=f"net_metric_{scope.key}")
        with c4:
            layout_label = st.selectbox("Layout", list(_LAYOUTS.keys()), key=f"net_layout_{scope.key}")
        c5, c6, c7 = st.columns([4, 4, 3])
        with c5:
            max_nodes = st.slider("Max nodes rendered (top by degree)", min_value=30, max_value=300, value=100,
                                  key=f"net_maxn_{scope.key}")
        with c6:
            focus_mode = st.selectbox("Focus filter", ["Full graph", "Selected entity + 1-hop neighbours", "Single community"],
                                      key=f"net_focusmode_{scope.key}")
        with c7:
            label_k = st.slider("Labelled nodes (top-k by size metric)", 0, 30, 10, key=f"net_labels_{scope.key}")

    records = [r for r in scope.records if platform_filter == "All platforms" or r["platform"] == platform_filter]
    bundle = compute_network_bundle(records, min_weight)
    nodes_all: Dict[str, Dict[str, Any]] = bundle["nodes"]
    if not nodes_all:
        render_empty_state(
            "No links in scope",
            "No mentions, shared hashtags or shared domains connect entities under the current filters.",
        )
        return

    by_degree = sorted(nodes_all, key=lambda n: (-nodes_all[n]["degree"], n))
    displayed = set(by_degree[:max_nodes])
    adjacency: Dict[str, List[str]] = {}
    for u, v, *_ in bundle["edges"]:
        adjacency.setdefault(u, []).append(v)
        adjacency.setdefault(v, []).append(u)

    sel_c1, sel_c2 = st.columns([6, 4])
    with sel_c1:
        focus_options = [n for n in by_degree if n in displayed]
        prev = st.session_state.get("selected_network_node")
        focus_node = st.selectbox(
            "Selected entity",
            focus_options,
            index=focus_options.index(prev) if prev in focus_options else 0,
            key=f"net_focus_node_{scope.key}",
        )
        st.session_state["selected_network_node"] = focus_node
    with sel_c2:
        comm_sizes: Dict[int, int] = {}
        for n in displayed:
            c = nodes_all[n]["community"]
            comm_sizes[c] = comm_sizes.get(c, 0) + 1
        comm_ids = sorted(comm_sizes, key=lambda c: (-comm_sizes[c], c))
        selected_comm = st.selectbox(
            "Community",
            comm_ids,
            format_func=lambda c: f"Community {c} · {comm_sizes[c]} nodes",
            key=f"net_comm_{scope.key}",
            disabled=focus_mode != "Single community",
        )

    if focus_mode.startswith("Selected") and focus_node:
        render_ids = {focus_node, *[n for n in adjacency.get(focus_node, [])]}
        render_ids = set(sorted(render_ids, key=lambda n: (n != focus_node, -nodes_all[n]["degree"], n))[:max_nodes])
    elif focus_mode == "Single community":
        render_ids = {n for n in displayed if nodes_all[n]["community"] == selected_comm}
    else:
        render_ids = displayed
    render_edges = [e for e in bundle["edges"] if e[0] in render_ids and e[1] in render_ids]
    render_nodes = {n: nodes_all[n] for n in render_ids}

    # --- KPIs ---------------------------------------------------------------------------
    render_kpi_grid([
        kpi_html("Entities rendered", f"{len(render_nodes):,} of {bundle['node_count']:,}", "top by degree", kind="computed"),
        kpi_html("Links rendered", f"{len(render_edges):,} of {bundle['edge_count']:,}", f"weight ≥ {min_weight}", kind="computed",
                 accent="var(--accent-teal)"),
        kpi_html("Communities", bundle["community_count"], f"modularity Q = {bundle['modularity']:.3f}", kind="computed",
                 accent="var(--accent-purple)"),
        kpi_html("Connected components", bundle["component_count"], f"largest: {bundle['largest_component']} nodes",
                 kind="computed", accent="var(--accent-blue)"),
        kpi_html("Documents analysed", f"{len(records):,}", platform_filter, kind="DB count", accent="var(--accent-amber)"),
    ])
    if bundle["node_count"] > len(displayed):
        render_callout(
            f"Showing {len(displayed)} of {bundle['node_count']} entities (top by degree). All metrics, communities "
            "and bridging scores are computed on the full graph, not on the rendered subset.",
            kind="info",
            title="Bounded graph",
        )
    if not bundle["is_connected"]:
        fallback = " The engine fell back to degree centrality for this graph." if bundle["eigenvector_fallback"] else ""
        render_callout(
            f"This graph has {bundle['component_count']} disconnected components ({bundle['isolates']} isolated nodes). "
            "Eigenvector centrality is not well defined on disconnected graphs: nodes outside the dominant component "
            "get near-zero scores, and the engine silently substitutes degree centrality when power iteration fails."
            + fallback + " Prefer degree, betweenness or PageRank here.",
            kind="warning" if metric_label.startswith("Eigenvector") else "info",
            title="Eigenvector centrality caveat",
        )

    # --- Graph --------------------------------------------------------------------------
    metric_key = _METRICS[metric_label]
    pos = compute_layout(list(render_nodes.keys()), render_edges, _LAYOUTS[layout_label])
    render_panel_title("Interaction graph", "computed", "COMPUTED")
    st.plotly_chart(
        build_network_figure(render_nodes, render_edges, pos, size_metric=metric_key, focus_node=focus_node,
                             theme_mode=theme_mode, label_top_k=label_k, metric_label=metric_label),
        width="stretch",
        key=f"net_graph_{scope.key}",
    )
    chart_caption(
        f"Node size = {metric_label.lower()} (full graph)",
        "colour = modularity community (largest 7 coloured; the rest grey)",
        "links = mentions, shared hashtags and shared domains in collected text",
        f"n = {len(records):,} documents, published {fmt_day(ts['pub_min'])} → {fmt_day(ts['pub_max'])}",
    )

    # --- Inspector ----------------------------------------------------------------------
    render_section_header("Entity inspector", "Structural position of the selected entity, with evidence from the current scope only")
    col_left, col_right = st.columns([5, 5])
    with col_left:
        render_panel_title("High-betweenness entities", "computed", "COMPUTED")
        if bundle["bridging"]:
            st.dataframe(
                [{
                    "Entity": b["node"],
                    "Type": b["node_type"],
                    "Betweenness": b["betweenness"],
                    "Degree (norm.)": b["degree"],
                    "Bridge index": b["bridging_index"],
                    "PageRank": b["pagerank"],
                } for b in bundle["bridging"]],
                width="stretch",
                hide_index=True,
            )
            st.caption("High betweenness means the entity lies on many shortest paths between others. It describes position, not role or intent.")
        else:
            st.info("Too few nodes to rank bridging positions.")
        with st.expander(f"Rendered links ({len(render_edges)})", expanded=False):
            st.dataframe(
                [{"Entity A": e[0], "Entity B": e[1], "Weight": e[2], "Relationship": ", ".join(e[3]),
                  "Documents": len(e[4])} for e in render_edges[:500]],
                width="stretch",
                hide_index=True,
            )
            if len(render_edges) > 500:
                st.caption(f"Showing 500 of {len(render_edges)} links.")

    with col_right:
        render_panel_title("Selected entity", "computed", "COMPUTED")
        if focus_node:
            nd = nodes_all[focus_node]
            neighbours = sorted(adjacency.get(focus_node, []), key=lambda n: -nodes_all[n]["degree"])
            # Evidence linkage: documents IN SCOPE authored by this account (previously a global
            # Document.author query that leaked other investigations' documents).
            authored = [r["id"] for r in records if normalize_account_handle(r.get("author") or "") == focus_node]
            tokens_map = evidence_tokens_by_document(session, authored, scope.investigation_id)
            tokens = sorted({t for ts_ in tokens_map.values() for t in ts_})
            chips = "".join(render_citation_chip(t) for t in tokens[:24]) or (
                '<span style="color: var(--text-dim);">No EVID tokens are attached to documents by this account in this scope.</span>'
            )
            st.markdown(
                clean_html(f"""
                <div class="neo-panel" style="border-left: 3px solid var(--accent-cyan); padding: 12px 14px;">
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px;">
                        <span style="font-size:1.05rem; font-weight:800; color: var(--accent-cyan); word-break: break-all;">{esc(focus_node)}</span>
                        {status_badge_html('info', nd['type'])}
                    </div>
                    <div class="telemetry-box" style="margin-bottom:10px;">
                        <div>COMMUNITY <strong style="color: var(--text-primary);">{esc(nd['community'])}</strong></div>
                        <div>LINKS <strong style="color: var(--text-primary);">{esc(nd['degree'])}</strong> · DEGREE (NORM.) {nd['degree_c']:.4f}</div>
                        <div>BETWEENNESS {nd['betweenness']:.4f} · PAGERANK {nd['pagerank']:.4f}</div>
                        <div>EIGENVECTOR {nd['eigenvector']:.4f}{' · ill-defined (disconnected graph)' if not bundle['is_connected'] else ''}</div>
                        <div>DOCUMENTS IN SCOPE AUTHORED <strong style="color: var(--text-primary);">{len(authored)}</strong> · MENTIONS/USES {esc(nd['doc_count'])}</div>
                    </div>
                    <div style="font-size:0.76rem; color: var(--text-secondary); margin-bottom:4px;">Connected entities ({len(neighbours)})</div>
                    <div>{mono_chips_html(neighbours, limit=10) or '<span style="color: var(--text-dim);">none</span>'}</div>
                    <div style="margin-top:10px; border-top:1px solid var(--border-subtle); padding-top:8px;">
                        <div style="font-size:0.72rem; color: var(--text-dim); margin-bottom:4px;">EVIDENCE TOKENS ({len(tokens)}) · {esc(scope.label)}</div>
                        <div>{chips}</div>
                    </div>
                </div>
                """),
                unsafe_allow_html=True,
            )

    # --- Coordination indicators ---------------------------------------------------------
    render_section_header(
        "Coordination indicators (similarity + timing): require analyst review",
        "Text similarity and posting-time co-occurrence across accounts. May include legitimate wire syndication.",
        badge="NOT A FINDING",
    )
    coord = compute_coordination_indicators(records)
    render_callout(
        "Coordination indicators (similarity + timing) require analyst review and may include legitimate wire "
        "syndication. On synthetic held-out validation (a split that was scored more than once, so not untouched), "
        "every wire-syndication control group (30/30) was flagged, account-level precision was 0.60 and recall about "
        "0.55, and groups that edited their copy below 0.80 Jaccard similarity were missed (heavy rewrites: 0/18). "
        "Identical text counts only when two accounts post it within 1 hour (a provisional, unvalidated setting); "
        "sources that declare a news or wire type are listed as syndication instead of as indicators, and sources "
        "with no declared type are NOT exempted. The full record set is scanned, and a truncated scan is disclosed. "
        "Accounts listed here co-occur in indicators. They are not identified "
        "as bots, adversaries or a coordinated operation.",
        kind="warning",
        title="Read before using",
    )
    ratings = coord.get("indicator_ratings") or {}
    raw = coord.get("raw_counts") or {}
    cc1, cc2 = st.columns([5, 5])
    with cc1:
        render_panel_title("Indicator summary", "computed", "COMPUTED")
        if ratings:
            st.dataframe(
                [
                    {"Indicator": "Identical / near-identical text", "Level": ratings.get("text_similarity"),
                     "Count": f"{raw.get('identical_text_clusters', 0)} identical clusters · {raw.get('near_identical_events', 0)} near-identical pairs"},
                    {"Indicator": "Posting within 300 s", "Level": ratings.get("temporal_synchronization"),
                     "Count": f"{raw.get('synchronized_pairs', 0)} account pairs"},
                    {"Indicator": "Shared URLs (≥ 3 accounts)", "Level": ratings.get("shared_urls"),
                     "Count": f"{raw.get('shared_target_urls', 0)} URLs"},
                    {"Indicator": "Shared hashtags (≥ 4 accounts)", "Level": ratings.get("common_hashtags"),
                     "Count": f"{raw.get('shared_hashtags', 0)} hashtags"},
                ],
                width="stretch",
                hide_index=True,
            )
            st.caption(f"Detector summary: {coord.get('overall_status', 'n/a')}. Human review is required.")
            if coord.get("records_without_valid_timestamp"):
                st.caption(f"{coord['records_without_valid_timestamp']} record(s) without a valid timestamp were excluded from timing checks.")
            if coord.get("scan_truncated"):
                st.warning("The pairwise scan reached its comparison budget and was truncated: some pairs were not compared.")
            excl = coord.get("exclusions") or {}
            if excl.get("syndication_exact_text_groups") or excl.get("syndication_near_identical_pairs"):
                st.caption(
                    f"Listed as syndication, not as indicators: {excl.get('syndication_exact_text_groups', 0)} identical-text group(s) and "
                    f"{excl.get('syndication_near_identical_pairs', 0)} near-identical pair(s) between sources that declare a news/wire type."
                )
            if excl.get("identical_text_time_unknown"):
                st.caption(
                    f"{excl['identical_text_time_unknown']} identical-text group(s) have no usable timestamp: shown for review, "
                    "not counted as indicators (timing cannot be assessed)."
                )
            if excl.get("identical_text_outside_window"):
                st.caption(f"{excl['identical_text_outside_window']} identical-text group(s) fell outside the 1-hour window and were not counted.")
        else:
            st.info(coord.get("overall_status", "Insufficient data to evaluate indicators."))
    with cc2:
        accounts = sorted(coord.get("participating_accounts") or [])
        render_panel_title(f"Accounts co-occurring in indicators ({len(accounts)})", "not_established", "REVIEW")
        if accounts:
            st.markdown(mono_chips_html(accounts, limit=30), unsafe_allow_html=True)
        else:
            st.caption("No account met the similarity or timing thresholds.")
        events = coord.get("sample_coordination_events") or []
        if events:
            st.dataframe(
                [{"Account A": e.get("author_a"), "Account B": e.get("author_b"), "Δt (s)": e.get("time_delta_sec"),
                  "Jaccard similarity": e.get("similarity"), "Text sample": e.get("text_sample")} for e in events],
                width="stretch",
                hide_index=True,
            )

    # --- Boundary ---------------------------------------------------------------------
    render_callout(
        "Degree, betweenness, PageRank and eigenvector centrality describe structural position within collected "
        "public text. High centrality does not establish coordinated operation, adversarial intent, bot status or "
        "attribution without independent corroboration. Links come from text co-occurrence, which can include "
        "quoting, replying critically and news coverage.",
        kind="info",
        title="Topological metrics and analytical boundary",
    )
