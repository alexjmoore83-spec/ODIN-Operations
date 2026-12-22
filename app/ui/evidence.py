"""
Evidence & Provenance Registry.

Case-scoped evidence registry (active authorized case, or the explicitly labelled global catalog of
*unassigned* evidence), provenance + integrity re-verification, evidence minting from verbatim source
excerpts, and bounded source-document search.

Security: all dynamic text is HTML-escaped (components / case_widgets helpers); widgets never render
HTML. Evidence attached to other cases is never listed. Mutations go through
``create_evidence_item`` and ``attach_evidence_to_investigation`` / ``detach_evidence_from_investigation``.
"""

from __future__ import annotations

from typing import Any, List, Optional

import streamlit as st
from sqlalchemy.orm import Session, joinedload

from app.database.models import Document, Evidence, Source
from app.evidence.provenance import EvidenceMintingError, create_evidence_item, verify_evidence_integrity
from app.investigations.access import can_view_investigation
from app.investigations.scoping import catalog_restricted, document_visibility, get_investigation_document_ids, is_synthetic_document
from app.investigations.workflow import attach_evidence_to_investigation, detach_evidence_from_investigation
from app.ui.case_widgets import (
    case_counts,
    case_label,
    evidence_search_query,
    excerpt_match,
    flash,
    fmt_dt,
    render_evidence_card,
    render_evidence_table,
    render_flash,
    rows_for_evidence,
    snippet_flags,
    truncate,
)
from app.ui.components import (
    clean_html,
    esc,
    kpi_html,
    render_callout,
    render_empty_state,
    render_investigation_banner,
    render_kpi_grid,
    render_section_header,
    render_workspace_header,
    status_badge_html,
)
from app.ui.context import accessible_investigations, get_active_investigation, get_ui_user
from app.ui.multilingual import is_multilingual_document, render_multilingual_content_view

EVIDENCE_TYPES = ["text_excerpt", "telemetry", "metadata", "coordination_cluster"]
DOC_SEARCH_LIMIT = 25
CASE_DOC_PICKER_LIMIT = 300
DOC_PREVIEW_CHARS = 600
MINT_DOC_KEY = "ev_mint_doc_id"


def render_evidence_view(session: Session):
    render_workspace_header(
        title="Evidence & Provenance Registry",
        subtitle="Verbatim source excerpts bound to documents, sources and SHA-256 content hashes",
        badge="OSINT AUDIT",
        eyebrow="EVIDENCE · PROVENANCE · INTEGRITY",
    )
    render_flash()

    active_inv = get_active_investigation(session)
    if active_inv is not None:
        c = case_counts(active_inv)
        render_investigation_banner(active_inv, c["evidence"], c["findings"], c["validated"])
    else:
        render_investigation_banner(None)

    case_ev = (
        session.query(Evidence).filter(Evidence.investigation_id == active_inv.id).count() if active_inv else None
    )
    restricted = catalog_restricted(get_ui_user())
    unassigned = 0 if restricted else session.query(Evidence).filter(Evidence.investigation_id.is_(None)).count()
    render_kpi_grid([
        kpi_html(
            "Case evidence",
            case_ev if case_ev is not None else "n/a",
            f"attached to case #{active_inv.id}" if active_inv else "no active case",
            kind="DB count" if active_inv else "n/a",
        ),
        kpi_html("Unassigned catalog evidence", "restricted" if restricted else unassigned,
                 "not available to case-restricted accounts" if restricted else "minted, not attached to any case",
                 kind="n/a" if restricted else "DB count", accent="var(--accent-teal)"),
        kpi_html("Source documents", "restricted" if restricted else session.query(Document).count(),
                 "visible through your cases only" if restricted else "global document corpus",
                 kind="n/a" if restricted else "DB count", accent="var(--accent-purple)"),
        kpi_html("Sources", session.query(Source).count(), "publishers & feeds", kind="DB count",
                 accent="var(--accent-amber)"),
    ])

    tab_registry, tab_mint, tab_docs = st.tabs([
        "📑 Evidence registry",
        "⚡ Mint evidence",
        "🔍 Source documents",
    ])
    with tab_registry:
        _render_registry(session, active_inv)
    with tab_mint:
        _render_mint(session, active_inv)
    with tab_docs:
        _render_document_search(session, active_inv)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def _scope_options(active_inv: Any) -> List[str]:
    return ["case", "catalog"] if active_inv is not None else ["catalog"]


