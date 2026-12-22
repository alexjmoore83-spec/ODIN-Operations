"""
Shared chart kit for the analytical chart pages (Narratives, Networks, Propagation, Geospatial).

Three layers:

1. **Scope + data loading** — every page resolves its data through ``resolve_scope`` (the
   authorized active investigation via ``get_active_investigation`` or an explicitly labelled
   global catalog with synthetic fixtures excluded) and converts ORM rows to plain dicts with
   ``docs_to_records`` *before* any heavy computation. Evidence tokens are fetched with single
   IN queries (``evidence_tokens_by_document``), never one query per row.
2. **Cached computations** — ``compute_*`` wrappers validate that their inputs are primitive
   (``ensure_primitive``) and delegate to ``st.cache_data`` functions keyed by tuples of document
   ids plus primitive parameters. ORM objects and Sessions are never cached.
3. **Figure builders** — ``build_*`` functions take plain data + ``theme_mode`` and return Plotly
   figures styled exclusively through the design system (``style_plotly_figure``,
   ``categorical_colors``, ``network_style``, ``map_geo_style``). No hard-coded hex colours and
   no Viridis. Every chart has axis titles with units and a legend that states what is
   OBSERVED vs COMPUTED vs INFERRED.

All data-derived strings placed in Plotly hover/labels are HTML-escaped (Plotly renders a subset
of HTML in hover text).
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import networkx as nx
import plotly.graph_objects as go
import streamlit as st

from app.ui import tokens as T
from app.ui.components import clean_html, esc, render_callout, status_badge_html
from app.ui.theme import (
    categorical_colors,
    get_theme_mode,
    get_theme_tokens,
    map_geo_style,
    network_style,
    style_plotly_figure,
)

CACHE_TTL_SECONDS = 300
_IN_CHUNK = 900  # stay well below SQLite's bound-parameter limit


# ---------------------------------------------------------------------------
# Primitive-input guard for cached helpers
# ---------------------------------------------------------------------------

_PRIMITIVE_TYPES = (str, int, float, bool, type(None))


def ensure_primitive(value: Any, path: str = "value") -> Any:
    """
    Raise ``TypeError`` unless ``value`` is built only from str/int/float/bool/None and
    list/tuple/dict containers. Cached analytics must never receive ORM rows, Sessions or
    datetimes (convert with ``docs_to_records`` first).
    """
    if isinstance(value, _PRIMITIVE_TYPES):
        return value
    if isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            ensure_primitive(item, f"{path}[{i}]")
        return value
    if isinstance(value, dict):
        for k, item in value.items():
            if not isinstance(k, (str, int)):
                raise TypeError(f"{path}: dict keys must be str/int (got {type(k).__name__})")
            ensure_primitive(item, f"{path}.{k}")
        return value
    raise TypeError(
        f"{path}: cached analytics accept only primitive inputs (got {type(value).__name__}); "
        "convert ORM rows with docs_to_records() first"
    )


def _records_key(records: Sequence[Dict[str, Any]]) -> Tuple[Any, ...]:
    """
    Cache key: the tuple of record ids plus a cheap digest of (id, evidence id, timestamp,
    author, platform, text length) so a reset/re-imported database that reuses ids cannot
    serve stale results.
    """
    ids = tuple(r.get("id") if r.get("id") is not None else r.get("document_id") for r in records)
    h = hashlib.sha1()
    for r in records:
        h.update(
            f"{r.get('id')}|{r.get('document_id')}|{r.get('evidence_id')}|{r.get('published_at')}|"
            f"{r.get('author')}|{r.get('platform')}|{len(r.get('text') or '')}\n".encode("utf-8", "replace")
        )
    return ids + (h.hexdigest(),)


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def iso_utc(ts: Any) -> Optional[str]:
    """Datetime -> ISO-8601 UTC string (naive values from SQLite are treated as UTC)."""
    if ts is None:
        return None
    if isinstance(ts, str):
        return ts
    if not hasattr(ts, "isoformat"):
        return str(ts)
    if getattr(ts, "tzinfo", None) is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat()


def parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_day(value: Any) -> str:
    dt = parse_iso(value) if not isinstance(value, datetime) else value
    return dt.strftime("%Y-%m-%d") if dt else "n/a"


def fmt_minute(value: Any) -> str:
    dt = parse_iso(value) if not isinstance(value, datetime) else value
    return dt.strftime("%Y-%m-%d %H:%M UTC") if dt else "n/a"


def fmt_lag(hours: Any) -> str:
    """Human-readable lag with explicit units."""
    try:
        h = float(hours)
    except (TypeError, ValueError):
        return "n/a"
    if abs(h) < 48:
        return f"+{h:.1f} h"
    return f"+{h:.1f} h ({h / 24.0:.1f} d)"


# ---------------------------------------------------------------------------
# Records (ORM -> plain dicts)
# ---------------------------------------------------------------------------

def doc_to_record(doc: Any, text_limit: int = 4000, publication_date_known: bool = True) -> Dict[str, Any]:
    """
    Plain-dict view of a Document. When the source stated no publication date (ingestion stored the
    collection time as a placeholder), ``published_at`` is None so ranges, ordering and propagation
    never treat the placeholder as a real publication date.
    """
    text = doc.text or ""
    return {
        "id": int(doc.id),
        "author": str(doc.author or "unknown"),
        "platform": str(doc.platform or "unknown"),
        "text": text[:text_limit],
        "published_at": iso_utc(doc.publication_timestamp) if publication_date_known else None,
        "publication_date_known": bool(publication_date_known),
        "collected_at": iso_utc(doc.collection_timestamp),
        "url": str(doc.url or ""),
        "source_type": getattr(doc, "declared_source_type", None),
    }


def docs_to_records(docs: Iterable[Any], text_limit: int = 4000) -> List[Dict[str, Any]]:
    docs = list(docs)
    undated: set = set()
    if docs:
        try:
            from sqlalchemy.orm import object_session

            from app.investigations.scoping import undated_document_ids

            sess = object_session(docs[0])
            if sess is not None:
                undated = undated_document_ids(sess, [d.id for d in docs])
        except Exception:
            undated = set()
    return [doc_to_record(d, text_limit, publication_date_known=d.id not in undated) for d in docs]


def is_text_marked_synthetic(doc: Any) -> bool:
    """Python re-check of synthetic markers that do not need the Source relationship."""
    platform = (doc.platform or "").lower()
    url = (doc.url or "").lower()
    text = doc.text or ""
    return platform.startswith("synth_") or ".synth" in url or "[SYNTHETIC" in text or "[DEMO" in text


def evidence_tokens_by_document(
    session: Any,
    doc_ids: Iterable[int],
    investigation_id: Optional[int] = None,
) -> Dict[int, List[str]]:
    """
    EVID tokens per document using single IN queries (chunked).

    * Case scope: only tokens attached to ``investigation_id`` (the citable set).
    * Global catalog: tokens attached to investigations the current user may access, plus
      unattached evidence. Tokens of inaccessible cases are never shown.
    """
    from sqlalchemy import or_

    from app.database.models import Evidence

    ids = sorted({int(i) for i in doc_ids if i is not None})
    out: Dict[int, List[str]] = {}
    if not ids:
        return out
    inv_filter = None
    if investigation_id:
        inv_filter = Evidence.investigation_id == investigation_id
    else:
        from app.ui.context import accessible_investigations

        allowed = [inv.id for inv in accessible_investigations(session)]
        inv_filter = or_(Evidence.investigation_id.is_(None), Evidence.investigation_id.in_(allowed or [-1]))
    for start in range(0, len(ids), _IN_CHUNK):
        chunk = ids[start : start + _IN_CHUNK]
        rows = (
            session.query(Evidence.document_id, Evidence.evidence_id)
            .filter(Evidence.document_id.in_(chunk), inv_filter)
            .all()
        )
        for d_id, token in rows:
            out.setdefault(int(d_id), []).append(str(token))
    for v in out.values():
        v.sort()
    return out


# ---------------------------------------------------------------------------
# Scope resolution
# ---------------------------------------------------------------------------

@dataclass
class AnalysisScope:
    mode: str  # "case" | "global"
    investigation_id: Optional[int]
    investigation_title: str
    is_synthetic: bool
    label: str
    records: List[Dict[str, Any]] = field(default_factory=list)
    total_available: int = 0
    limit: int = 0
    access_note: Optional[str] = None

    @property
    def doc_ids(self) -> Tuple[int, ...]:
        return tuple(r["id"] for r in self.records)

    @property
    def key(self) -> str:
        return f"case{self.investigation_id}" if self.mode == "case" else "global"

    @property
    def truncated(self) -> bool:
        return self.total_available > len(self.records)


GLOBAL_SCOPE_LABEL = "Global catalog (synthetic fixtures excluded)"


def resolve_scope(
    session: Any,
    page_key: str,
    limit: int = 800,
    allow_global_toggle: bool = True,
) -> AnalysisScope:
    """
    Resolve the analysis scope for a page.

    Authorized active investigation -> case documents (``get_investigation_documents``).
    Otherwise (or when the analyst explicitly switches) -> global operational catalog with
    synthetic fixtures excluded (``get_operational_catalog_documents``).
    """
    from app.database.models import Document
    from app.investigations.scoping import (
        exclude_synthetic_documents,
        get_investigation_documents,
        get_operational_catalog_documents,
        is_synthetic_investigation,
    )
    from app.ui.context import get_active_investigation, get_ui_user

    requested = st.session_state.get("active_investigation_id")
    inv = get_active_investigation(session)
    access_note = None
    if requested and inv is None:
        access_note = (
            "The requested investigation is not accessible to your account. "
            "Showing the global catalog instead."
        )

    use_global = inv is None
    if inv is not None and allow_global_toggle:
        case_label = f"Case #{inv.id} documents"
        choice = st.radio(
            "Analysis scope",
            [case_label, GLOBAL_SCOPE_LABEL],
            horizontal=True,
            key=f"{page_key}_scope_choice_{inv.id}",
            help="Charts use the active investigation by default. The global catalog is unscoped and excludes synthetic fixtures.",
        )
        use_global = choice == GLOBAL_SCOPE_LABEL

    if not use_global:
        docs = get_investigation_documents(session, inv.id)
        total = len(docs)
        return AnalysisScope(
            mode="case",
            investigation_id=inv.id,
            investigation_title=inv.title or "",
            is_synthetic=is_synthetic_investigation(inv),
            label=f"Investigation #{inv.id}",
            records=docs_to_records(docs[:limit]),
            total_available=total,
            limit=limit,
            access_note=access_note,
        )

    docs = [d for d in get_operational_catalog_documents(session, limit=limit, user=get_ui_user(), enforce_visibility=True) if not is_text_marked_synthetic(d)]
    try:
        total = exclude_synthetic_documents(session.query(Document)).count()
    except Exception:
        total = len(docs)
    return AnalysisScope(
        mode="global",
        investigation_id=None,
        investigation_title="",
        is_synthetic=False,
        label=GLOBAL_SCOPE_LABEL,
        records=docs_to_records(docs),
        total_available=max(total, len(docs)),
        limit=limit,
        access_note=access_note,
    )


# ---------------------------------------------------------------------------
# Timestamp diagnostics (publication vs collection time)
# ---------------------------------------------------------------------------

def timestamp_profile(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Publication/collection ranges plus backfill / defaulted-timestamp diagnostics."""
    pubs, colls, lags_days = [], [], []
    same_as_collection = 0
    future_dated = 0
    for r in records:
        p = parse_iso(r.get("published_at"))
        c = parse_iso(r.get("collected_at"))
        if p:
            pubs.append(p)
        if c:
            colls.append(c)
        if p and c:
            delta = (c - p).total_seconds()
            lags_days.append(delta / 86400.0)
            if abs(delta) < 60:
                same_as_collection += 1
            if delta < -3600:
                future_dated += 1
    n = len(records)
    med_lag = round(median(lags_days), 1) if lags_days else None
    paired = len(lags_days)
    return {
        "n": n,
        "missing_publication": n - len(pubs),
        "publication_date_unknown": sum(1 for r in records if r.get("publication_date_known") is False),
        "pub_min": min(pubs).isoformat() if pubs else None,
        "pub_max": max(pubs).isoformat() if pubs else None,
        "coll_min": min(colls).isoformat() if colls else None,
        "coll_max": max(colls).isoformat() if colls else None,
        "median_collection_lag_days": med_lag,
        "same_as_collection": same_as_collection,
        "future_dated": future_dated,
        "backfilled": bool(med_lag is not None and med_lag >= 7),
        "defaulted_publication_suspected": bool(paired and same_as_collection / paired >= 0.5),
    }


