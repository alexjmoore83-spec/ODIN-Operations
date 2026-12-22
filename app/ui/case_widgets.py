"""
Shared case / evidence / finding / report widgets for the Investigations, Evidence and Reports pages.

Security contract (same as ``app.ui.components``): every dynamic value is HTML-escaped before it is
placed into ``unsafe_allow_html`` markup. Authorization is never decided here; lists are built only
from ``accessible_investigations`` / ``get_active_investigation`` and every mutating call goes through
the service layer with ``user=get_ui_user()``.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

import pandas as pd
import streamlit as st
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.database.models import AnalyticFinding, Document, DocumentAppearance, Evidence, Investigation, Source
from app.investigations.scoping import is_synthetic_document
from app.ui.components import (
    neutralize_markdown_media,
    rich_text_html,
    esc,
    finding_status_html,
    kpi_html,
    render_callout,
    render_citation_chip,
    render_evidence_card_html,
    render_kpi_grid,
    render_section_header,
    status_badge_html,
    clean_html,
)
from app.ui.context import accessible_investigations, get_active_investigation, get_ui_user

# Keys main.py also resets whenever the case scope changes.
SCOPE_RESET_KEYS = (
    "selected_evidence_id",
    "selected_network_node",
    "selected_geo_feature",
    "selected_propagation_event",
)
_FLASH_KEY = "_case_ui_flash"
NO_CASE = 0


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def fmt_dt(value: Any) -> str:
    """Compact UTC-ish timestamp for display (ISO strings or datetimes); 'n/a' when missing."""
    if value is None or value == "":
        return "n/a"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value)[:16].replace("T", " ")


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if isinstance(value, datetime) else None


def truncate(text: Any, n: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def case_label(inv: Any, width: int = 60) -> str:
    """Plain-text label for selectboxes (widgets never render HTML)."""
    return f"#{inv.id} · {truncate(inv.title, width)} [{inv.status or 'OPEN'}]"


# ---------------------------------------------------------------------------
# Flash messages (survive the single rerun that follows a successful action)
# ---------------------------------------------------------------------------

def flash(kind: str, message: str) -> None:
    st.session_state.setdefault(_FLASH_KEY, []).append((kind, str(message)))


def render_flash() -> None:
    for kind, message in st.session_state.pop(_FLASH_KEY, []) or []:
        fn = {"success": st.success, "warning": st.warning, "error": st.error}.get(kind, st.info)
        fn(message)  # st.success & co. render markdown without raw HTML


# ---------------------------------------------------------------------------
# Case scope (consistent with the sidebar selector in app/main.py, no rerun loops)
# ---------------------------------------------------------------------------

def set_active_investigation(inv_id: Optional[int]) -> None:
    """
    Change the active case exactly like the sidebar does: session state + ``?inv=`` query param.
    Never calls ``st.rerun``; intended for widget callbacks (which run *before* the next script
    run, so main.py and the sidebar already see the new scope) or right before a single
    action-triggered rerun.
    """
    st.session_state["active_investigation_id"] = inv_id or None
    for key in SCOPE_RESET_KEYS:
        st.session_state[key] = None
    if inv_id:
        st.query_params["inv"] = str(inv_id)
    elif "inv" in st.query_params:
        try:
            del st.query_params["inv"]
        except Exception:
            pass


def _on_case_selector_change(widget_key: str) -> None:
    set_active_investigation(st.session_state.get(widget_key) or None)


def requested_unavailable_case(accessible_ids: Iterable[int]) -> Optional[str]:
    """The ``?inv=`` value when it names a case the current user cannot open (else None)."""
    raw = st.query_params.get("inv")
    if not raw:
        return None
    try:
        req = int(raw)
    except (TypeError, ValueError):
        return str(raw)[:12]
    return None if req in set(accessible_ids) else str(req)


def render_case_selector(
    session: Session,
    key: str = "case_scope_selector",
    label: str = "Active investigation",
) -> Optional[Investigation]:
    """
    In-page case selector that mirrors the sidebar scope.

    * Options come from ``accessible_investigations`` only (authorization at the service boundary).
    * The widget value is re-synchronised from ``active_investigation_id`` before it is drawn, so a
      sidebar change is reflected here; a change made here updates state + query param once in an
      ``on_change`` callback. Nothing in this function calls ``st.rerun``.
    """
    invs = accessible_investigations(session)
    inv_map = {inv.id: inv for inv in invs}
    active = get_active_investigation(session)
    active_id = active.id if active is not None and active.id in inv_map else NO_CASE
    options = [NO_CASE] + list(inv_map.keys())

    if st.session_state.get(key) != active_id:
        st.session_state[key] = active_id

    def _fmt(val: int) -> str:
        if val == NO_CASE:
            return "— No case selected (global catalog) —"
        inv = inv_map.get(val)
        return case_label(inv) if inv else f"Investigation #{val}"

    st.selectbox(
        label,
        options=options,
        format_func=_fmt,
        key=key,
        on_change=_on_case_selector_change,
        args=(key,),
        help="Same scope as the sidebar 'Investigation context' selector. Only cases your account may access are listed.",
    )

    denied = requested_unavailable_case(inv_map.keys())
    if denied:
        render_callout(
            f"Investigation #{denied} was requested via the page link but is not available to your account "
            "(not authorized or does not exist). It has not been opened.",
            kind="warning",
            title="Requested case unavailable.",
        )
    return active if active_id != NO_CASE else None


def case_counts(inv: Investigation) -> Dict[str, int]:
    findings = list(inv.findings)
    return {
        "evidence": len(inv.evidence_items),
        "findings": len(findings),
        "validated": sum(1 for f in findings if f.analyst_validated),
        "drafts": sum(1 for f in findings if not f.analyst_validated),
    }


# ---------------------------------------------------------------------------
# Evidence rows (plain dicts; one eager query + one appearance query per page)
# ---------------------------------------------------------------------------

def _evidence_query(session: Session):
    return session.query(Evidence).options(
        joinedload(Evidence.document).joinedload(Document.source),
        joinedload(Evidence.source),
    )


def snippet_flags(session: Session, doc_ids: Iterable[int]) -> Dict[int, Optional[bool]]:
    """
    ``{document_id: True|False}`` from appearance metadata ``is_snippet_only`` (True if any appearance
    is snippet-only, mirroring the report data-scope rule). Documents without the flag are omitted
    (= unknown).
    """
    ids = sorted({int(d) for d in doc_ids if d})
    if not ids:
        return {}
    flags: Dict[int, Optional[bool]] = {}
    rows = (
        session.query(DocumentAppearance.document_id, DocumentAppearance.raw_metadata)
        .filter(DocumentAppearance.document_id.in_(ids))
        .all()
    )
    for doc_id, raw in rows:
        try:
            meta = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(meta, dict) and "is_snippet_only" in meta:
            flags[doc_id] = bool(flags.get(doc_id)) or meta.get("is_snippet_only") is True
    return flags


def evidence_to_row(ev: Evidence, snippet: Optional[bool] = None) -> Dict[str, Any]:
    doc = ev.document
    src = ev.source or (doc.source if doc is not None else None)
    return {
        "evidence_id": ev.evidence_id,
        "evidence_type": ev.evidence_type or "text_excerpt",
        "excerpt": ev.excerpt or "",
        "analyst_notes": ev.analyst_notes,
        "investigation_id": ev.investigation_id,
        "document_id": doc.id if doc is not None else None,
        "document_title": doc.title if doc is not None else None,
        "platform": (doc.platform if doc is not None else None) or (src.platform if src else "unknown"),
        "author": (doc.author if doc is not None else None) or "unknown",
        "source_name": src.name if src else "Direct import",
        "source_url": (doc.url if doc is not None else None) or (src.url if src else None),
        "publication_timestamp": _iso(doc.publication_timestamp) if doc is not None else None,
        "document_collected_at": _iso(doc.collection_timestamp) if doc is not None else None,
        "evidence_minted_at": _iso(ev.collected_at),
        "content_hash_sha256": doc.content_hash if doc is not None else None,
        "language": (doc.language if doc is not None else None) or "en",
        "is_synthetic": bool(doc is not None and is_synthetic_document(doc)),
        "is_snippet_only": snippet,
    }


def rows_for_evidence(session: Session, items: Sequence[Evidence]) -> List[Dict[str, Any]]:
    flags = snippet_flags(session, [e.document_id for e in items])
    return [evidence_to_row(e, flags.get(e.document_id)) for e in items]


def case_evidence_rows(session: Session, investigation_id: int) -> List[Dict[str, Any]]:
    items = (
        _evidence_query(session)
        .filter(Evidence.investigation_id == investigation_id)
        .order_by(Evidence.id.asc())
        .all()
    )
    return rows_for_evidence(session, items)


def evidence_search_query(
    session: Session,
    scope_investigation_id: Optional[int],
    term: Optional[str],
    eager: bool = True,
):
    """
    Evidence registry query for one scope: an authorized case (``scope_investigation_id``) or the
    global catalog of *unassigned* evidence (``None``). Evidence attached to other cases is never
    included. Use ``eager=False`` for ``.count()``.
    """
    base = _evidence_query(session) if eager else session.query(Evidence)
    q = base.outerjoin(Document, Evidence.document_id == Document.id).outerjoin(
        Source, Evidence.source_id == Source.id
    )
    if scope_investigation_id:
        q = q.filter(Evidence.investigation_id == scope_investigation_id)
    else:
        q = q.filter(Evidence.investigation_id.is_(None))
        # Catalog policy: a case-restricted analyst does not browse unassigned evidence.
        from app.investigations.scoping import catalog_restricted
        from app.ui.context import get_ui_user

        if catalog_restricted(get_ui_user()):
            q = q.filter(Evidence.id == -1)
    if term and term.strip():
        like = f"%{term.strip()}%"
        q = q.filter(
            or_(
                Evidence.evidence_id.ilike(like),
                Evidence.excerpt.ilike(like),
                Evidence.evidence_type.ilike(like),
                Evidence.analyst_notes.ilike(like),
                Document.author.ilike(like),
                Document.title.ilike(like),
                Source.name.ilike(like),
            )
        )
    return q


def evidence_dataframe(rows: Sequence[Dict[str, Any]], case_id: Optional[int] = None) -> pd.DataFrame:
    def _scope(r):
        if r["investigation_id"] is None:
            return "Unassigned catalog"
        return f"Case #{r['investigation_id']}" + (" (active)" if r["investigation_id"] == case_id else "")

    def _text(r):
        if r["is_snippet_only"] is True:
            return "Snippet only"
        if r["is_snippet_only"] is False:
            return "Full text"
        return "Unknown"

    data = [
        {
            "Token": r["evidence_id"],
            "Scope": _scope(r),
            "Type": r["evidence_type"],
            "Excerpt": truncate(r["excerpt"], 160),
            "Platform": r["platform"],
            "Author": r["author"],
            "Published (source)": r["publication_timestamp"],
            "Collected (platform)": r["document_collected_at"],
            "Text": _text(r),
            "Synthetic": "⧉ yes" if r["is_synthetic"] else "no",
        }
        for r in rows
    ]
    df = pd.DataFrame(data)
    if not df.empty:
        for col in ("Published (source)", "Collected (platform)"):
            df[col] = pd.to_datetime(df[col], errors="coerce", utc=True)
    return df


EVIDENCE_COLUMN_CONFIG = {
    "Token": st.column_config.TextColumn("Token", width="medium", help="Authoritative EVID token (shown in full; never truncated)"),
    "Scope": st.column_config.TextColumn("Scope", width="small"),
    "Excerpt": st.column_config.TextColumn("Excerpt", width="large"),
    "Published (source)": st.column_config.DatetimeColumn(
        "Published (source)", format="YYYY-MM-DD HH:mm", help="Publication time as reported by the source"
    ),
    "Collected (platform)": st.column_config.DatetimeColumn(
        "Collected (platform)", format="YYYY-MM-DD HH:mm", help="When this platform ingested the document"
    ),
    "Text": st.column_config.TextColumn(
        "Text", width="small", help="From collection metadata is_snippet_only (Unknown = no metadata)"
    ),
}


def render_evidence_table(rows: Sequence[Dict[str, Any]], case_id: Optional[int] = None, height: Optional[int] = None):
    df = evidence_dataframe(rows, case_id)
    kwargs: Dict[str, Any] = {"hide_index": True, "width": "stretch", "column_config": EVIDENCE_COLUMN_CONFIG}
    if height:
        kwargs["height"] = height
    st.dataframe(df, **kwargs)


# ---------------------------------------------------------------------------
# Evidence cards (integrity + synthetic + snippet labelling)
# ---------------------------------------------------------------------------

def integrity_badges_html(integrity: Optional[Dict[str, Any]], is_synthetic: bool) -> str:
    if not integrity:
        return status_badge_html("not_established", "integrity not checked")
    hs = integrity.get("hash_status", "unavailable")
    xs = integrity.get("excerpt_status", "unavailable")
    if hs == "verified":
        hash_badge = status_badge_html("validated", "hash verified")
    elif hs == "mismatch" and is_synthetic:
        hash_badge = status_badge_html("synthetic", "synthetic fixture hash scheme")
    elif hs == "mismatch":
        hash_badge = status_badge_html("unsupported", "hash mismatch")
    elif hs == "erased":
        hash_badge = status_badge_html("not_established", "source erased on request")
    else:
        hash_badge = status_badge_html("not_established", "hash unavailable")
    if xs in ("exact", "normalized"):
        ex_badge = status_badge_html("validated", "excerpt in source" + (" (normalized)" if xs == "normalized" else ""))
    elif xs == "not_found":
        ex_badge = status_badge_html("unsupported", "excerpt not in source")
    elif xs == "erased":
        ex_badge = status_badge_html("not_established", "excerpt erased")
    else:
        ex_badge = status_badge_html("not_established", "excerpt unchecked")
    return hash_badge + ex_badge


def evidence_card_html(
    row: Dict[str, Any],
    integrity: Optional[Dict[str, Any]] = None,
    scope_tag: Optional[str] = None,
) -> str:
    """Evidence card (escaped) with provenance, integrity, synthetic and snippet-only labelling."""
    prov = {
        "source_name": row.get("source_name"),
        "platform": row.get("platform"),
        "author": row.get("author"),
        "publication_timestamp": fmt_dt(row.get("publication_timestamp")),
        # Document collection time (platform ingest) -- not the evidence minting time.
        "collected_at": fmt_dt(row.get("document_collected_at")),
        "content_hash_sha256": row.get("content_hash_sha256"),
        "source_url": row.get("source_url"),
    }
    card = render_evidence_card_html(
        ev_id=row["evidence_id"],
        excerpt=row.get("excerpt") or "",
        prov=prov,
        evidence_type=row.get("evidence_type") or "text_excerpt",
        analyst_notes=row.get("analyst_notes"),
        scope_tag=scope_tag,
        integrity=None,
    )
    badges = [integrity_badges_html(integrity, bool(row.get("is_synthetic")))]
    if row.get("is_snippet_only") is True:
        badges.append(status_badge_html("warning", "snippet only · full text not collected"))
    elif row.get("is_snippet_only") is False:
        badges.append(status_badge_html("observed", "full text collected"))
    if row.get("is_synthetic"):
        badges.append(status_badge_html("synthetic"))
    extra = (
        f'<div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center; margin-top:6px;">{"".join(badges)}'
        f'<span class="mono" style="font-size:0.68rem; color: var(--text-dim);">EVID MINTED {esc(fmt_dt(row.get("evidence_minted_at")))}'
        f' · DOC #{esc(row.get("document_id") or "n/a")}</span></div>'
    )
    if card.endswith("</div>"):
        return card[: -len("</div>")] + extra + "</div>"
    return card + extra


def render_evidence_card(row: Dict[str, Any], integrity: Optional[Dict[str, Any]] = None, scope_tag: Optional[str] = None):
    st.markdown(evidence_card_html(row, integrity, scope_tag), unsafe_allow_html=True)
    if integrity and integrity.get("hash_status") == "mismatch" and row.get("is_synthetic"):
        st.caption(
            "Hash note: synthetic seed documents were hashed with a different scheme (text + counter + timestamp) "
            "at generation time, so a recomputed SHA-256 legitimately differs. This is not evidence of tampering."
        )


# ---------------------------------------------------------------------------
# Excerpt validation (minting)
# ---------------------------------------------------------------------------

def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def excerpt_match(excerpt: str, source_text: str) -> Optional[str]:
    """'exact' | 'normalized' when the excerpt occurs verbatim in the source text, else None."""
    ex = (excerpt or "").strip()
    if not ex or not source_text:
        return None
    if ex in source_text:
        return "exact"
    if _norm_ws(ex) in _norm_ws(source_text):
        return "normalized"
    return None


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------

def resolve_citations(session: Session, investigation_id: int, tokens: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """
    Resolve EVID tokens against the registry in one query.
    status: in_case | catalog (unassigned) | other_case | missing. Provenance is only returned for
    in-case or unassigned catalog evidence (never for evidence owned by another case).
    """
    toks = sorted({t for t in tokens if t})
    if not toks:
        return {}
    found = {e.evidence_id: e for e in _evidence_query(session).filter(Evidence.evidence_id.in_(toks)).all()}
    flags = snippet_flags(session, [e.document_id for e in found.values()])
    out: Dict[str, Dict[str, Any]] = {}
    for t in toks:
        ev = found.get(t)
        if ev is None:
            out[t] = {"status": "missing", "row": None}
        elif ev.investigation_id == investigation_id:
            out[t] = {"status": "in_case", "row": evidence_to_row(ev, flags.get(ev.document_id))}
        elif ev.investigation_id is None:
            out[t] = {"status": "catalog", "row": evidence_to_row(ev, flags.get(ev.document_id))}
        else:
            out[t] = {"status": "other_case", "row": None}
    return out


_CITE_STATUS = {
    "in_case": ("observed", "in case"),
    "catalog": ("not_established", "unassigned catalog"),
    "other_case": ("unsupported", "not attached to this case"),
    "missing": ("unsupported", "not in registry"),
}


def citation_chips_html(tokens: Sequence[str], resolved: Dict[str, Dict[str, Any]]) -> str:
    if not tokens:
        return '<span style="color: var(--text-dim); font-style: italic;">No evidence cited</span>'
    parts = []
    for tok in tokens:
        info = resolved.get(tok, {"status": "missing", "row": None})
        kind, label = _CITE_STATUS.get(info["status"], _CITE_STATUS["missing"])
        row = info.get("row")
        prov = ""
        if row:
            prov = (
                f'<span class="mono" style="font-size:0.68rem; color: var(--text-dim);">'
                f'{esc(row["platform"])} · @{esc(row["author"])} · pub {esc(fmt_dt(row["publication_timestamp"]))}</span>'
            )
        parts.append(
            f'<span style="display:inline-flex; gap:6px; align-items:center; flex-wrap:wrap; margin:2px 10px 2px 0;">'
            f"{render_citation_chip(tok)}{status_badge_html(kind, label)}{prov}</span>"
        )
    return "".join(parts)


def finding_card_html(finding: AnalyticFinding, resolved: Dict[str, Dict[str, Any]]) -> str:
    validated = bool(finding.analyst_validated)
    accent = "var(--success-emerald)" if validated else "var(--accent-amber)"
    tokens = finding.get_evidence_ids()
    recorded = fmt_dt(finding.created_at)
    return clean_html(f"""
    <div class="neo-panel" style="border-left: 3px solid {accent};" role="article" aria-label="Finding {esc(finding.id)}">
        <div class="neo-panel-title">
            <span>Finding #{esc(finding.id)}</span>
            <span>{finding_status_html(validated)}</span>
        </div>
        <div style="color: var(--text-primary); font-size: 0.92rem; line-height: 1.5; background: var(--bg-sunken); padding: 10px 12px; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle);">{rich_text_html(finding.finding)}</div>
        <div class="telemetry-box" style="margin-top: 8px;">
            CONFIDENCE <strong style="color: var(--accent-cyan);">{esc(finding.confidence or 'Unspecified')}</strong>
            · METHODOLOGY <span style="color: var(--text-secondary);">{esc(finding.methodology or 'Not recorded')}</span>
            · RECORDED {esc(recorded)}
        </div>
        <div style="margin-top: 8px; font-size: 0.74rem; color: var(--text-dim);">CITATIONS</div>
        <div style="display:flex; flex-wrap: wrap;">{citation_chips_html(tokens, resolved)}</div>
    </div>
    """)


def findings_dataframe(findings: Sequence[AnalyticFinding]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ID": f.id,
                "Status": "✓ HUMAN VALIDATED" if f.analyst_validated else "◐ REQUIRES VALIDATION",
                "Confidence": f.confidence or "Unspecified",
                "Finding": truncate(f.finding, 180),
                "Citations": len(f.get_evidence_ids()),
                "Recorded": f.created_at,
            }
            for f in findings
        ]
    )


def findings_csv_rows(inv: Investigation) -> List[Dict[str, Any]]:
    return [
        {
            "id": f.id,
            "investigation_id": inv.id,
            "finding": f.finding,
            "confidence": f.confidence,
            "evidence_ids": f.get_evidence_ids(),
            "analyst_validated": bool(f.analyst_validated),
        }
        for f in inv.findings
    ]


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

def render_data_scope_disclosure(scope: Optional[Dict[str, Any]]) -> None:
    """Data-scope disclosure returned by the report generators (all values computed, none templated)."""
    if not scope:
        render_callout("This report did not include a data-scope disclosure.", kind="warning")
        return
    share = scope.get("snippet_only_share")
    if scope.get("snippet_metadata_available") and share is not None:
        snippet_val = f"{share * 100:.1f}%"
        snippet_sub = f"{scope.get('snippet_only_document_count', 0)} of {scope.get('document_count', 0)} docs"
    else:
        snippet_val, snippet_sub = "n/a", "no is_snippet_only metadata in scope"
    render_kpi_grid([
        kpi_html("Documents in scope", scope.get("document_count", 0),
                 f"{scope.get('documents_via_evidence', 0)} via evidence · "
                 f"{scope.get('documents_via_collection_metadata', 0)} via collection metadata only", kind="computed"),
        kpi_html("Evidence attached", scope.get("evidence_count", 0),
                 f"{scope.get('evidence_without_document', 0)} without source document", kind="DB count"),
        kpi_html("Snippet-only share", snippet_val, snippet_sub, kind="computed", accent="var(--accent-amber)"),
        kpi_html("Appearances", scope.get("appearance_count", 0), "publisher/platform appearances", kind="DB count",
                 accent="var(--accent-purple)"),
    ])
    pub = scope.get("publication_range") or {}
    col = scope.get("collection_range") or {}
    platforms = scope.get("platform_counts") or {}
    plat_txt = ", ".join(f"{p} ({n})" for p, n in platforms.items()) or "n/a (no documents in scope)"
    missing_pub = scope.get("documents_missing_publication_timestamp") or 0
    st.markdown(
        clean_html(f"""
        <div class="telemetry-box" style="font-size: 0.74rem; line-height: 1.7;">
            <div>PUBLICATION RANGE <span style="color: var(--text-dim);">(as reported by sources)</span>
                <strong style="color: var(--text-secondary);">{esc(fmt_dt(pub.get('earliest')))} → {esc(fmt_dt(pub.get('latest')))}</strong>
                {f'· {esc(missing_pub)} doc(s) without publication time' if missing_pub else ''}</div>
            <div>COLLECTION RANGE <span style="color: var(--text-dim);">(when this platform ingested them)</span>
                <strong style="color: var(--text-secondary);">{esc(fmt_dt(col.get('earliest')))} → {esc(fmt_dt(col.get('latest')))}</strong></div>
            <div>PLATFORMS <span style="color: var(--text-secondary);">{esc(plat_txt)}</span></div>
        </div>
        """),
        unsafe_allow_html=True,
    )
    if scope.get("synthetic_documents_excluded"):
        render_callout(
            f"{scope['synthetic_documents_excluded']} synthetic test-fixture document(s) linked to this case were excluded.",
            kind="info",
        )
    if scope.get("contains_synthetic_data"):
        render_callout(
            "This investigation contains synthetic test-fixture records. Nothing in this report describes "
            "real-world events, actors, or sources.",
            kind="synthetic",
            title="Synthetic data.",
        )


def render_findings_summary(report: Dict[str, Any], inv: Investigation) -> None:
    summary = report.get("findings_summary") or {}
    n_val = int(summary.get("validated_count", 0) or 0)
    n_draft = int(summary.get("draft_count", 0) or 0)
    st.markdown(
        f'<div style="display:flex; gap:8px; flex-wrap:wrap; margin: 4px 0 8px 0;">'
        f'{status_badge_html("validated", f"{n_val} human-validated")}'
        f'{status_badge_html("draft", f"{n_draft} draft · requires validation")}</div>',
        unsafe_allow_html=True,
    )
    st.caption(
        "Only human-validated findings carry analytic weight in the report; drafts are listed separately and "
        "marked [REQUIRES VALIDATION]. Counts reflect the moment the report was generated."
    )
    findings = sorted(inv.findings, key=lambda f: f.id or 0)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Validated findings**")
        val = [f for f in findings if f.analyst_validated]
        if val:
            st.dataframe(findings_dataframe(val)[["ID", "Confidence", "Finding", "Citations"]], hide_index=True, width="stretch")
        else:
            st.caption("None. Overall confidence is NOT ESTABLISHED until an administrator validates a finding.")
    with c2:
        st.markdown("**Draft findings (not validated)**")
        drafts = [f for f in findings if not f.analyst_validated]
        if drafts:
            st.dataframe(findings_dataframe(drafts)[["ID", "Confidence", "Finding", "Citations"]], hide_index=True, width="stretch")
        else:
            st.caption("None.")


def _report_state_key(prefix: str) -> str:
    return f"{prefix}_generated_report"


def generate_report_for_ui(
    session: Session,
    investigation_id: int,
    generator: Callable[..., Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Call a report generator with the authenticated user; show access/validation errors in the UI."""
    from app.investigations.access import InvestigationAccessDenied

    try:
        return generator(session, investigation_id, user=get_ui_user())
    except InvestigationAccessDenied as exc:
        st.error(f"🔒 {exc}")
    except ValueError as exc:
        st.error(f"Report could not be generated: {exc}")
    return None