def _scope_label(active_inv: Any, val: str) -> str:
    if val == "case" and active_inv is not None:
        return f"Active case #{active_inv.id}"
    return "Global catalog (unassigned evidence)"


def _render_registry(session: Session, active_inv: Any) -> None:
    active_id = active_inv.id if active_inv is not None else 0
    c1, c2, c3 = st.columns([3, 5, 2], vertical_alignment="bottom")
    with c1:
        scope = st.radio(
            "Registry scope",
            _scope_options(active_inv),
            format_func=lambda v: _scope_label(active_inv, v),
            key=f"ev_registry_scope_{active_id}",
            help="Evidence attached to other investigations is never listed here.",
        )
    with c2:
        term = st.text_input(
            "Search evidence",
            placeholder="EVID token, excerpt keyword, notes, author, title or source…",
            key="ev_registry_search",
        )
    with c3:
        limit = st.selectbox("Rows", [25, 50, 100], key="ev_registry_limit")

    scope_case_id = active_inv.id if (scope == "case" and active_inv is not None) else None
    if active_inv is None:
        st.caption("No active case: showing the global catalog of unassigned evidence. Select a case in the sidebar to scope the registry.")

    total = evidence_search_query(session, scope_case_id, term, eager=False).count()
    items = evidence_search_query(session, scope_case_id, term).order_by(Evidence.id.desc()).limit(int(limit)).all()
    rows = rows_for_evidence(session, items)
    st.caption(f"Showing {len(rows)} of {total} evidence record(s) · {_scope_label(active_inv, scope)}.")

    if not rows:
        render_empty_state(
            "No evidence in this scope",
            "Adjust the search, switch scope, or mint evidence from a source document (⚡ tab).",
            "📁",
        )
        return

    render_evidence_table(rows, case_id=scope_case_id, height=min(460, 38 + 35 * len(rows)))

    render_section_header("Inspect evidence", "Provenance, integrity re-verification and case actions")
    by_token = {r["evidence_id"]: r for r in rows}
    docs = {e.evidence_id: e.document for e in items}
    token = st.selectbox(
        "Evidence record",
        list(by_token.keys()),
        format_func=lambda t: f"{t} — {truncate(by_token[t]['excerpt'], 80)}",
        key=f"ev_inspect_{scope}_{active_id}",
    )
    row = by_token[token]
    integrity = verify_evidence_integrity(session, token)
    tag = f"case #{row['investigation_id']}" if row["investigation_id"] else "unassigned catalog"
    render_evidence_card(row, integrity, scope_tag=tag)
    with st.expander("Integrity check details", expanded=False):
        for msg in integrity.get("messages", []):
            st.caption(f"• {msg}")
        st.caption(
            f"Stored hash: `{integrity.get('stored_hash') or 'n/a'}` · recomputed: `{integrity.get('computed_hash') or 'n/a'}` "
            f"· checked {fmt_dt(integrity.get('checked_at'))} UTC"
        )
    doc = docs.get(token)
    if doc is not None and is_multilingual_document(doc):
        render_multilingual_content_view(doc, excerpt=row["excerpt"], key_prefix=f"ev_insp_{token}")

    if active_inv is None:
        st.caption("Select an active case to attach this record.")
        return
    if row["investigation_id"] == active_inv.id:
        if st.button(f"✕ Detach {token} from case #{active_inv.id}", key=f"detach_ev_btn_{token}",
                     help="The evidence record is preserved in the global catalog"):
            _, ok, msg = detach_evidence_from_investigation(session, active_inv.id, token, user=get_ui_user())
            if ok:
                flash("success", msg)
                st.rerun()
            else:
                st.error(msg)
    elif row["investigation_id"] is None:
        if st.button(f"📎 Attach {token} to case #{active_inv.id}", key=f"attach_ev_btn_{token}", type="primary"):
            _, ok, msg = attach_evidence_to_investigation(session, active_inv.id, token, user=get_ui_user())
            if ok:
                flash("success", msg)
                st.rerun()
            else:
                st.warning(msg)