def render_timestamp_warnings(ts: Dict[str, Any]) -> None:
    if ts.get("backfilled"):
        render_callout(
            f"Publication dates precede collection by a median of {ts['median_collection_lag_days']} days. "
            "This material was collected retrospectively (backfilled / historical), so timelines describe "
            "publication history, not live activity during collection.",
            kind="warning",
            title="Historical / backfilled timestamps",
        )
    if ts.get("defaulted_publication_suspected"):
        render_callout(
            f"{ts['same_as_collection']} of {ts['n']} documents have a publication time within 60 s of their "
            "collection time. Publication dates may have defaulted to ingestion time, so timing metrics may "
            "reflect when collection runs happened.",
            kind="warning",
            title="Publication time may equal ingestion time",
        )
    if ts.get("future_dated"):
        render_callout(
            f"{ts['future_dated']} document(s) have a publication time more than 1 h after their collection time "
            "(clock skew or bad metadata).",
            kind="warning",
            title="Future-dated records",
        )
    if ts.get("missing_publication"):
        unknown = ts.get("publication_date_unknown") or 0
        detail = (
            f" ({unknown} where the source states no publication date; their stored timestamp is the collection time "
            "and is never used as a publication date)" if unknown else ""
        )
        render_callout(
            f"{ts['missing_publication']} document(s) have no usable publication timestamp and are excluded from timing "
            f"charts, ranges and ordering{detail}.",
            kind="info",
        )


