"""
Geospatial view.

Plots only locations that are actually present in the data, labelled by method:

* **Explicit coordinates**: a decimal latitude/longitude pair written in the text. By default,
  integer pairs such as "12, 30" are excluded because they are usually not coordinates.
* **Gazetteer heuristic**: a place name matched against a small reference gazetteer and
  plotted at that place's fixed reference point. This is approximate and never the event location.

If no record has either, the page shows an honest empty state and plots nothing. Data comes
from the authorized active investigation (evidence excerpts or documents) or the explicitly
labelled global catalog (synthetic fixtures excluded). Evidence lookups use single IN queries.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

import streamlit as st
from sqlalchemy.orm import Session

from app.database.models import Document, Evidence
from app.investigations.scoping import (
    exclude_synthetic_documents,
    get_investigation_documents,
    get_operational_catalog_documents,
    is_synthetic_investigation,
)
from app.ui.chart_kit import (
    AnalysisScope,
    GLOBAL_SCOPE_LABEL,
    build_geo_figure,
    build_stacked_outcome_bar,
    chart_caption,
    docs_to_records,
    evidence_tokens_by_document,
    fmt_day,
    is_text_marked_synthetic,
    iso_utc,
    compute_geo_features,
    render_panel_title,
    render_scope_strip,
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
from app.ui.context import get_active_investigation, get_ui_user
from app.ui.theme import get_theme_mode

DOC_LIMIT = 800
_PROJECTIONS = {
    "Natural Earth (2D)": "natural earth",
    "Orthographic (globe)": "orthographic",
    "Equirectangular": "equirectangular",
}
_SRC_EVIDENCE = "Case evidence excerpts (EVID-linked)"
_SRC_DOCS = "Case documents (full text)"


def _case_evidence_records(session: Session, investigation_id: int) -> List[Dict[str, Any]]:
    """Evidence excerpts of ONE investigation with their documents, in a single joined query."""
    rows = (
        session.query(Evidence, Document)
        .outerjoin(Document, Evidence.document_id == Document.id)
        .filter(Evidence.investigation_id == investigation_id)
        .order_by(Evidence.id.desc())
        .all()
    )
    return [
        {
            "evidence_id": str(ev.evidence_id),
            "document_id": int(ev.document_id) if ev.document_id else None,
            "text": str(ev.excerpt or ""),
            "author": str(doc.author) if doc else "unknown",
            "platform": str(doc.platform) if doc else "unknown",
            "published_at": iso_utc(doc.publication_timestamp) if doc else None,
            "collected_at": iso_utc(ev.collected_at),
        }
        for ev, doc in rows
    ]


def _docs_as_geo_records(docs_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {"document_id": r["id"], "evidence_id": None, "text": r["text"], "author": r["author"],
         "platform": r["platform"], "published_at": r["published_at"], "collected_at": r["collected_at"]}
        for r in docs_records
    ]


def _aggregate_loci(features: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[Tuple[float, float, str], Dict[str, Any]] = {}
    for f in features:
        key = (round(f["lat"], 3), round(f["lon"], 3), f["name"])
        locus = grouped.setdefault(key, {
            "name": f["name"], "lat": f["lat"], "lon": f["lon"], "location_type": f["location_type"],
            "country": f["country"], "region": f["region"], "method": f["method"], "basis": f["basis"],
            "observations": 0, "evidence_ids": set(), "document_ids": set(), "platforms": set(), "samples": [],
        })
        locus["observations"] += 1
        if f.get("evidence_id"):
            locus["evidence_ids"].add(f["evidence_id"])
        if f.get("document_id"):
            locus["document_ids"].add(f["document_id"])
        if f.get("platform"):
            locus["platforms"].add(f["platform"])
        if len(locus["samples"]) < 4 and f.get("excerpt"):
            locus["samples"].append({"excerpt": f["excerpt"], "evidence_id": f.get("evidence_id"),
                                     "document_id": f.get("document_id"), "author": f.get("author"),
                                     "platform": f.get("platform"), "timestamp": f.get("timestamp")})
    return sorted(grouped.values(), key=lambda l: (-l["observations"], l["name"]))


def render_geospatial_view(session: Session):
    theme_mode = get_theme_mode()
    render_workspace_header(
        title="Geospatial Mentions",
        subtitle="Places and coordinates mentioned in collected text, plotted only where the data contains them",
        badge="OSINT GEOSPATIAL",
        eyebrow="ANALYSIS · GEOSPATIAL",
    )

    requested_id = st.session_state.get("active_investigation_id")
    inv = get_active_investigation(session)
    access_note = None
    if requested_id and inv is None:
        access_note = "The requested investigation is not accessible to your account. Showing the global catalog instead."

    with st.expander("Map controls", expanded=True):
        c1, c2, c3 = st.columns(3)
        with c1:
            if inv is not None:
                source = st.selectbox("Data source", [_SRC_EVIDENCE, _SRC_DOCS, GLOBAL_SCOPE_LABEL], key=f"geo_source_{inv.id}")
            else:
                source = GLOBAL_SCOPE_LABEL
                st.selectbox("Data source", [GLOBAL_SCOPE_LABEL], key="geo_source_global", disabled=True)
        with c2:
            method_filter = st.selectbox("Location method", ["All methods", "Explicit coordinates only", "Gazetteer matches only"],
                                         key="geo_method_filter")
        with c3:
            projection_label = st.selectbox("Projection", list(_PROJECTIONS.keys()), key="geo_projection")
        include_integer_pairs = st.checkbox(
            "Include integer number pairs parsed as coordinates (for example '12, 30'; usually not locations)",
            value=False,
            key="geo_include_int_pairs",
        )

    # --- Records for the chosen, authorized scope ---------------------------------------
    unit = "documents"
    if inv is not None and source == _SRC_EVIDENCE:
        records = _case_evidence_records(session, inv.id)
        total = len(records)
        unit = "evidence excerpts"
    elif inv is not None and source == _SRC_DOCS:
        docs = get_investigation_documents(session, inv.id)
        total = len(docs)
        records = _docs_as_geo_records(docs_to_records(docs[:DOC_LIMIT]))
    else:
        docs = [d for d in get_operational_catalog_documents(session, limit=DOC_LIMIT, user=get_ui_user(), enforce_visibility=True) if not is_text_marked_synthetic(d)]
        try:
            total = exclude_synthetic_documents(session.query(Document)).count()
        except Exception:
            total = len(docs)
        records = _docs_as_geo_records(docs_to_records(docs))
    in_case = inv is not None and source != GLOBAL_SCOPE_LABEL
    scope = AnalysisScope(
        mode="case" if in_case else "global",
        investigation_id=inv.id if in_case else None,
        investigation_title=(inv.title or "") if in_case else "",
        is_synthetic=bool(in_case and is_synthetic_investigation(inv)),
        label=f"Investigation #{inv.id}" if in_case else GLOBAL_SCOPE_LABEL,
        records=[{**r, "id": r.get("document_id")} for r in records],
        total_available=max(total, len(records)),
        limit=DOC_LIMIT,
        access_note=access_note,
    )
    render_scope_strip(scope, unit=unit)
    if not records:
        render_empty_state(
            f"No {unit} in scope",
            f"Investigation #{inv.id} has no {unit} for this data source." if in_case
            else "The global catalog contains no non-synthetic documents.",
            icon="🗺️",
        )
        return

    # --- Extraction (cached) and honest filtering ---------------------------------------
    features = compute_geo_features(records)
    integer_pairs = [f for f in features if f["method"] == "explicit_coordinate" and f["decimal_precision"] is False]
    if not include_integer_pairs:
        features = [f for f in features if not (f["method"] == "explicit_coordinate" and f["decimal_precision"] is False)]
    if method_filter == "Explicit coordinates only":
        features = [f for f in features if f["method"] == "explicit_coordinate"]
    elif method_filter == "Gazetteer matches only":
        features = [f for f in features if f["method"] == "gazetteer"]

    loci = _aggregate_loci(features)
    rec_key = lambda r: (r.get("document_id"), r.get("evidence_id"))  # noqa: E731
    explicit_recs = {(f.get("document_id"), f.get("evidence_id")) for f in features if f["method"] == "explicit_coordinate"}
    gaz_recs = {(f.get("document_id"), f.get("evidence_id")) for f in features if f["method"] == "gazetteer"} - explicit_recs
    no_loc = sum(1 for r in records if rec_key(r) not in explicit_recs and rec_key(r) not in gaz_recs)

    # Evidence linkage for document sources: one IN query, scoped.
    if records and records[0].get("evidence_id") is None:
        doc_tokens = evidence_tokens_by_document(session, [d for l in loci for d in l["document_ids"]], scope.investigation_id)
        for l in loci:
            for d in l["document_ids"]:
                l["evidence_ids"].update(doc_tokens.get(d, []))

    render_kpi_grid([
        kpi_html("Records scanned", f"{len(records):,}", unit, kind="DB count"),
        kpi_html("Explicit-coordinate loci", sum(1 for l in loci if l["method"] == "explicit_coordinate"),
                 "decimal pair written in text", kind="observed", accent="var(--accent-teal)"),
        kpi_html("Gazetteer loci", sum(1 for l in loci if l["method"] == "gazetteer"), "approximate reference point",
                 kind="heuristic", accent="var(--accent-amber)"),
        kpi_html("Records without location", f"{no_loc:,}", "nothing plotted for these", kind="computed",
                 accent="var(--accent-blue)"),
        kpi_html("EVID tokens linked", len({t for l in loci for t in l["evidence_ids"]}), scope.label, kind="DB count",
                 accent="var(--accent-purple)"),
    ])
    if integer_pairs and not include_integer_pairs:
        st.caption(f"{len(integer_pairs)} integer number pair(s) matched the coordinate pattern but were excluded as likely non-locations.")

    render_callout(
        "Coordinates and toponym loci are extracted deterministically from the text. Filled markers are decimal "
        "coordinates written in the text, which only shows that someone mentioned that location. Open diamonds are gazetteer name "
        "matches plotted at a fixed reference point for the place (approximate; not where anything happened). "
        "Coordinate association indicates reported topical relevance; it "
        "does not constitute physical verification of naval assets, automated attribution, "
        "or proof of event occurrence without independent sensor or imagery corroboration. "
        "Geospatial extraction accuracy has not been validated.",
        kind="info",
        title="Geospatial method and integrity boundary",
    )

    if records:
        st.plotly_chart(
            build_stacked_outcome_bar(
                [("Explicit coordinates", len(explicit_recs), "accent_teal"),
                 ("Gazetteer match only", len(gaz_recs), "accent_amber"),
                 ("No location found", no_loc, "text_dim")],
                theme_mode, x_title=unit.capitalize(),
            ),
            width="stretch",
            key=f"geo_outcomes_{scope.key}",
        )

    if not loci:
        render_empty_state(
            "No locations found in this scope",
            f"None of the {len(records):,} {unit} contain a decimal coordinate pair or a gazetteer place name"
            + (" matching the selected method" if method_filter != "All methods" else "")
            + ". Nothing is plotted: the platform does not infer locations.",
            icon="🗺️",
        )
        return

    # --- Map ------------------------------------------------------------------------------
    render_panel_title("Mentioned locations", "observed", "MENTIONED IN TEXT")
    st.plotly_chart(
        build_geo_figure(loci, theme_mode, projection=_PROJECTIONS[projection_label]),
        width="stretch",
        key=f"geo_map_{scope.key}",
    )
    pubs = [r.get("published_at") for r in records if r.get("published_at")]
    chart_caption(
        f"{len(loci)} loci from {len(features)} mentions",
        f"{len(records):,} {unit} scanned",
        f"published {fmt_day(min(pubs)) if pubs else 'n/a'} → {fmt_day(max(pubs)) if pubs else 'n/a'}",
        "marker size = mentions in scope",
    )

    # --- Inspector -------------------------------------------------------------------------
    render_section_header("Locus inspector", "Source excerpts and evidence tokens behind each plotted point")
    col_sel, col_detail = st.columns([4, 6])
    with col_sel:
        idx = st.selectbox(
            "Locus",
            list(range(len(loci))),
            format_func=lambda i: f"{loci[i]['name']} · {loci[i]['observations']} mentions · {'coordinate' if loci[i]['method'] == 'explicit_coordinate' else 'gazetteer ≈'}",
            key=f"geo_locus_inspector_{scope.key}",
        )
        loc = loci[idx]
        st.session_state["selected_geo_feature"] = loc["name"]
        method_badge = (
            status_badge_html("observed", "COORDINATE IN TEXT") if loc["method"] == "explicit_coordinate"
            else status_badge_html("not_established", "APPROX · GAZETTEER")
        )
        precision_note = (
            "Plotted exactly where the text's coordinate pair points. This is the location mentioned, not a verified position."
            if loc["method"] == "explicit_coordinate"
            else "Plotted at the gazetteer reference point for this place name. The true location could be anywhere in or near it."
        )
        st.markdown(
            clean_html(f"""
            <div class="neo-panel" style="border-left: 3px solid var(--accent-cyan); padding: 12px 14px;">
                <div style="display:flex; justify-content:space-between; gap:8px; align-items:center; margin-bottom:6px;">
                    <span style="font-size:1.0rem; font-weight:800; color: var(--accent-cyan);">{esc(loc['name'])}</span>
                    {method_badge}
                </div>
                <div class="telemetry-box" style="margin-bottom:8px;">
                    <div>PLOTTED AT <strong style="color: var(--text-primary);">{loc['lat']:.4f}°, {loc['lon']:.4f}°</strong></div>
                    <div>CATEGORY {esc(loc['location_type'])} · {esc(loc['country'])} · {esc(loc['region'])}</div>
                    <div>MENTIONS IN SCOPE <strong style="color: var(--text-primary);">{int(loc['observations'])}</strong> · EVID {len(loc['evidence_ids'])}</div>
                    <div>BASIS {esc(loc['basis'])}</div>
                </div>
                <div style="font-size:0.76rem; color: var(--text-muted); line-height:1.45;">{esc(precision_note)}</div>
            </div>
            """),
            unsafe_allow_html=True,
        )
    with col_detail:
        render_panel_title("Evidence and source excerpts", "observed", "VERBATIM")
        tokens = sorted(loc["evidence_ids"])
        if tokens:
            st.markdown("".join(render_citation_chip(t) for t in tokens[:24]), unsafe_allow_html=True)
        else:
            st.caption("No EVID token is attached to these mentions in this scope. The locus comes from raw document text.")
        for s in loc["samples"]:
            ref = s.get("evidence_id") or (f"DOC-{s.get('document_id')}" if s.get("document_id") else "n/a")
            st.markdown(
                clean_html(f"""
                <div class="neo-panel" style="border-left: 3px solid var(--success-emerald); padding: 8px 12px; margin: 8px 0;">
                    <div style="display:flex; justify-content:space-between; gap:8px; align-items:center; margin-bottom:4px;">
                        <span class="evid-chip">{esc(ref)}</span>
                        <span class="mono" style="font-size:0.70rem; color: var(--text-dim);">{esc(s.get('platform'))} · @{esc(s.get('author'))} · {esc(fmt_day(s.get('timestamp')))}</span>
                    </div>
                    <div style="font-size:0.84rem; color: var(--text-primary); line-height:1.45;">“{esc(s.get('excerpt'))}”</div>
                </div>
                """),
                unsafe_allow_html=True,
            )