# ---------------------------------------------------------------------------
# Minting
# ---------------------------------------------------------------------------

def _doc_source_key(active_inv: Any) -> str:
    return f"ev_mint_doc_source_{active_inv.id if active_inv is not None else 0}"


def _doc_badges_html(doc: Document, snippet: Optional[bool]) -> str:
    badges = []
    if is_synthetic_document(doc):
        badges.append(status_badge_html("synthetic"))
    if snippet is True:
        badges.append(status_badge_html("warning", "snippet only · full text not collected"))
    elif snippet is False:
        badges.append(status_badge_html("observed", "full text collected"))
    else:
        badges.append(status_badge_html("not_established", "snippet metadata n/a"))
    if doc.language and doc.language != "en":
        badges.append(status_badge_html("info", f"lang {doc.language}"))
    return "".join(badges)


def _doc_header_html(doc: Document, snippet: Optional[bool], body: Optional[str] = None) -> str:
    body_html = (
        f'<div style="font-size:0.84rem; color: var(--text-primary); line-height:1.45; white-space: pre-wrap; '
        f'background: var(--bg-sunken); padding: 8px 10px; border-radius: var(--radius-sm); margin: 6px 0; '
        f'border: 1px solid var(--border-subtle);">{esc(body)}</div>'
        if body is not None else ""
    )
    return clean_html(f"""
    <div class="evid-card">
        <div style="display:flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; align-items: center;">
            <span style="font-size:0.78rem; font-weight:700; color: var(--accent-cyan);">DOC #{esc(doc.id)} · {esc(truncate(doc.title or 'Untitled', 120))}</span>
            <span class="mono" style="font-size:0.70rem; color: var(--text-dim);">{esc(doc.platform)}</span>
        </div>
        {body_html}
        <div class="telemetry-box" style="margin-top: 4px;">
            <div style="display:flex; gap: 16px; flex-wrap: wrap;">
                <span>AUTHOR <strong style="color: var(--text-secondary);">@{esc(doc.author or 'unknown')}</strong></span>
                <span>PUBLISHED (source) <span style="color: var(--text-muted);">{esc(fmt_dt(doc.publication_timestamp))}</span></span>
                <span>COLLECTED (platform) <span style="color: var(--text-muted);">{esc(fmt_dt(doc.collection_timestamp))}</span></span>
                <span>SHA-256 <code>{esc(str(doc.content_hash or 'n/a')[:16])}…</code></span>
            </div>
        </div>
        <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:6px;">{_doc_badges_html(doc, snippet)}</div>
    </div>
    """)