def render_scope_strip(scope: AnalysisScope, unit: str = "documents", extra: Optional[str] = None) -> Dict[str, Any]:
    """Scope banner: scope badge, synthetic badge, counts, publication and collection windows."""
    ts = timestamp_profile(scope.records)
    if scope.mode == "case":
        scope_badge = status_badge_html("info", f"CASE #{scope.investigation_id}")
        title = scope.investigation_title
    else:
        scope_badge = status_badge_html("not_established", "GLOBAL CATALOG · UNSCOPED")
        title = "Global operational catalog. Not scoped to an investigation."
    synth = status_badge_html("synthetic") if scope.is_synthetic else ""
    shown = len(scope.records)
    count_txt = (
        f"{shown:,} of {scope.total_available:,} {unit} (most recent by publication time)"
        if scope.truncated
        else f"{shown:,} {unit}"
    )
    extra_html = f"<span>{esc(extra)}</span>" if extra else ""
    st.markdown(
        clean_html(f"""
        <div class="neo-panel" style="border-left: 3px solid var(--accent-cyan); padding: 10px 14px; margin-bottom: 10px;">
            <div style="display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; align-items:center;">
                <span style="font-weight:700; color: var(--text-primary);">{esc(title)}</span>
                <span style="display:flex; gap:6px; flex-wrap:wrap;">{scope_badge}{synth}{status_badge_html('observed', 'DB QUERY')}</span>
            </div>
            <div class="mono" style="display:flex; gap:16px; flex-wrap:wrap; margin-top:6px; font-size:0.72rem; color: var(--text-dim);">
                <span>SCOPE <strong style="color: var(--text-secondary);">{esc(count_txt)}</strong></span>
                <span>PUBLISHED <strong style="color: var(--text-secondary);">{esc(fmt_day(ts['pub_min']))} → {esc(fmt_day(ts['pub_max']))}</strong></span>
                <span>COLLECTED <strong style="color: var(--text-secondary);">{esc(fmt_day(ts['coll_min']))} → {esc(fmt_day(ts['coll_max']))}</strong></span>
                {extra_html}
            </div>
        </div>
        """),
        unsafe_allow_html=True,
    )
    if scope.access_note:
        render_callout(scope.access_note, kind="warning", title="Scope changed")
    if scope.is_synthetic:
        render_callout(
            "This investigation is a synthetic test fixture. Every chart on this page describes generated data, "
            "not real-world activity.",
            kind="synthetic",
            title="Synthetic data",
        )
    elif scope.mode == "global":
        render_callout(
            "You are viewing the global catalog. It is not scoped to an investigation, and synthetic fixtures are excluded. "
            "Select an investigation in the sidebar to scope these charts to a case.",
            kind="info",
            title="Global catalog",
        )
    return ts


def chart_caption(*parts: Optional[str]) -> None:
    """Mono caption under a chart (source counts, windows, units). Plain text, no HTML."""
    st.caption(" · ".join(p for p in parts if p))


# ---------------------------------------------------------------------------
# Cached computations (primitive inputs only)
# ---------------------------------------------------------------------------

def _bridging_from_metrics(
    node_types: Dict[str, str], cents: Dict[str, Dict[str, float]], top_k: int = 15
) -> List[Dict[str, Any]]:
    """Same formula as ``app.network.centrality.find_bridging_nodes`` without recomputing metrics."""
    if len(node_types) < 3:
        return []
    rows = []
    for node, ntype in node_types.items():
        b = cents["betweenness"].get(node, 0.0)
        d = cents["degree"].get(node, 0.0001)
        rows.append({
            "node": node,
            "node_type": ntype,
            "betweenness": b,
            "degree": d,
            "bridging_index": round(b / (d + 0.01), 3),
            "pagerank": cents["pagerank"].get(node, 0.0),
        })
    rows.sort(key=lambda x: x["betweenness"], reverse=True)
    return rows[:top_k]


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=32)
def _cached_network_bundle(doc_key: Tuple[Any, ...], min_weight: int, _records: Tuple[Dict[str, Any], ...]) -> Dict[str, Any]:
    from app.network.centrality import calculate_centralities
    from app.network.communities import detect_communities
    from app.network.graph_builder import build_network_graph

    docs = [{"id": r["id"], "author": r["author"], "text": r["text"], "platform": r["platform"], "metadata": {}} for r in _records]
    G = build_network_graph(docs, min_edge_weight=min_weight)
    if len(G) == 0:
        return {"node_count": 0, "edge_count": 0, "nodes": {}, "edges": [], "bridging": [],
                "component_count": 0, "is_connected": False, "largest_component": 0, "isolates": 0,
                "community_count": 0, "modularity": 0.0, "eigenvector_fallback": False}
    # Computed exactly once per (documents, min_weight): previously centralities and communities
    # were computed twice per rerun (+ a third time inside find_bridging_nodes).
    cents = calculate_centralities(G)
    comms = detect_communities(G)
    n2c = comms["node_to_community"]
    nodes = {}
    for n, data in G.nodes(data=True):
        nodes[str(n)] = {
            "type": str(data.get("node_type", "ACCOUNT")),
            "doc_count": int(data.get("doc_count", 0) or 0),
            "degree": int(G.degree(n)),
            "degree_c": float(cents["degree"].get(n, 0.0)),
            "betweenness": float(cents["betweenness"].get(n, 0.0)),
            "pagerank": float(cents["pagerank"].get(n, 0.0)),
            "eigenvector": float(cents["eigenvector"].get(n, 0.0)),
            "closeness": float(cents["closeness"].get(n, 0.0)),
            "community": int(n2c.get(n, -1)),
        }
    edges = [
        [str(u), str(v), float(d.get("weight", 1)), sorted(str(x) for x in d.get("relationships", {"interaction"})),
         sorted(int(x) for x in d.get("doc_ids", set()) if x is not None)]
        for u, v, d in G.edges(data=True)
    ]
    components = list(nx.connected_components(G))
    eig_fallback = bool(cents["eigenvector"]) and all(
        cents["eigenvector"].get(n) == cents["degree"].get(n) for n in G.nodes()
    )
    return {
        "node_count": G.number_of_nodes(),
        "edge_count": G.number_of_edges(),
        "nodes": nodes,
        "edges": edges,
        "bridging": _bridging_from_metrics({k: v["type"] for k, v in nodes.items()}, cents),
        "component_count": len(components),
        "is_connected": len(components) == 1,
        "largest_component": max((len(c) for c in components), default=0),
        "isolates": sum(1 for c in components if len(c) == 1),
        "community_count": len(comms.get("community_sizes", {})),
        "modularity": float(comms.get("modularity_score", 0.0)),
        "eigenvector_fallback": eig_fallback,
    }