def render_report_panel(session: Session, inv: Investigation, key_prefix: str) -> None:
    """Generate (with user=), disclose data scope, separate validated vs draft findings, preview and export."""
    from app.reporting.analyst_report import generate_analyst_report
    from app.reporting.executive_summary import generate_executive_brief
    from app.reporting.export import export_findings_to_csv, export_to_html, export_to_json, export_to_markdown

    state_key = _report_state_key(key_prefix)
    b1, b2 = st.columns(2)
    with b1:
        if st.button("📑 Generate Analyst Report · 13 sections", key=f"{key_prefix}_btn_analyst", type="primary", width="stretch"):
            with st.spinner("Computing analyst report from case scope…"):
                rep = generate_report_for_ui(session, inv.id, generate_analyst_report)
            if rep:
                st.session_state[state_key] = rep
        st.caption("Full product: research question, evidence grounding, network, propagation, validation state.")
    with b2:
        if st.button("📊 Generate Executive Brief · 8 sections", key=f"{key_prefix}_btn_exec", width="stretch"):
            with st.spinner("Computing executive brief…"):
                rep = generate_report_for_ui(session, inv.id, generate_executive_brief)
            if rep:
                st.session_state[state_key] = rep
        st.caption("Decision-maker summary of validated findings and observed changes.")

    report = st.session_state.get(state_key)
    if not report or report.get("investigation_id") != inv.id:
        st.caption("No report generated for this case in this session yet. Reports are computed on demand from the case scope.")
        return

    rtype = report.get("report_type", "Report")
    render_section_header(f"{rtype} · data scope", "What this product was computed from", badge="COMPUTED")
    render_data_scope_disclosure(report.get("data_scope"))

    render_section_header("Findings basis", "Validated vs draft findings")
    render_findings_summary(report, inv)

    render_section_header("Export", f"{rtype} for case #{inv.id}")
    slug = re.sub(r"[^a-z0-9]+", "_", str(rtype).lower()).strip("_") or "report"
    e1, e2, e3, e4 = st.columns(4)
    e1.download_button("📥 Markdown (.md)", data=export_to_markdown(report), file_name=f"{slug}_{inv.id}.md",
                       mime="text/markdown", key=f"{key_prefix}_dl_md", width="stretch")
    e2.download_button("🌐 HTML (.html)", data=export_to_html(report), file_name=f"{slug}_{inv.id}.html",
                       mime="text/html", key=f"{key_prefix}_dl_html", width="stretch")
    e3.download_button("⚙️ JSON (.json)", data=export_to_json(report), file_name=f"{slug}_{inv.id}.json",
                       mime="application/json", key=f"{key_prefix}_dl_json", width="stretch")
    e4.download_button("📊 Findings (.csv)", data=export_findings_to_csv(findings_csv_rows(inv)),
                       file_name=f"findings_investigation_{inv.id}.csv", mime="text/csv",
                       key=f"{key_prefix}_dl_csv", width="stretch")

    render_section_header(
        f"Preview · {rtype}",
        f"{truncate(report.get('title', ''), 80)} · generated {fmt_dt(report.get('generated_at'))} UTC",
    )
    with st.container(border=True):
        # Report markdown contains collected third-party text and analyst input: render as markdown only,
        # never with unsafe_allow_html.
        # Remote images in collected text would be fetched by the analyst's browser: neutralize them.
        st.markdown(neutralize_markdown_media(report.get("markdown", "")))


