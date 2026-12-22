"""
OSINT research-assistance tools.

* Geolocation clue analyzer — heuristic gazetteer/coordinate matching (unverified research aid),
  plotted on a themed Plotly scattergeo map.
* File metadata / EXIF inspector — uploads are size-limited, restricted to an extension
  allowlist and written to an anonymous ``tempfile.NamedTemporaryFile`` that is deleted right
  after analysis (the user-supplied filename never touches the filesystem).
* Archival snapshots — written only through ``app.osint.archives`` (local archive directory);
  the URL is *not* fetched.
* Source reliability — heuristic domain categorisation; human review always required.
* Collection pointer — public collection lives in the 📡 COLLECTION workspace.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from app.osint.archives import create_archive_snapshot, list_archive_snapshots
from app.osint.geolocation import analyze_geolocation_clues
from app.osint.metadata import extract_file_metadata
from app.osint.source_validation import evaluate_source_reliability
from app.ui.collection_widgets import HARD_MAX_NEW_DOCUMENTS, kill_switch_engaged
from app.ui.components import (
    clean_html,
    esc,
    kpi_html,
    render_callout,
    render_empty_state,
    render_kpi_grid,
    render_section_header,
    render_workspace_header,
    safe_url,
    status_badge_html,
)
from app.ui.context import auth_disabled, get_ui_user

# Upload safety limits.
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MiB
ALLOWED_UPLOAD_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".pdf", ".txt")
_GEO_RESULT_KEY = "osint_geo_result"


class UploadRejected(ValueError):
    """Raised when an uploaded file fails the allowlist/size checks."""


def safe_upload_suffix(filename: Any) -> str:
    """Return an allowlisted, lower-case suffix derived from ``filename`` (never a path)."""
    name = os.path.basename(str(filename or "").replace("\\", "/"))
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_SUFFIXES:
        raise UploadRejected(
            f"File type '{suffix or 'none'}' is not allowed. Allowed: {', '.join(ALLOWED_UPLOAD_SUFFIXES)}."
        )
    return suffix


def analyze_uploaded_file(filename: Any, data: bytes) -> Dict[str, Any]:
    """
    Extract metadata from uploaded bytes without trusting the client-supplied filename.

    The bytes are written to an anonymous temporary file (allowlisted suffix only) that is
    removed after analysis, whatever happens.
    """
    if data is None:
        raise UploadRejected("Empty upload.")
    size = len(data)
    if size == 0:
        raise UploadRejected("Empty upload.")
    if size > MAX_UPLOAD_BYTES:
        raise UploadRejected(f"File is {size / 1048576:.1f} MiB; the limit is {MAX_UPLOAD_BYTES // 1048576} MiB.")
    suffix = safe_upload_suffix(filename)

    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(prefix="odin_upload_", suffix=suffix, delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        meta = dict(extract_file_metadata(tmp_path))
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)

    # Filesystem facts describe the temporary copy, not the original file — never present them as provenance.
    meta.pop("created_timestamp", None)
    meta.pop("modified_timestamp", None)
    meta["filename"] = os.path.basename(str(filename or ""))[:255]
    meta["storage"] = "Analysed from an anonymous temporary file that was deleted immediately afterwards."
    meta["filesystem_timestamps"] = "Not reported: OS timestamps would reflect the upload, not the original file."
    return meta


def _can_write_archive() -> bool:
    from app.auth.rbac import is_analyst

    user = get_ui_user()
    if user is None:
        return auth_disabled()
    return bool(is_analyst(user))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def render_osint_view(session: Session):
    render_workspace_header(
        title="OSINT Research Tools",
        subtitle="Heuristic research aids: geolocation clues, file metadata, local archival snapshots and source categorisation.",
        badge="OSINT TOOLS",
        eyebrow="Analyst utilities",
    )
    render_callout(
        "Every output on this page is a heuristic research aid. Nothing here is verified, attributed or evidence until an "
        "analyst corroborates it with independent sources.",
        kind="info",
        title="Research aids, not findings.",
    )

    tab_geo, tab_meta, tab_archive, tab_source, tab_collection = st.tabs([
        "🧭 Geolocation Clues",
        "🧾 Metadata & EXIF",
        "🗄️ Archival Snapshots",
        "🏷️ Source Reliability",
        "📡 Public Collection",
    ])
    with tab_geo:
        _render_geolocation_tab()
    with tab_meta:
        _render_metadata_tab()
    with tab_archive:
        _render_archive_tab()
    with tab_source:
        _render_source_tab()
    with tab_collection:
        _render_collection_pointer()


# ---------------------------------------------------------------------------
# Geolocation
# ---------------------------------------------------------------------------

def _build_candidate_map(candidates: List[Dict[str, Any]], theme_mode: Optional[str] = None):
    import plotly.graph_objects as go

    from app.ui.theme import categorical_colors, get_theme_tokens, map_geo_style, style_plotly_figure

    colors = categorical_colors(theme_mode)
    outline = get_theme_tokens(theme_mode)["bg_panel"]
    conf_order = ["Moderate-High", "Moderate", "Low"]
    fig = go.Figure()
    for idx, conf in enumerate(sorted({c.get("confidence", "Unrated") for c in candidates},
                                      key=lambda x: conf_order.index(x) if x in conf_order else 99)):
        pts = [c for c in candidates if c.get("confidence", "Unrated") == conf]
        fig.add_trace(go.Scattergeo(
            lat=[p["lat"] for p in pts],
            lon=[p["lon"] for p in pts],
            text=[f"{esc(p['name'])}<br>Basis: {esc(p.get('basis', ''))}" for p in pts],
            hovertemplate="%{text}<br>%{lat:.4f}, %{lon:.4f}<extra>" + f"{conf} (heuristic)" + "</extra>",
            mode="markers",
            name=f"{conf} · heuristic",
            marker=dict(size=11, color=colors[idx % len(colors)], line=dict(width=1, color=outline)),
        ))
    lats = [c["lat"] for c in candidates]
    lons = [c["lon"] for c in candidates]
    geo = map_geo_style(theme_mode)
    geo.update(projection_type="natural earth", showframe=False)
    if lats and (max(lats) - min(lats) < 40) and (max(lons) - min(lons) < 60):
        pad = 6
        geo.update(lataxis_range=[min(lats) - pad, max(lats) + pad], lonaxis_range=[min(lons) - pad * 1.5, max(lons) + pad * 1.5])
    fig.update_geos(**geo)
    fig.update_layout(
        height=380,
        margin=dict(l=0, r=0, t=36, b=0),
        title=dict(text=f"Candidate locations (n={len(candidates)}, unverified)", font=dict(size=13)),
        legend=dict(orientation="h", yanchor="bottom", y=-0.12, x=0, title_text="Heuristic confidence"),
    )
    return style_plotly_figure(fig, theme_mode)


def _render_geolocation_tab() -> None:
    render_section_header(
        "Geolocation clue analyzer",
        "Matches explicit coordinates and a small built-in gazetteer of landmarks. It cannot see images or verify anything.",
    )
    geo_input = st.text_area(
        "Clues / text snippet",
        value="Merchant container vessel berthed at Rotterdam harbor terminal near coordinates 51.9244, 4.4777 awaiting inspection.",
        height=90,
        key="osint_geo_text",
    )
    c_lat, c_lon = st.columns(2)
    with c_lat:
        lat_in = st.text_input("Optional metadata latitude (decimal)", value="", key="osint_geo_lat")
    with c_lon:
        lon_in = st.text_input("Optional metadata longitude (decimal)", value="", key="osint_geo_lon")

    manual_coords: Optional[Tuple[float, float]] = None
    coord_error = None
    if lat_in.strip() or lon_in.strip():
        try:
            lat_v, lon_v = float(lat_in), float(lon_in)
            if not (-90 <= lat_v <= 90 and -180 <= lon_v <= 180):
                raise ValueError
            manual_coords = (lat_v, lon_v)
        except ValueError:
            coord_error = "Latitude must be in [-90, 90] and longitude in [-180, 180] (decimal degrees)."
            st.error(coord_error)

    if st.button("Analyze geolocation clues", type="primary", key="btn_osint_geo", disabled=coord_error is not None):
        st.session_state[_GEO_RESULT_KEY] = analyze_geolocation_clues(geo_input or "", metadata_coords=manual_coords)

    result = st.session_state.get(_GEO_RESULT_KEY)
    if not result:
        render_empty_state("No analysis yet", "Enter clues and run the analyzer to see heuristic candidate locations.", "🧭")
        return

    render_callout(result.get("analyst_guidance", ""), kind="warning", title="Heuristic · unverified.")
    candidates = result.get("candidate_locations") or []
    render_kpi_grid([
        kpi_html("Candidate locations", len(candidates), "gazetteer / coordinate matches", kind="computed"),
        kpi_html("Supporting clues", len(result.get("supporting_clues") or []), kind="computed", accent="var(--accent-teal)"),
        kpi_html("Unresolved questions", len(result.get("unresolved_questions") or []), kind="computed", accent="var(--accent-amber)"),
    ])
    if candidates:
        st.plotly_chart(_build_candidate_map(candidates), width="stretch", key="osint_geo_map")
        df = pd.DataFrame(candidates)
        cols = [c for c in ("name", "lat", "lon", "confidence", "basis", "limitations") if c in df.columns]
        st.dataframe(df[cols], width="stretch", hide_index=True, key="osint_geo_table")
        st.caption("Confidence labels are rule-based heuristics from the analyzer, not statistical probabilities.")
    else:
        st.info("No candidates resolved from the supplied clues.")

    c_clues, c_q = st.columns(2)
    with c_clues:
        items = "".join(f"<li>{esc(c)}</li>" for c in result.get("supporting_clues") or []) or "<li>None</li>"
        st.markdown(clean_html(f'<div class="neo-panel"><div class="neo-panel-title"><span>Identified clues</span>{status_badge_html("observed", "matched in input")}</div><ul>{items}</ul></div>'), unsafe_allow_html=True)
    with c_q:
        items = "".join(f"<li>{esc(q)}</li>" for q in result.get("unresolved_questions") or []) or "<li>None</li>"
        st.markdown(clean_html(f'<div class="neo-panel"><div class="neo-panel-title"><span>Unresolved questions</span>{status_badge_html("not_established")}</div><ul>{items}</ul></div>'), unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Metadata / EXIF
# ---------------------------------------------------------------------------

def _render_metadata_tab() -> None:
    render_section_header(
        "File & image metadata inspector",
        f"Allowed: {', '.join(ALLOWED_UPLOAD_SUFFIXES)} · max {MAX_UPLOAD_BYTES // 1048576} MiB. Files are analysed from a "
        "temporary copy and deleted immediately; nothing is stored.",
    )
    uploaded = st.file_uploader(
        "Upload an image or document for EXIF / header analysis",
        type=[s.lstrip(".") for s in ALLOWED_UPLOAD_SUFFIXES],
        key="osint_meta_upload",
    )
    if not uploaded:
        render_empty_state("No file uploaded", "Upload a file to inspect EXIF camera data, GPS tags and stripped-metadata status.", "🧾")
        return
    size = getattr(uploaded, "size", None)
    if size is not None and size > MAX_UPLOAD_BYTES:
        render_callout(f"File exceeds the {MAX_UPLOAD_BYTES // 1048576} MiB limit.", kind="danger", title="Rejected.")
        return
    try:
        meta = analyze_uploaded_file(uploaded.name, uploaded.getvalue())
    except UploadRejected as exc:
        render_callout(str(exc), kind="danger", title="Rejected.")
        return
    except Exception as exc:  # noqa: BLE001
        render_callout(f"Metadata extraction failed: {type(exc).__name__}", kind="danger")
        return

    render_kpi_grid([
        kpi_html("EXIF present", "yes" if meta.get("exif_present") else "no", kind="extracted"),
        kpi_html("GPS tags", "yes" if meta.get("gps_present") else "no", "may be spoofed or stripped", kind="extracted", accent="var(--accent-amber)"),
        kpi_html("Camera", meta.get("camera_model") or "n/a", meta.get("camera_make") or None, kind="extracted", accent="var(--accent-purple)"),
        kpi_html("Size", f"{int(meta.get('size_bytes') or 0):,} B", meta.get("extension") or None, kind="measured", accent="var(--text-dim)"),
    ])
    render_callout(
        meta.get("analyst_note") or "Metadata is a provenance clue, not proof of authenticity.",
        kind="warning",
        title="Unverified metadata.",
    )
    st.json(meta)


# ---------------------------------------------------------------------------
# Archival snapshots
# ---------------------------------------------------------------------------

def _render_archive_tab() -> None:
    render_section_header(
        "Archival snapshots",
        "Writes a timestamped JSON snapshot (with SHA-256 of the pasted content) to the platform's local archive directory "
        "via app.osint.archives. The URL is recorded, not fetched.",
    )
    can_write = _can_write_archive()
    if not can_write:
        render_callout("Writing snapshots requires an analyst or administrator account.", kind="warning", title="Read-only.")
    with st.form("new_snapshot_form"):
        snap_url = st.text_input("Source URL being preserved (http/https)", value="", placeholder="https://example.com/press/statement", key="osint_snap_url")
        snap_source = st.text_input("Source name", value="", placeholder="Publisher or outlet", key="osint_snap_source")
        snap_text = st.text_area("Captured content body (pasted by you)", value="", height=110, key="osint_snap_text")
        submit = st.form_submit_button("Write local snapshot", type="primary", disabled=not can_write)
        if submit:
            if not _can_write_archive():
                st.error("Not authorized to write snapshots.")
            elif not safe_url(snap_url):
                st.error("Enter an http(s) URL.")
            elif not snap_text.strip():
                st.error("Paste the captured content to preserve.")
            else:
                rec = create_archive_snapshot(snap_url.strip(), snap_text, snap_source.strip() or "Unspecified source")
                st.success(f"Snapshot {rec['snapshot_id']} written (SHA-256 {str(rec['content_hash'])[:16]}…).")

    render_section_header("Preserved snapshots", "Local archive records, newest first.")
    records = list_archive_snapshots()
    if records:
        df = pd.DataFrame(records).rename(columns={"external_archive_url": "wayback_lookup_url (constructed, unverified)"})
        st.dataframe(df, width="stretch", hide_index=True, key="osint_archive_table")
        st.caption(f"{len(records)} snapshot(s). The Wayback URL is a constructed lookup link; an archived copy may not exist.")
    else:
        render_empty_state("No snapshots", "No local snapshots have been written yet.", "🗄️")


# ---------------------------------------------------------------------------
# Source reliability
# ---------------------------------------------------------------------------

def _render_source_tab() -> None:
    render_section_header(
        "Source categorisation",
        "Rule-based domain categorisation with a neutral reliability note. Human review is always required.",
    )
    test_url = st.text_input("Domain or URL", value="https://news.reuters.com/maritime/report", key="osint_src_url")
    test_source = st.text_input("Publisher name", value="Reuters Wire Service", key="osint_src_name")
    if st.button("Evaluate source", key="btn_osint_src"):
        st.session_state["osint_src_result"] = evaluate_source_reliability(test_source, url=test_url)
    res = st.session_state.get("osint_src_result")
    if not res:
        return
    render_kpi_grid([
        kpi_html("Domain", res.get("domain") or "n/a", kind="parsed"),
        kpi_html("Category", res.get("source_category") or "n/a", "keyword rule match", kind="heuristic", accent="var(--accent-purple)"),
        kpi_html("Human review", "required" if res.get("human_review_required", True) else "optional", kind="policy", accent="var(--accent-amber)"),
    ])
    render_callout(res.get("suggested_reliability_note") or "", kind="info", title="Suggested note (heuristic):")
    with st.expander("Raw result", expanded=False):
        st.json(res)


# ---------------------------------------------------------------------------
# Collection pointer
# ---------------------------------------------------------------------------

def _render_collection_pointer() -> None:
    render_section_header("Public collection", "Collection jobs, watchlists, on-demand runs and audits live in one workspace.")
    engaged = kill_switch_engaged()
    st.markdown(
        clean_html(f"""
        <div class="neo-panel">
            <div style="display:flex; gap:8px; flex-wrap:wrap;">
                {status_badge_html('danger', 'Kill switch engaged') if engaged else status_badge_html('success', 'Kill switch released')}
                {status_badge_html('info', f'Hard limit · max {HARD_MAX_NEW_DOCUMENTS} new docs / run')}
            </div>
            <div style="font-size:0.82rem; color: var(--text-secondary); margin-top:8px;">
                Collection is no longer duplicated here, so its authorization, scoping and audit views have a single source of truth.
            </div>
        </div>
        """),
        unsafe_allow_html=True,
    )
    if st.button("Open the 📡 Collection workspace", key="btn_osint_open_collection", type="primary"):
        st.query_params["nav"] = "collection"
        st.rerun()
