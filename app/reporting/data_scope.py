"""
Data-driven building blocks shared by the Analyst Report and the Executive Brief.

Every statement produced here is either COMPUTED from the investigation's authoritative scope
(``app.investigations.scoping.get_investigation_document_ids``) or explicitly marked
NOT ESTABLISHED / NOT AVAILABLE. Nothing is templated as if it were a finding.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.database.models import AnalyticFinding, Document, Evidence, Narrative, NarrativeDocument
from app.evidence.provenance import verify_evidence_integrity
from app.investigations.scoping import is_synthetic_narrative
from app.network.centrality import find_bridging_nodes
from app.network.coordination import detect_coordination_patterns
from app.network.graph_builder import build_network_graph
from app.network.propagation import analyze_cross_platform_propagation
from app.nlp.narratives import calculate_narrative_lifecycle

NETWORK_DOCUMENT_CAP = 2000
COORDINATION_DOCUMENT_CAP = 300
INTERPRETATION_BOUNDARY = (
    "Interpretation boundary: these indicators describe observable structure and timing in the collected "
    "sample only; they do not establish intent, deliberate coordination, causality, or attribution."
)


def _drop_undated(docs: List[Document]) -> List[Document]:
    """Remove documents whose source states no publication date (collection-time placeholder)."""
    if not docs:
        return []
    from sqlalchemy.orm import object_session

    from app.investigations.scoping import undated_document_ids

    sess = object_session(docs[0])
    if sess is None:
        return list(docs)
    undated = undated_document_ids(sess, [d.id for d in docs])
    return [d for d in docs if d.id not in undated]


def fmt_ts(iso_value: Optional[str]) -> str:
    if not iso_value:
        return "NOT AVAILABLE"
    return iso_value[:16].replace("T", " ")


def load_scope_documents(session: Session, summary: Dict[str, Any]) -> List[Document]:
    ids = summary.get("document_ids") or []
    if not ids:
        return []
    return (
        session.query(Document)
        .filter(Document.id.in_(ids))
        .order_by(Document.publication_timestamp.desc(), Document.id.desc())
        .all()
    )


def synthetic_disclosure(summary: Dict[str, Any]) -> Optional[str]:
    if not summary.get("contains_synthetic_data"):
        return None
    return (
        "SYNTHETIC DATA DISCLOSURE: this investigation contains synthetic test-fixture records. "
        "Nothing in this report describes real-world events, actors, or sources."
    )


def format_scope_disclosure(summary: Dict[str, Any]) -> str:
    """Markdown bullet list describing exactly which data the report is computed from."""
    lines = [
        f"- Investigation: #{summary['investigation_id']} '{summary.get('investigation_title')}' "
        f"(status: {summary.get('investigation_status')})",
        f"- Documents in scope: {summary['document_count']} "
        f"({summary['documents_via_evidence']} linked through attached evidence; "
        f"{summary['documents_via_collection_metadata']} through collection provenance metadata only, not registered as evidence)",
        f"- Evidence items attached: {summary['evidence_count']}"
        + (f" ({summary['evidence_without_document']} without a linked source document)" if summary.get("evidence_without_document") else ""),
        f"- Publication timestamps (as reported by sources): {fmt_ts(summary['publication_range']['earliest'])} to "
        f"{fmt_ts(summary['publication_range']['latest'])}",
        f"- Collection timestamps (when this platform ingested them): {fmt_ts(summary['collection_range']['earliest'])} to "
        f"{fmt_ts(summary['collection_range']['latest'])}",
    ]
    platforms = summary.get("platform_counts") or {}
    lines.append(
        "- Platforms: " + (", ".join(f"{p} ({n})" for p, n in platforms.items()) if platforms else "NOT AVAILABLE (no documents in scope)")
    )
    if summary.get("snippet_metadata_available"):
        share = summary.get("snippet_only_share")
        pct = f"{share * 100:.1f}%" if share is not None else "n/a"
        lines.append(
            f"- Snippet-only documents (headline/summary only, full text not collected): "
            f"{summary['snippet_only_document_count']} of {summary['document_count']} ({pct})"
        )
    else:
        lines.append("- Snippet-only share: NOT AVAILABLE (no is_snippet_only collection metadata in scope)")
    if summary.get("synthetic_documents_excluded"):
        lines.append(
            f"- {summary['synthetic_documents_excluded']} synthetic test-fixture document(s) linked to this case were EXCLUDED."
        )
    disclosure = synthetic_disclosure(summary)
    if disclosure:
        lines.append(f"- **{disclosure}**")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------

def classify_findings(session: Session, investigation_id: int, findings: List[AnalyticFinding]) -> Dict[str, Any]:
    """Split findings into validated vs draft and resolve each cited token against the case."""
    all_tokens = sorted({t for f in findings for t in f.get_evidence_ids()})
    records = (
        {e.evidence_id: e for e in session.query(Evidence).filter(Evidence.evidence_id.in_(all_tokens)).all()}
        if all_tokens
        else {}
    )

    def token_label(tok: str) -> str:
        ev = records.get(tok)
        if ev is None:
            return f"{tok} (NOT IN REGISTRY)"
        if ev.investigation_id != investigation_id:
            return f"{tok} (not attached to this investigation)"
        return tok

    validated, drafts = [], []
    for f in sorted(findings, key=lambda x: x.id or 0):
        entry = {
            "id": f.id,
            "finding": f.finding,
            "confidence": f.confidence,
            "evidence": [token_label(t) for t in f.get_evidence_ids()],
            "analyst_validated": bool(f.analyst_validated),
        }
        (validated if f.analyst_validated else drafts).append(entry)
    return {"validated": validated, "drafts": drafts}


def format_finding_line(entry: Dict[str, Any], marker: str) -> str:
    cites = ", ".join(entry["evidence"]) or "None cited"
    return f"- {marker} {entry['finding']} (Confidence: {entry['confidence']} | Evidence: {cites})"


def confidence_statement(grouped: Dict[str, Any]) -> str:
    validated = grouped["validated"]
    if not validated:
        return (
            "Overall analytic confidence: NOT ESTABLISHED. No analyst-validated findings exist for this investigation, "
            "so no overall confidence can be stated."
            + (f" {len(grouped['drafts'])} draft finding(s) await validation and carry no confidence weight." if grouped["drafts"] else "")
        )
    counts = Counter(e["confidence"] or "Unspecified" for e in validated)
    breakdown = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
    return (
        "The platform does not assign an overall confidence. Confidence levels recorded by analysts on "
        f"{len(validated)} validated finding(s): {breakdown}."
        + (f" {len(grouped['drafts'])} draft finding(s) are excluded until validated." if grouped["drafts"] else "")
        + "\n- Behavioral indicators (timing, similarity, centrality) indicate correlation, not proven intent."
    )


# ---------------------------------------------------------------------------
# Evidence integrity
# ---------------------------------------------------------------------------

def evidence_integrity(session: Session, evidence_items: List[Evidence]) -> Dict[str, Dict[str, Any]]:
    return {ev.evidence_id: verify_evidence_integrity(session, ev.evidence_id) for ev in evidence_items}


def integrity_label(check: Optional[Dict[str, Any]]) -> str:
    if not check:
        return "not checked"
    hash_part = {"verified": "hash verified", "mismatch": "HASH MISMATCH", "erased": "source content ERASED"}.get(check["hash_status"], "hash unavailable")
    excerpt_part = {
        "exact": "excerpt found",
        "normalized": "excerpt found (normalized)",
        "not_found": "EXCERPT NOT FOUND",
        "erased": "excerpt not checkable",
    }.get(check["excerpt_status"], "excerpt unavailable")
    return f"{hash_part}; {excerpt_part}"


def integrity_summary(checks: Dict[str, Dict[str, Any]]) -> str:
    if not checks:
        return "Integrity re-verification: NOT AVAILABLE (no evidence attached)."
    hashes = Counter(c["hash_status"] for c in checks.values())
    excerpts = Counter("found" if c["excerpt_found"] else c["excerpt_status"] for c in checks.values())
    return (
        f"Integrity re-verification of {len(checks)} evidence item(s): "
        f"hash verified {hashes.get('verified', 0)}, mismatch {hashes.get('mismatch', 0)}, unavailable {hashes.get('unavailable', 0)}"
        + (f", source content erased {hashes.get('erased', 0)}" if hashes.get('erased', 0) else "")
        + f"; excerpt found in source {excerpts.get('found', 0)}, not found {excerpts.get('not_found', 0)}, "
        f"unavailable {excerpts.get('unavailable', 0)}."
    )


# ---------------------------------------------------------------------------
# Computed analytics over the scoped documents
# ---------------------------------------------------------------------------

def narrative_section(session: Session, docs: List[Document], include_synthetic: bool) -> Tuple[str, Dict[str, Any]]:
    if not docs:
        return "NOT ESTABLISHED: the investigation has no in-scope documents.", {"narratives": []}
    doc_ids = [d.id for d in docs]
    rows = (
        session.query(NarrativeDocument.narrative_id, Document.publication_timestamp)
        .join(Document, Document.id == NarrativeDocument.document_id)
        .filter(NarrativeDocument.document_id.in_(doc_ids))
        .all()
    )
    by_narr: Dict[int, List[Any]] = {}
    for n_id, ts in rows:
        by_narr.setdefault(n_id, []).append(ts)
    narratives = session.query(Narrative).filter(Narrative.id.in_(list(by_narr))).order_by(Narrative.id).all() if by_narr else []
    if not include_synthetic:
        narratives = [n for n in narratives if not is_synthetic_narrative(n)]
    if not narratives:
        return (
            f"NOT ESTABLISHED: none of the {len(docs)} in-scope documents is associated with a narrative cluster.",
            {"narratives": []},
        )
    lines = [
        f"COMPUTED (input: {len(docs)} in-scope documents; narrative membership as recorded by the clustering pipeline; "
        "lifecycle metrics use only the in-scope documents of each narrative):"
    ]
    data = []
    for n in narratives:
        stamps = [ts for ts in by_narr.get(n.id, []) if ts is not None]
        lc = calculate_narrative_lifecycle([{"published_at": ts} for ts in stamps]) if stamps else {}
        data.append({"narrative_id": n.id, "name": n.name, "in_scope_documents": len(by_narr.get(n.id, [])), **{
            k: lc.get(k) for k in ("first_observed", "latest_observed", "peak_timestamp", "peak_volume", "lifecycle_phase")
        }})
        lines.append(
            f"- **{n.name}**: {len(by_narr.get(n.id, []))} in-scope document(s); first observed "
            f"{fmt_ts(lc.get('first_observed'))}; latest {fmt_ts(lc.get('latest_observed'))}; "
            f"peak {lc.get('peak_volume', 0)} document(s) on {lc.get('peak_timestamp') or 'N/A'}; "
            f"computed lifecycle phase: {lc.get('lifecycle_phase', 'N/A')}."
        )
    lines.append("- Small in-scope samples make lifecycle phases unstable; treat them as descriptive only.")
    return "\n".join(lines), {"narratives": data}


def network_section(docs: List[Document]) -> Tuple[str, Dict[str, Any]]:
    if len(docs) < 2:
        return (
            f"NOT ESTABLISHED: {len(docs)} in-scope document(s); at least 2 are required to compute network structure.",
            {"status": "NOT_ESTABLISHED"},
        )
    net_docs = docs[:NETWORK_DOCUMENT_CAP]
    doc_dicts = [
        {"id": d.id, "author": d.author, "text": d.text, "platform": d.platform, "published_at": d.publication_timestamp,
                     "source_type": d.declared_source_type}
        for d in net_docs
    ]
    G = build_network_graph(doc_dicts, min_edge_weight=1)
    # Zero-betweenness nodes bridge nothing; listing them as "highest" would be misleading.
    bridging = [b for b in find_bridging_nodes(G, top_k=5) if b.get("betweenness", 0) > 0]
    coord_input = [d for d in doc_dicts if d["published_at"] is not None][:COORDINATION_DOCUMENT_CAP]
    coord = detect_coordination_patterns(coord_input) if coord_input else {}
    capped = f" (most recent {len(net_docs)} of {len(docs)})" if len(net_docs) < len(docs) else ""
    lines = [
        f"COMPUTED (input: {len(net_docs)} in-scope documents{capped}): account/mention/hashtag/domain graph with "
        f"{G.number_of_nodes()} nodes and {G.number_of_edges()} edges."
    ]
    if bridging:
        lines.append(
            "- Highest-betweenness nodes: "
            + ", ".join(f"{b['node']} (betweenness {b['betweenness']:.3f})" for b in bridging)
            + "."
        )
    else:
        lines.append(
            "- Bridging nodes: NOT ESTABLISHED (no node lies on a path between other nodes; "
            "the graph has fewer than 3 nodes or no connecting edges)."
        )
    if coord:
        ratings = coord.get("indicator_ratings") or {}
        rating_text = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in ratings.items()) or "no indicator ratings"
        lines.append(
            f"- Coordination indicators (input: {len(coord_input)} documents): {coord.get('overall_status')}; "
            f"{rating_text}; {len(coord.get('participating_accounts', []))} account(s) exhibit at least one indicator."
        )
    lines.append(f"- {INTERPRETATION_BOUNDARY}")
    return "\n".join(lines), {
        "status": "COMPUTED",
        "input_documents": len(net_docs),
        "nodes": G.number_of_nodes(),
        "edges": G.number_of_edges(),
        "bridging_nodes": [b["node"] for b in bridging],
        "coordination_status": coord.get("overall_status") if coord else None,
    }


def propagation_section(docs: List[Document]) -> Tuple[str, Dict[str, Any]]:
    dated = [d for d in _drop_undated(docs) if d.publication_timestamp is not None]
    if len(dated) < 2:
        return (
            f"NOT ESTABLISHED: {len(dated)} in-scope document(s) with publication timestamps; at least 2 are required.",
            {"status": "NOT_ESTABLISHED"},
        )
    prop = analyze_cross_platform_propagation(
        [{"id": d.id, "platform": d.platform, "published_at": d.publication_timestamp, "text": d.text} for d in dated]
    )
    lags = prop.get("platform_time_lags") or {}
    platforms = len(lags)
    head = (
        f"COMPUTED (input: {len(dated)} in-scope documents across {platforms} platform(s)): earliest collected "
        f"appearance on {prop.get('first_observed_platform')} at {fmt_ts(prop.get('first_observed_timestamp'))}."
    )
    if platforms < 2:
        return (
            head + "\n- Cross-platform lag: NOT ESTABLISHED (all in-scope documents are on a single platform).\n"
            "- Chronological precedence within the collected sample does not establish origin or causality.",
            {"status": "SINGLE_PLATFORM", "origin_platform": prop.get("first_observed_platform")},
        )
    downstream = {p: h for p, h in lags.items() if p != prop.get("first_observed_platform")}
    lines = [
        head,
        "- First appearance per platform (hours after earliest): "
        + ", ".join(f"{p} +{h:.1f}h" for p, h in lags.items()) + ".",
        f"- Observed first-appearance lag range across downstream platforms: {min(downstream.values()):.1f} to "
        f"{max(downstream.values()):.1f} hours.",
        "- Chronological precedence within the collected sample does not establish origin or causality; earlier "
        "appearances may exist outside the collection.",
    ]
    return "\n".join(lines), {
        "status": "COMPUTED",
        "origin_platform": prop.get("first_observed_platform"),
        "platform_time_lags": lags,
    }


def _naive_utc(ts: Any) -> Any:
    if getattr(ts, "tzinfo", None) is not None:
        return ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts


def volume_change_section(docs: List[Document], window_days: int = 7) -> str:
    dated = sorted(_naive_utc(d.publication_timestamp) for d in _drop_undated(docs) if d.publication_timestamp is not None)
    if len(dated) < 2:
        return f"- NOT ESTABLISHED: {len(dated)} dated in-scope document(s); no baseline for comparison."
    latest = dated[-1]
    window = timedelta(days=window_days)
    current = sum(1 for ts in dated if latest - window < ts <= latest)
    prior = sum(1 for ts in dated if latest - 2 * window < ts <= latest - window)
    span_days = (latest - dated[0]).total_seconds() / 86400.0
    lines = [
        f"- COMPUTED: {current} in-scope document(s) published in the {window_days} days ending {latest.strftime('%Y-%m-%d')} "
        f"versus {prior} in the preceding {window_days} days (by source publication timestamp)."
    ]
    if span_days < 2 * window_days:
        lines.append(
            f"- The in-scope record spans only {span_days:.1f} days, so the comparison window is incomplete; "
            "any apparent change is NOT ESTABLISHED as a trend."
        )
    return "\n".join(lines)