# ---------------------------------------------------------------------------
# Case bundle export (administrator only)
# ---------------------------------------------------------------------------

def build_case_bundle_bytes(session: Session, investigation_id: int, user: Any) -> tuple[bytes, str]:
    """Export a case bundle to a private temp directory and return (bytes, file name). Admin-only (service-enforced)."""
    from app.cases import export_investigation_bundle

    tmp_dir = Path(tempfile.mkdtemp(prefix="odin_case_export_"))
    try:
        path = export_investigation_bundle(session, investigation_id, tmp_dir, user=user)
        return Path(path).read_bytes(), Path(path).name
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def render_case_bundle_export(session: Session, inv: Investigation, key_prefix: str) -> None:
    from app.auth.rbac import can_export_case_bundles
    from app.cases.exceptions import CaseBundleError

    user = get_ui_user()
    allowed = bool(user is not None and can_export_case_bundles(user))
    state_key = f"{key_prefix}_case_bundle"
    st.caption(
        "Portable, integrity-hashed .odin-case bundle of this case (evidence, findings, hypotheses, scoped documents). "
        "Administrator only."
    )
    if st.button(
        "📦 Prepare case bundle",
        key=f"{key_prefix}_btn_bundle",
        disabled=not allowed,
        help=None if allowed else "Administrator privileges required to export case bundles.",
    ):
        try:
            with st.spinner("Packaging case bundle…"):
                data, name = build_case_bundle_bytes(session, inv.id, user)
            st.session_state[state_key] = {"inv": inv.id, "data": data, "name": name}
        except CaseBundleError as exc:
            st.error(str(exc))
    if not allowed:
        st.caption("🔒 Your account cannot export case bundles.")
    bundle = st.session_state.get(state_key)
    if allowed and bundle and bundle.get("inv") == inv.id:
        st.download_button(
            f"📥 Download {bundle['name']}",
            data=bundle["data"],
            file_name=bundle["name"],
            mime="application/zip",
            key=f"{key_prefix}_dl_bundle",
        )