def compute_network_bundle(records: Sequence[Dict[str, Any]], min_weight: int = 1) -> Dict[str, Any]:
    """Graph + centralities + communities + bridging for the given plain records (cached)."""
    ensure_primitive(list(records), "records")
    return _cached_network_bundle(_records_key(records), int(min_weight), tuple(records))


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=32)
def _cached_layout(node_key: Tuple[str, ...], edge_key: Tuple[Tuple[str, str, float], ...], algorithm: str) -> Dict[str, List[float]]:
    G = nx.Graph()
    G.add_nodes_from(node_key)
    G.add_weighted_edges_from(edge_key)
    if len(G) == 0:
        return {}
    if algorithm == "circular":
        pos = nx.circular_layout(G)
    elif algorithm == "kamada_kawai" and len(G) > 1:
        try:
            pos = nx.kamada_kawai_layout(G)
        except Exception:
            pos = nx.spring_layout(G, k=0.35, iterations=40, seed=42)
    else:
        pos = nx.spring_layout(G, k=0.35, iterations=40, seed=42)
    return {str(n): [float(x), float(y)] for n, (x, y) in pos.items()}


def compute_layout(node_ids: Sequence[str], edges: Sequence[Sequence[Any]], algorithm: str = "spring") -> Dict[str, List[float]]:
    node_key = tuple(sorted(str(n) for n in node_ids))
    edge_key = tuple(sorted((str(e[0]), str(e[1]), float(e[2])) for e in edges))
    ensure_primitive(list(node_key), "node_ids")
    return _cached_layout(node_key, edge_key, str(algorithm))


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=32)
def _cached_coordination(doc_key: Tuple[Any, ...], _records: Tuple[Dict[str, Any], ...]) -> Dict[str, Any]:
    from app.network.coordination import detect_coordination_patterns

    docs = [{"id": r["id"], "author": r["author"], "text": r["text"], "published_at": r["published_at"],
             "source_type": r.get("source_type")} for r in _records]
    return detect_coordination_patterns(docs)


def compute_coordination_indicators(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    ensure_primitive(list(records), "records")
    return _cached_coordination(_records_key(records), tuple(records))


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=32)
def _cached_narrative_profile(narrative_id: int, name: str, description: str, doc_key: Tuple[Any, ...],
                              _records: Tuple[Dict[str, Any], ...]) -> Dict[str, Any]:
    from app.nlp.narratives import analyze_narrative_profile

    return analyze_narrative_profile(narrative_id=narrative_id, name=name, description=description,
                                     documents=[dict(r) for r in _records])


def compute_narrative_profile(narrative_id: int, name: str, description: str,
                              records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    ensure_primitive([narrative_id, name, description, list(records)], "narrative_profile_inputs")
    return _cached_narrative_profile(int(narrative_id), str(name or ""), str(description or ""),
                                     _records_key(records), tuple(records))


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=16)
def _cached_sub_themes(doc_key: Tuple[Any, ...], n_themes: int, _records: Tuple[Dict[str, Any], ...]) -> List[Dict[str, Any]]:
    from app.nlp.themes import detect_emerging_themes

    docs = [{"id": r["id"], "text": r["text"], "platform": r["platform"], "author": r["author"],
             "published_at": r["published_at"]} for r in _records]
    return detect_emerging_themes(docs, n_themes=n_themes)


def compute_sub_themes(records: Sequence[Dict[str, Any]], n_themes: int = 4) -> List[Dict[str, Any]]:
    ensure_primitive(list(records), "records")
    return _cached_sub_themes(_records_key(records), int(n_themes), tuple(records))


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=32)
def _cached_propagation(doc_key: Tuple[Any, ...], _records: Tuple[Dict[str, Any], ...]) -> Dict[str, Any]:
    from app.network.propagation import analyze_cross_platform_propagation

    docs = [{"id": r["id"], "platform": r["platform"], "published_at": r["published_at"], "text": r.get("text", "")}
            for r in _records]
    prop = analyze_cross_platform_propagation(docs)
    # Observed per-platform facts (first/last observation, counts, earliest document).
    obs: Dict[str, Dict[str, Any]] = {}
    for r in _records:
        ts = parse_iso(r.get("published_at"))
        if not ts or not r.get("platform"):
            continue
        p = r["platform"]
        o = obs.setdefault(p, {"platform": p, "first": ts, "last": ts, "count": 0, "first_doc_id": r["id"],
                               "first_author": r.get("author", "unknown")})
        o["count"] += 1
        if ts < o["first"]:
            o["first"], o["first_doc_id"], o["first_author"] = ts, r["id"], r.get("author", "unknown")
        if ts > o["last"]:
            o["last"] = ts
    ordered = sorted(obs.values(), key=lambda o: o["first"])
    t0 = ordered[0]["first"] if ordered else None
    prop["observations"] = [
        {
            "platform": o["platform"],
            "first_seen": o["first"].isoformat(),
            "last_seen": o["last"].isoformat(),
            "count": o["count"],
            "first_doc_id": o["first_doc_id"],
            "first_author": o["first_author"],
            "lag_hours": round((o["first"] - t0).total_seconds() / 3600.0, 1) if t0 else 0.0,
        }
        for o in ordered
    ]
    return prop