def _pick_mint_document(session: Session, active_inv: Any) -> Optional[Document]:
    options = ["case", "id"] if active_inv is not None else ["id"]
    src_key = _doc_source_key(active_inv)
    if st.session_state.get(src_key) not in options:
        st.session_state[src_key] = options[0]
    source = st.radio(
        "Source document",
        options,
        format_func=lambda v: f"From case #{active_inv.id} scope" if v == "case" else "By document ID",
        horizontal=True,
        key=src_key,
    )
    if source == "case":
        ids = get_investigation_document_ids(session, active_inv.id)
        if not ids:
            st.caption(f"No documents are in case #{active_inv.id} scope yet. Pick a document by ID instead.")
            return None
        docs = (
            session.query(Document)
            .filter(Document.id.in_(ids))
            .order_by(Document.publication_timestamp.desc(), Document.id.desc())
            .limit(CASE_DOC_PICKER_LIMIT)
            .all()
        )
        st.caption(f"Showing {len(docs)} of {len(ids)} document(s) in case scope (most recent publication first).")
        by_id = {d.id: d for d in docs}
        doc_id = st.selectbox(
            "Document",
            list(by_id.keys()),
            format_func=lambda i: f"#{i} · {by_id[i].platform} · {truncate(by_id[i].title or by_id[i].text, 70)}",
            key=f"ev_mint_case_doc_{active_inv.id}",
        )
        return by_id.get(doc_id)
    if MINT_DOC_KEY not in st.session_state:
        st.session_state[MINT_DOC_KEY] = 1
    doc_id = st.number_input("Document ID", min_value=1, step=1, key=MINT_DOC_KEY)
    doc = session.query(Document).options(joinedload(Document.source)).filter_by(id=int(doc_id)).first()
    if doc is not None and not document_visibility(session, get_ui_user()).allows(doc.id):
        doc = None  # indistinguishable from a missing document
    if doc is None:
        st.info(f"No document with ID #{int(doc_id)} exists in this database (the corpus may be empty).")
    return doc


def _render_mint(session: Session, active_inv: Any) -> None:
    render_section_header(
        "Mint evidence token",
        "Bind a verbatim excerpt of a source document to a new EVID token (excerpt must occur in the source text)",
    )
    doc = _pick_mint_document(session, active_inv)
    if doc is None:
        return
    snippet = snippet_flags(session, [doc.id]).get(doc.id)
    st.markdown(_doc_header_html(doc, snippet), unsafe_allow_html=True)
    if snippet is True:
        render_callout(
            "This document is snippet-only (headline/summary); the full article text was not collected. "
            "Excerpts can only quote the stored snippet.",
            kind="warning",
        )
    st.text_area("Source text (read-only)", value=doc.text or "", height=140, disabled=True, key=f"ev_mint_src_{doc.id}")

    invs = accessible_investigations(session)
    inv_map = {i.id: i for i in invs}
    case_options = [0] + list(inv_map.keys())
    default_idx = case_options.index(active_inv.id) if active_inv is not None and active_inv.id in inv_map else 0

    with st.form(f"ev_mint_form_{doc.id}"):
        excerpt = st.text_area(
            "Verbatim excerpt",
            value=(doc.text or "")[:200],
            height=90,
            help="Must be copied exactly from the source text above (whitespace differences are tolerated).",
        )
        c1, c2 = st.columns(2)
        with c1:
            ev_type = st.selectbox("Evidence type", EVIDENCE_TYPES)
        with c2:
            target = st.selectbox(
                "Attach to investigation",
                case_options,
                index=default_idx,
                format_func=lambda v: "None — leave in global catalog (unassigned)" if v == 0 else case_label(inv_map[v]),
            )
        notes = st.text_input("Analyst provenance note", placeholder="Why this excerpt matters…")
        submitted = st.form_submit_button("⚡ Mint evidence token", type="primary")

    if submitted:
        _mint(session, doc, excerpt, ev_type, notes, target or None)