def compute_propagation(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    ensure_primitive(list(records), "records")
    return _cached_propagation(_records_key(records), tuple(records))


_DECIMAL_PAIR = re.compile(r"(?<![\d.])([-+]?\d{1,3}\.\d+)\s*[,/ ]\s*([-+]?\d{1,3}\.\d+)(?![\d.])")


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=32)
def _cached_geo(rec_key: Tuple[Any, ...], _records: Tuple[Dict[str, Any], ...]) -> List[Dict[str, Any]]:
    from app.osint.geolocation import extract_geospatial_features

    decimal_pairs: Dict[Tuple[Any, Any], set] = {}
    for r in _records:
        pairs = set()
        for a, b in _DECIMAL_PAIR.findall(r.get("text") or ""):
            try:
                pairs.add((round(float(a), 4), round(float(b), 4)))
            except ValueError:
                continue
        decimal_pairs[(r.get("document_id"), r.get("evidence_id"))] = pairs
    feats = extract_geospatial_features([dict(r) for r in _records])
    out = []
    for f in feats:
        explicit = f.get("location_type") == "Explicit Coordinate"
        key = (f.get("document_id"), f.get("evidence_id"))
        has_decimals = (round(f["lat"], 4), round(f["lon"], 4)) in decimal_pairs.get(key, set()) if explicit else None
        out.append({
            "name": str(f.get("name", "")),
            "lat": float(f["lat"]),
            "lon": float(f["lon"]),
            "location_type": str(f.get("location_type", "")),
            "country": str(f.get("country", "")),
            "region": str(f.get("region", "")),
            "evidence_id": f.get("evidence_id"),
            "document_id": f.get("document_id"),
            "excerpt": str(f.get("excerpt", "")),
            "platform": str(f.get("platform", "")),
            "author": str(f.get("author", "")),
            "timestamp": str(f.get("timestamp", "")),
            "basis": str(f.get("basis", "")),
            "method": "explicit_coordinate" if explicit else "gazetteer",
            "decimal_precision": has_decimals,
        })
    return out