def _mint(session: Session, doc: Document, excerpt: str, ev_type: str, notes: str, target: Optional[int]) -> None:
    excerpt = (excerpt or "").strip()
    if not excerpt:
        st.error("A verbatim excerpt is required.")
        return
    if excerpt_match(excerpt, doc.text or "") is None:
        st.error(
            f"Excerpt not found in document #{doc.id}. Evidence excerpts must be verbatim quotes of the stored "
            "source text; paraphrases or edited quotes cannot be minted."
        )
        return
    user = get_ui_user()
    if target and not can_view_investigation(user, target):
        st.error(f"Access denied: you are not authorized for Investigation #{target}.")
        return
    try:
        ev = create_evidence_item(
            session=session,
            document_id=doc.id,
            excerpt=excerpt,
            evidence_type=ev_type,
            analyst_notes=(notes or "").strip() or None,
            investigation_id=None,
            user=get_ui_user(),
            require_excerpt_in_source=True,
        )
    except (ValueError, PermissionError, EvidenceMintingError) as exc:
        st.error(f"Evidence could not be minted: {exc}")
        return
    message = f"Minted {ev.evidence_id} from document #{doc.id}."
    if target:
        _, ok, msg = attach_evidence_to_investigation(session, target, ev.evidence_id, user=get_ui_user())
        if not ok:
            st.warning(f"{message} It remains in the global catalog: {msg}")
            return
        message += f" Attached to investigation #{target}."
    else:
        message += " Left unassigned in the global catalog."
    flash("success", message)
    st.rerun()


# ---------------------------------------------------------------------------
# Source document search
# ---------------------------------------------------------------------------

def _use_for_minting(doc_id: int, src_key: str) -> None:
    st.session_state[MINT_DOC_KEY] = int(doc_id)
    st.session_state[src_key] = "id"
    flash("info", f"Document #{doc_id} selected in the ⚡ Mint evidence tab.")


def _render_document_search(session: Session, active_inv: Any) -> None:
    render_section_header("Source documents", "Search stored documents to extract new evidence")
    active_id = active_inv.id if active_inv is not None else 0
    c1, c2 = st.columns([3, 7], vertical_alignment="bottom")
    with c1:
        scope = st.radio(
            "Document scope",
            ["case", "catalog"] if active_inv is not None else ["catalog"],
            format_func=lambda v: f"Case #{active_id} scope" if v == "case" else "Global document corpus",
            key=f"ev_doc_scope_{active_id}",
        )
    with c2:
        term = st.text_input("Keyword", placeholder="e.g. cable, satellite, Rotterdam", key="raw_doc_search")

    q = document_visibility(session, get_ui_user()).apply(session.query(Document))
    if scope == "case" and active_inv is not None:
        ids = get_investigation_document_ids(session, active_inv.id)
        if not ids:
            render_empty_state("No documents in case scope", "Attach evidence or collect documents for this case.", "📄")
            return
        q = q.filter(Document.id.in_(ids))
    elif not (term and term.strip()):
        st.caption("Enter a keyword to search the global document corpus.")
        return
    if term and term.strip():
        q = q.filter(Document.text.ilike(f"%{term.strip()}%"))

    total = q.count()
    docs = (
        q.options(joinedload(Document.source))
        .order_by(Document.publication_timestamp.desc(), Document.id.desc())
        .limit(DOC_SEARCH_LIMIT)
        .all()
    )
    st.caption(f"Showing {len(docs)} of {total} matching document(s), most recent publication first.")
    if not docs:
        render_empty_state("No matching documents", "No stored documents matched your search.", "📄")
        return

    flags = snippet_flags(session, [d.id for d in docs])
    src_key = _doc_source_key(active_inv)
    for d in docs:
        text = d.text or ""
        preview = text if len(text) <= DOC_PREVIEW_CHARS else text[:DOC_PREVIEW_CHARS] + "…"
        st.markdown(_doc_header_html(d, flags.get(d.id), body=preview), unsafe_allow_html=True)
        b1, b2 = st.columns([2, 8])
        with b1:
            st.button(
                "⚡ Use for minting",
                key=f"ev_doc_use_{d.id}",
                on_click=_use_for_minting,
                args=(d.id, src_key),
                width="stretch",
            )
        with b2:
            if len(text) > DOC_PREVIEW_CHARS:
                with st.expander("Full text", expanded=False):
                    st.text_area("Full text", value=text, height=200, disabled=True,
                                 key=f"ev_doc_full_{d.id}", label_visibility="collapsed")
        if is_multilingual_document(d):
            render_multilingual_content_view(d, key_prefix=f"raw_search_doc_{d.id}")