def compute_geo_features(records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Geospatial features with method labels (explicit coordinate vs gazetteer heuristic)."""
    ensure_primitive(list(records), "records")
    return _cached_geo(_records_key(records), tuple(records))


# ---------------------------------------------------------------------------
# Figure styling
# ---------------------------------------------------------------------------

def _mode(theme_mode: Optional[str]) -> str:
    m = (theme_mode or get_theme_mode() or "dark").lower()
    return "light" if m == "light" else "dark"


def _rgba(rgb_triplet: str, alpha: float) -> str:
    return f"rgba({rgb_triplet.replace(' ', ',')},{alpha})"


def finalize_figure(fig: go.Figure, theme_mode: Optional[str] = None, height: Optional[int] = None,
                    legend_bottom: bool = True, legend_y: Optional[float] = None) -> go.Figure:
    """Design-system styling + transparent paper, mono tick labels, subtle grid, legible legend."""
    mode = _mode(theme_mode)
    tk = get_theme_tokens(mode)
    style_plotly_figure(fig, mode)
    layout: Dict[str, Any] = dict(
        paper_bgcolor="rgba(0,0,0,0)",
        font=dict(family=T.FONT_UI, color=tk["chart_text"], size=11),
        margin=dict(l=12, r=12, t=36, b=12),
    )
    if legend_bottom:
        # Default: horizontal legend above the plot (never collides with axis titles/range sliders).
        top = legend_y is None
        layout["legend"] = dict(
            orientation="h", yanchor="bottom" if top else "top", y=1.02 if top else legend_y,
            xanchor="left", x=0, bgcolor="rgba(0,0,0,0)", font=dict(color=tk["chart_text"], size=10),
        )
    if height:
        layout["height"] = height
    fig.update_layout(**layout)
    fig.update_xaxes(tickfont=dict(family=T.FONT_MONO, size=10, color=tk["chart_text"]),
                     linecolor=tk["border_medium"], gridcolor=tk["chart_grid"])
    fig.update_yaxes(tickfont=dict(family=T.FONT_MONO, size=10, color=tk["chart_text"]),
                     linecolor=tk["border_medium"], gridcolor=tk["chart_grid"])
    return fig


def color_map_for(categories: Iterable[str], theme_mode: Optional[str] = None) -> Dict[str, str]:
    """Stable category -> colour mapping (sorted, Okabe–Ito palette, cycles if needed)."""
    palette = categorical_colors(_mode(theme_mode))
    return {c: palette[i % len(palette)] for i, c in enumerate(sorted({str(c) for c in categories}))}


def _sqrt_sizes(values: Sequence[float], lo: float, hi: float) -> List[float]:
    vmax = max([v for v in values if v is not None] or [0.0])
    if vmax <= 0:
        return [lo for _ in values]
    return [lo + (hi - lo) * math.sqrt(max(v or 0.0, 0.0) / vmax) for v in values]


# ---------------------------------------------------------------------------
# Network figure
# ---------------------------------------------------------------------------

def assign_community_colors(nodes: Dict[str, Dict[str, Any]], theme_mode: Optional[str] = None,
                            max_colored: Optional[int] = None) -> Tuple[Dict[int, str], set]:
    """
    Largest visible communities get distinct categorical colours; the remainder share the
    palette's neutral last colour ("other communities"). Returns (community->colour, other_ids).
    """
    palette = network_style(_mode(theme_mode))["categorical"]
    max_colored = max_colored or (len(palette) - 1)
    sizes: Dict[int, int] = {}
    for n in nodes.values():
        sizes[n["community"]] = sizes.get(n["community"], 0) + 1
    ranked = sorted(sizes, key=lambda c: (-sizes[c], c))
    colors = {}
    other = set()
    for i, c in enumerate(ranked):
        if i < max_colored:
            colors[c] = palette[i]
        else:
            colors[c] = palette[-1]
            other.add(c)
    return colors, other


def build_network_figure(
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Sequence[Any]],
    pos: Dict[str, Sequence[float]],
    size_metric: str = "degree_c",
    focus_node: Optional[str] = None,
    theme_mode: Optional[str] = None,
    label_top_k: int = 10,
    metric_label: str = "Degree centrality",
    height: int = 560,
) -> go.Figure:
    """
    Node-link diagram: categorical community colours (colour-blind safe), size by centrality,
    labels for the top-k nodes, low-opacity edges with a stronger tier, cyan focus ring + halo.
    """
    mode = _mode(theme_mode)
    ns = network_style(mode)
    tk = get_theme_tokens(mode)
    fig = go.Figure()

    weak_x: List[Optional[float]] = []
    weak_y: List[Optional[float]] = []
    strong_x: List[Optional[float]] = []
    strong_y: List[Optional[float]] = []
    for e in edges:
        u, v, w = str(e[0]), str(e[1]), float(e[2])
        if u not in pos or v not in pos:
            continue
        xs, ys = (strong_x, strong_y) if w >= 3 else (weak_x, weak_y)
        xs.extend([pos[u][0], pos[v][0], None])
        ys.extend([pos[u][1], pos[v][1], None])
    fig.add_trace(go.Scatter(
        x=weak_x, y=weak_y, mode="lines", hoverinfo="skip",
        line=dict(width=0.8, color=ns["edge_color"]), opacity=ns["edge_opacity"],
        name="Observed link (weight 1–2)", legendrank=900,
    ))
    if strong_x:
        fig.add_trace(go.Scatter(
            x=strong_x, y=strong_y, mode="lines", hoverinfo="skip",
            line=dict(width=2.0, color=tk["text_dim"]), opacity=min(ns["edge_opacity"] + 0.2, 1.0),
            name="Strong link (weight ≥ 3)", legendrank=901,
        ))

    visible = [n for n in nodes if n in pos]
    metric_vals = {n: float(nodes[n].get(size_metric, 0.0) or 0.0) for n in visible}
    sizes = dict(zip(visible, _sqrt_sizes([metric_vals[n] for n in visible], 7, 30)))
    ranked = sorted(visible, key=lambda n: (-metric_vals[n], n))
    labelled = set(ranked[: max(label_top_k, 0)])
    if focus_node in pos:
        labelled.add(focus_node)

    colors, other = assign_community_colors({n: nodes[n] for n in visible}, mode)
    groups: Dict[Any, List[str]] = {}
    for n in visible:
        c = nodes[n]["community"]
        groups.setdefault("other" if c in other else c, []).append(n)

    if focus_node in pos:
        fx, fy = pos[focus_node]
        fs = sizes.get(focus_node, 14)
        fig.add_trace(go.Scatter(
            x=[fx], y=[fy], mode="markers", hoverinfo="skip", showlegend=False,
            marker=dict(size=fs + 22, color=ns["focus_halo"], line=dict(width=0)),
            name="focus halo",
        ))

    def _group_order(g: Any) -> Tuple[int, int]:
        return (1, 0) if g == "other" else (0, -len(groups[g]))

    for g in sorted(groups, key=_group_order):
        members = groups[g]
        color = ns["categorical"][-1] if g == "other" else colors[g]
        if g == "other":
            name = f"Other communities ({len({nodes[n]['community'] for n in members})}) · {len(members)} nodes"
        else:
            name = f"Community {g} · {len(members)} nodes"
        hover = [
            f"<b>{esc(n)}</b> · {esc(nodes[n]['type'])}<br>"
            f"Community {nodes[n]['community']} (computed)<br>"
            f"Links: {nodes[n]['degree']} · documents: {nodes[n]['doc_count']}<br>"
            f"{esc(metric_label)}: {metric_vals[n]:.4f}"
            for n in members
        ]
        fig.add_trace(go.Scatter(
            x=[pos[n][0] for n in members],
            y=[pos[n][1] for n in members],
            mode="markers+text",
            text=[esc(n) if n in labelled else "" for n in members],
            textposition="top center",
            textfont=dict(color=ns["node_label"], size=10, family=T.FONT_UI),
            hovertext=hover,
            hoverinfo="text",
            name=name,
            marker=dict(color=color, size=[sizes[n] for n in members], opacity=0.95,
                        line=dict(color=ns["node_outline"], width=1)),
        ))

    if focus_node in pos:
        fx, fy = pos[focus_node]
        fig.add_trace(go.Scatter(
            x=[fx], y=[fy], mode="markers", hoverinfo="skip",
            marker=dict(symbol="circle-open", size=sizes.get(focus_node, 14) + 8, color=ns["focus_ring"],
                        line=dict(width=3, color=ns["focus_ring"])),
            name="Selected entity", legendrank=1,
        ))

    fig.update_layout(
        hovermode="closest",
        dragmode="pan",
        showlegend=True,
        xaxis=dict(showgrid=False, zeroline=False, showticklabels=False, title=None, showline=False),
        yaxis=dict(showgrid=False, zeroline=False, showticklabels=False, title=None, showline=False),
    )
    finalize_figure(fig, mode, height=height, legend_y=-0.02)
    fig.update_xaxes(showgrid=False, showline=False, zeroline=False)
    fig.update_yaxes(showgrid=False, showline=False, zeroline=False)
    return fig


# ---------------------------------------------------------------------------
# Time series / categorical figures
# ---------------------------------------------------------------------------

def build_lifecycle_figure(
    timeline: Sequence[Dict[str, Any]],
    peak_date: Optional[str] = None,
    peak_volume: Optional[int] = None,
    theme_mode: Optional[str] = None,
    height: int = 300,
) -> go.Figure:
    """Daily document volume by publication date with the computed peak marked."""
    mode = _mode(theme_mode)
    tk = get_theme_tokens(mode)
    dates = [p["date"] for p in timeline]
    counts = [p["count"] for p in timeline]
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=dates, y=counts, mode="lines+markers" if len(dates) <= 45 else "lines",
        line=dict(color=tk["accent_cyan"], width=2), marker=dict(size=5, color=tk["accent_cyan"]),
        fill="tozeroy", fillcolor=_rgba(tk["accent_cyan_rgb"], 0.14),
        name="Documents per day (observed, by publication date)",
        hovertemplate="%{x}<br>%{y} documents<extra></extra>",
    ))
    if peak_date and peak_volume is not None:
        fig.add_trace(go.Scatter(
            x=[peak_date], y=[peak_volume], mode="markers+text",
            marker=dict(symbol="diamond", size=12, color=tk["accent_amber"], line=dict(color=tk["bg_app"], width=1)),
            text=[f"peak {peak_volume}/day"], textposition="top center",
            textfont=dict(family=T.FONT_MONO, size=10, color=tk["text_primary"]),
            name="Peak day (computed)",
            hovertemplate="Peak day %{x}<br>%{y} documents<extra></extra>",
        ))
    fig.update_layout(
        xaxis=dict(title=dict(text="Publication date (UTC, daily bins)")),
        yaxis=dict(title=dict(text="Documents per day"), rangemode="tozero"),
    )
    return finalize_figure(fig, mode, height=height)


def build_category_bar(
    counts: Dict[str, int],
    theme_mode: Optional[str] = None,
    x_title: str = "Documents",
    color_map: Optional[Dict[str, str]] = None,
    height: Optional[int] = None,
    max_items: int = 12,
) -> go.Figure:
    """Horizontal bar chart of category counts (preferred over pies for comparison)."""
    mode = _mode(theme_mode)
    items = sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))[:max_items]
    items.reverse()
    cmap = color_map or color_map_for([k for k, _ in items], mode)
    total = sum(counts.values()) or 1
    fig = go.Figure(go.Bar(
        x=[v for _, v in items],
        y=[esc(k) for k, _ in items],
        orientation="h",
        marker=dict(color=[cmap.get(str(k), categorical_colors(mode)[0]) for k, _ in items]),
        text=[f"{v} · {100 * v / total:.0f}%" for _, v in items],
        textposition="auto",
        hovertemplate="%{y}: %{x}<extra></extra>",
        name=x_title,
    ))
    fig.update_layout(
        showlegend=False,
        xaxis=dict(title=dict(text=x_title), rangemode="tozero"),
        yaxis=dict(title=None),
    )
    return finalize_figure(fig, mode, height=height or max(180, 36 * len(items) + 70))


def build_stacked_outcome_bar(
    segments: Sequence[Tuple[str, int, str]],
    theme_mode: Optional[str] = None,
    x_title: str = "Documents",
    row_label: str = "",
    height: int = 150,
) -> go.Figure:
    """
    Single stacked horizontal bar of mutually exclusive outcomes.
    ``segments`` = [(label, value, token_key)] where token_key is a theme token name
    (e.g. "accent_cyan", "success_emerald", "text_dim") resolved per mode.
    """
    mode = _mode(theme_mode)
    tk = get_theme_tokens(mode)
    total = sum(v for _, v, _ in segments) or 1
    fig = go.Figure()
    for label, value, token_key in segments:
        fig.add_trace(go.Bar(
            x=[value], y=[row_label or " "], orientation="h",
            name=f"{label} ({value})",
            marker=dict(color=tk.get(token_key, tk["accent_cyan"]), line=dict(color=tk["bg_app"], width=1)),
            text=[f"{value} · {100 * value / total:.0f}%" if value else ""],
            textposition="inside", insidetextanchor="middle",
            textfont=dict(family=T.FONT_MONO, size=10, color=tk["on_accent"]),
            hovertemplate=f"{esc(label)}: %{{x}}<extra></extra>",
        ))
    fig.update_layout(
        barmode="stack",
        xaxis=dict(title=dict(text=x_title), rangemode="tozero"),
        yaxis=dict(showticklabels=bool(row_label), title=None),
    )
    finalize_figure(fig, mode, height=height, legend_y=-0.55)
    fig.update_layout(margin=dict(l=8, r=8, t=8, b=8))
    return fig


def build_trajectory_figure(
    timeline_by_platform: Dict[str, Sequence[Dict[str, Any]]],
    cumulative: bool = False,
    theme_mode: Optional[str] = None,
    color_map: Optional[Dict[str, str]] = None,
    height: int = 340,
) -> go.Figure:
    mode = _mode(theme_mode)
    cmap = color_map or color_map_for(timeline_by_platform.keys(), mode)
    fig = go.Figure()
    for plat in sorted(timeline_by_platform):
        pts = timeline_by_platform[plat]
        running = 0
        ys = []
        for p in pts:
            running += p["count"]
            ys.append(running if cumulative else p["count"])
        fig.add_trace(go.Scatter(
            x=[p["date"] for p in pts], y=ys, mode="lines+markers" if len(pts) <= 40 else "lines",
            name=esc(plat), line=dict(color=cmap.get(plat), width=2), marker=dict(size=4),
            hovertemplate=f"{esc(plat)}<br>%{{x}}: %{{y}} documents<extra></extra>",
        ))
    fig.update_layout(
        xaxis=dict(title=dict(text="Publication date (UTC, daily bins)"),
                   rangeslider=dict(visible=True, thickness=0.07, bgcolor="rgba(0,0,0,0)")),
        yaxis=dict(title=dict(text="Cumulative documents" if cumulative else "Documents per day"), rangemode="tozero"),
    )
    return finalize_figure(fig, mode, height=height)


def build_propagation_sequence_figure(
    observations: Sequence[Dict[str, Any]],
    links: Sequence[Dict[str, Any]],
    theme_mode: Optional[str] = None,
    color_map: Optional[Dict[str, str]] = None,
    height: Optional[int] = None,
) -> go.Figure:
    """
    OBSERVED vs INFERRED propagation chart.

    * Observed: per platform, first appearance (solid diamond) and activity span (first→last
      document, solid bar) from publication timestamps.
    * Inferred: dashed connectors from the earliest observed platform to each later platform,
      labelled with the lag in hours. These are assumptions from timing only.
    """
    mode = _mode(theme_mode)
    tk = get_theme_tokens(mode)
    ns = network_style(mode)
    plats = [o["platform"] for o in observations]
    cmap = color_map or color_map_for(plats, mode)
    first = {o["platform"]: o["first_seen"] for o in observations}
    fig = go.Figure()

    for i, o in enumerate(observations):
        c = cmap.get(o["platform"])
        fig.add_trace(go.Scatter(
            x=[o["first_seen"], o["last_seen"]], y=[esc(o["platform"])] * 2, mode="lines",
            line=dict(color=c, width=7), opacity=0.35, legendgroup="span", showlegend=i == 0,
            name="Observed activity span (first → last document)",
            hovertemplate=f"{esc(o['platform'])}: {o['count']} documents observed<extra></extra>",
        ))
    for i, link in enumerate(links):
        src, tgt = link.get("source_name"), link.get("target_name")
        if src not in first or tgt not in first:
            continue
        fig.add_trace(go.Scatter(
            x=[first[src], first[tgt]], y=[esc(src), esc(tgt)], mode="lines",
            line=dict(color=tk["text_dim"], width=1.6, dash="dash"),
            legendgroup="inferred", showlegend=i == 0,
            name="Inferred link (timing only, not observed transmission)",
            hovertemplate=(f"INFERRED {esc(src)} → {esc(tgt)}<br>lag {esc(fmt_lag(link.get('lag_hours')))}"
                           "<extra></extra>"),
        ))
        fig.add_annotation(
            x=first[tgt], y=esc(tgt), text=esc(fmt_lag(link.get("lag_hours"))), showarrow=False,
            xanchor="left", xshift=10, yshift=12, font=dict(family=T.FONT_MONO, size=10),
        )
    fig.add_trace(go.Scatter(
        x=[o["first_seen"] for o in observations], y=[esc(o["platform"]) for o in observations],
        mode="markers", name="Observed first appearance",
        marker=dict(symbol="diamond", size=13, color=[cmap.get(p) for p in plats],
                    line=dict(color=ns["node_outline"], width=1)),
        customdata=[[o["count"], fmt_minute(o["first_seen"])] for o in observations],
        hovertemplate="%{y}<br>first observed %{customdata[1]}<br>%{customdata[0]} documents<extra></extra>",
    ))
    fig.update_layout(
        xaxis=dict(title=dict(text="Publication time (UTC)")),
        yaxis=dict(title=dict(text="Platform (ordered by first observation)"),
                   categoryorder="array", categoryarray=[esc(p) for p in reversed(plats)]),
    )
    return finalize_figure(fig, mode, height=height or max(240, 58 * len(plats) + 120))


def build_sankey_figure(
    nodes: Sequence[Dict[str, Any]],
    links: Sequence[Dict[str, Any]],
    theme_mode: Optional[str] = None,
    color_map: Optional[Dict[str, str]] = None,
    height: int = 320,
) -> go.Figure:
    """Sankey of the INFERRED star model (earliest observed platform → later platforms)."""
    mode = _mode(theme_mode)
    tk = get_theme_tokens(mode)
    names = [n["name"] for n in nodes]
    cmap = color_map or color_map_for(names, mode)
    fig = go.Figure(go.Sankey(
        arrangement="snap",
        node=dict(
            pad=16, thickness=16, label=[esc(n) for n in names],
            color=[cmap.get(n) for n in names], line=dict(color=tk["border_medium"], width=1),
        ),
        link=dict(
            source=[l["source"] for l in links],
            target=[l["target"] for l in links],
            value=[l["value"] for l in links],
            color=_rgba(tk["accent_cyan_rgb"], 0.18),
            customdata=[
                f"INFERRED {esc(l['source_name'])} → {esc(l['target_name'])}<br>"
                f"{l['value']} documents observed on {esc(l['target_name'])}<br>lag {esc(fmt_lag(l['lag_hours']))}"
                for l in links
            ],
            hovertemplate="%{customdata}<extra></extra>",
        ),
    ))
    finalize_figure(fig, mode, height=height, legend_bottom=False)
    fig.update_traces(textfont=dict(family=T.FONT_MONO, size=11, color=tk["text_primary"]), selector=dict(type="sankey"))
    return fig


# ---------------------------------------------------------------------------
# Map
# ---------------------------------------------------------------------------

def build_geo_figure(
    loci: Sequence[Dict[str, Any]],
    theme_mode: Optional[str] = None,
    projection: str = "natural earth",
    label_top_k: int = 10,
    height: int = 520,
) -> go.Figure:
    """
    Map of loci split by *method*: explicit coordinates written in text (filled circles) vs
    gazetteer toponym matches plotted at a fixed reference point (open diamonds, approximate).
    """
    mode = _mode(theme_mode)
    palette = categorical_colors(mode)
    ns = network_style(mode)
    fig = go.Figure()
    top = {id(l) for l in sorted(loci, key=lambda l: -l["observations"])[:label_top_k]}
    spec = [
        ("explicit_coordinate", "Explicit coordinates in text (location mentioned, not verified)", "circle", palette[0]),
        ("gazetteer", "Gazetteer match (≈ reference point for a named place, not the event location)", "diamond-open", palette[1]),
    ]
    for method, label, symbol, color in spec:
        group = [l for l in loci if l["method"] == method]
        if not group:
            continue
        sizes = _sqrt_sizes([l["observations"] for l in group], 9, 26)
        fig.add_trace(go.Scattergeo(
            lat=[l["lat"] for l in group],
            lon=[l["lon"] for l in group],
            mode="markers+text",
            text=[esc(l["name"].split(" (")[0]) if id(l) in top else "" for l in group],
            textposition="top center",
            textfont=dict(color=ns["node_label"], size=10, family=T.FONT_UI),
            hovertext=[
                f"<b>{esc(l['name'])}</b><br>Method: {esc(label)}<br>Category: {esc(l['location_type'])}<br>"
                f"Plotted at {l['lat']:.4f}, {l['lon']:.4f}<br>Mentions in scope: {l['observations']} · "
                f"EVID linked: {len(l['evidence_ids'])}"
                for l in group
            ],
            hoverinfo="text",
            name=label,
            marker=dict(
                size=sizes, symbol=symbol, color=color, opacity=0.92,
                line=dict(width=2 if symbol.endswith("open") else 1, color=color if symbol.endswith("open") else ns["node_outline"]),
            ),
        ))
    fig.update_geos(projection_type=projection, showframe=False, **map_geo_style(mode))
    finalize_figure(fig, mode, height=height, legend_y=-0.02)
    fig.update_geos(**map_geo_style(mode))
    fig.update_layout(margin=dict(l=4, r=4, t=8, b=4))
    return fig


# ---------------------------------------------------------------------------
# Small rendering helpers
# ---------------------------------------------------------------------------

def mono_chips_html(values: Iterable[Any], limit: int = 12) -> str:
    vals = list(values)
    chips = "".join(
        f'<span class="mono" style="display:inline-block; margin:2px 4px 2px 0; padding:1px 7px; border:1px solid var(--border-medium); '
        f'border-radius: var(--radius-sm); font-size:0.72rem; color: var(--text-secondary);">{esc(v)}</span>'
        for v in vals[:limit]
    )
    more = f'<span style="font-size:0.72rem; color: var(--text-dim);">+{len(vals) - limit} more</span>' if len(vals) > limit else ""
    return chips + more


def panel_title_html(title: str, badge_kind: Optional[str] = None, badge_label: Optional[str] = None) -> str:
    badge = status_badge_html(badge_kind, badge_label) if badge_kind else ""
    return (
        f'<div class="neo-panel-title" style="display:flex; justify-content:space-between; align-items:center; gap:8px;">'
        f'<span>{esc(title)}</span>{badge}</div>'
    )


def render_panel_title(title: str, badge_kind: Optional[str] = None, badge_label: Optional[str] = None) -> None:
    st.markdown(panel_title_html(title, badge_kind, badge_label), unsafe_allow_html=True)
