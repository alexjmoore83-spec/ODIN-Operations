"""
Information Integrity workspace page.

Claims, verification, framing, cross-language claim clusters, provenance, attribution hypotheses and
aggregate audience analysis for the ACTIVE investigation. Every panel states the epistemic status of
what it shows: observations, computational measurements, automated suggestions, analyst decisions and
unresolved questions are visually and textually distinct.

The page calls ``app.integrity.service`` only. Authorization, persistence, revisions and the audit trail
are enforced there, not here. No conclusion is generated from a model's wording.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import streamlit as st
from sqlalchemy.orm import Session

from app.integrity import service
from app.investigations.scoping import get_investigation_documents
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

_STATUS_KIND = {
    "supported": "validated",
    "contradicted": "danger",
    "partly_supported": "warning",
    "misleading_context": "warning",
    "outdated": "warning",
    "disputed": "warning",
    "unverified": "not_established",
    "insufficient_evidence": "not_established",
    "not_verifiable": "info",
    "requires_review": "draft",
}

_ORIGIN_KIND = {"analyst": "validated", "automated": "computed"}


def _panel(html_text: str) -> None:
    st.markdown(clean_html(html_text), unsafe_allow_html=True)


def _truncate(value: Any, n: int = 120) -> str:
    text = str(value or "").replace("\n", " ")
    return text[:n] + ("…" if len(text) > n else "")


def _in_scope_documents(session: Session, investigation_id: int) -> List[Any]:
    return get_investigation_documents(session, investigation_id, limit=500)


def _doc_label(doc: Any) -> str:
    return f"DOC-{doc.id} · {(doc.title or _truncate(doc.text, 60))} · {doc.platform}"


def _run(action_label: str, fn, *args, **kwargs) -> Optional[Any]:
    """Run a service call, surface refusals and validation errors without tracebacks."""
    try:
        with st.spinner(f"{action_label}…"):
            return fn(*args, **kwargs)
    except PermissionError as exc:
        st.error(f"Not authorized: {exc}")
    except ValueError as exc:
        st.error(str(exc))
    except Exception as exc:  # defensive: the UI must never show a traceback to an analyst
        st.error(f"{action_label} failed: {type(exc).__name__}: {exc}")
    return None


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


def _overview_tab(session: Session, inv: Any, user: Any) -> None:
    data = _run("Loading integrity overview", service.overview, session, inv.id, user) or {}
    render_section_header("Analysis coverage", "Derived analysis only; source documents are never modified")
    cols = st.columns(4)
    tiles = [
        kpi_html("Documents in scope", data.get("documents_in_scope", 0), "authoritative investigation scope", "DB count"),
        kpi_html("Documents analyzed", data.get("documents_analyzed", 0), "have extracted claims", "computed"),
        kpi_html("Candidate claims", data.get("claims", 0), f"{data.get('verifiable_claims', 0)} verifiable", "computed"),
        kpi_html("Framing observations", data.get("frames", 0), "candidates, not findings", "computed"),
        kpi_html("Cross-language clusters", data.get("claim_clusters", 0),
                 f"{data.get('claim_clusters_accepted', 0)} analyst-accepted", "computed"),
        kpi_html("Provenance links", data.get("provenance_links", 0), "observed + inferred", "computed"),
        kpi_html("Attribution hypotheses", data.get("attribution_hypotheses", 0), "typed relationships", "DB count"),
        kpi_html("Audience assessments", data.get("audience_assessments", 0), "aggregate only", "DB count"),
    ]
    for i, tile in enumerate(tiles):
        with cols[i % 4]:
            st.markdown(tile, unsafe_allow_html=True)

    backlog = data.get("review_backlog", {})
    render_callout(
        f"Review backlog: {backlog.get('unreviewed_claims', 0)} claim(s), "
        f"{backlog.get('unreviewed_frames', 0)} framing observation(s), "
        f"{backlog.get('unreviewed_clusters', 0)} cross-language cluster(s), "
        f"{backlog.get('unreviewed_attribution', 0)} attribution hypothesis(es). "
        "Unreviewed rows are machine suggestions, not conclusions.",
        kind="warning", title="Analyst review required",
    )
    render_callout(
        data.get("validation_status", "Validation status unavailable."),
        kind="info", title="How far this analysis can be trusted",
    )

    if st.button("Run extraction over in-scope documents", key=f"integ_run_{inv.id}", type="primary"):
        result = _run("Analyzing documents", service.analyze_investigation, session, inv.id, user, limit=200)
        if result:
            st.success(
                f"Analyzed {result['documents_analyzed']} of {result['documents_selected']} selected document(s); "
                f"{result['claims_created']} new claim(s), {result['frames_created']} framing observation(s), "
                f"{result['clusters_created']} cross-language cluster(s)."
            )
            if result.get("documents_failed"):
                st.warning(f"{result['documents_failed']} document(s) could not be analyzed; see the API/audit log.")
            st.rerun()

    with st.expander("Methods and known limits", expanded=False):
        methods = data.get("methods", {})
        st.markdown(
            "\n".join(f"- **{esc(k)}**: {esc(v)}" for k, v in methods.items()) or "No methods recorded."
        )
        st.markdown(
            "- Claim extraction is deterministic and offset-preserving; it does not decide truth.\n"
            "- Framing detection is a lexicon of observable cues; it does not infer intent or propaganda.\n"
            "- Cross-language clustering links only sufficiently anchored `likely_same_claim` pairs; a shared topic "
            "is not enough.\n"
            "- Similarity scores are ranking heuristics, not probabilities; direction of propagation is stated only "
            "when a hyperlink or timestamp supports it.\n"
            "- No external AI model or live retrieval is used on this page."
        )

    _revisions_panel(session, inv, user)


def _revisions_panel(session: Session, inv: Any, user: Any) -> None:
    with st.expander("Revision history (analyst corrections)", expanded=False):
        rows = _run("Loading revisions", service.list_revisions, session, inv.id, user, limit=50) or []
        if not rows:
            st.caption("No analytical changes have been recorded for this investigation.")
            return
        for row in rows:
            st.markdown(
                f"**{esc(row['object_type'])} #{row['object_id']}** · v{row['version']} · "
                f"{esc(row['actor'])} · {esc(row['created_at'])}  \n"
                f"{esc(row.get('reason') or 'no reason recorded')}  \n"
                f"`{esc(str(row.get('changes'))[:500])}`"
            )


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------


def _claims_tab(session: Session, inv: Any, user: Any) -> None:
    render_callout(
        "A claim is a sentence an analyst may want to verify. Linking evidence changes a SUGGESTED status only; "
        "an analyst must record the decision and its rationale. No linked evidence never means the claim is false.",
        kind="info", title="Claim verification rules",
    )
    filters = st.columns(4)
    with filters[0]:
        status_filter = st.selectbox(
            "Verification status", ["(all)"] + list(service.verification.VERIFICATION_STATUSES.keys()),
            key=f"claim_status_{inv.id}",
        )
    with filters[1]:
        review_filter = st.selectbox("Review status", ["(all)", "unreviewed", "reviewed"], key=f"claim_review_{inv.id}")
    with filters[2]:
        language_filter = st.selectbox(
            "Language", ["(all)"] + list(
                (_run("Loading languages", service.language_distribution, session, inv.id, user) or {}).get("languages", {}).keys()
            ),
            key=f"claim_lang_{inv.id}",
        )
    with filters[3]:
        verifiable_only = st.checkbox("Verifiable claims only", value=True, key=f"claim_verif_{inv.id}")

    claims = _run(
        "Loading claims", service.list_claims, session, inv.id, user,
        status=None if status_filter == "(all)" else status_filter,
        review_status=None if review_filter == "(all)" else review_filter,
        language=None if language_filter == "(all)" else language_filter,
        verifiable_only=verifiable_only,
    ) or []
    if not claims:
        render_empty_state(
            "No claims extracted yet",
            "Run extraction on the Overview tab. If this investigation has no in-scope documents, attach evidence first.",
            "🔎",
        )
        return
    st.caption(f"{len(claims)} claim(s) match the filters.")

    labels = {
        c["id"]: f"#{c['id']} · {c['statement_type']} · {c['verification_status']} · {_truncate(c['text'], 90)}"
        for c in claims
    }
    selected_id = st.selectbox("Select a claim", list(labels.keys()), format_func=lambda i: labels[i],
                               key=f"claim_select_{inv.id}")
    claim = _run("Loading claim", service.get_claim, session, inv.id, selected_id, user)
    if not claim:
        return

    _panel(f"""
    <div class="neo-panel" style="padding: 12px 14px; margin-bottom: 10px;">
        <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-bottom:8px;">
            {status_badge_html(_STATUS_KIND.get(claim['verification_status'], 'info'), claim['verification_status'].replace('_', ' '))}
            {status_badge_html(_ORIGIN_KIND.get(claim['origin'], 'computed'), f"{claim['origin']} assessment")}
            <span class="mono" style="font-size:0.72rem; color:var(--text-dim);">
                DOC-{esc(claim['document_id'])} · chars {esc(claim['passage_start'])}–{esc(claim['passage_end'])} ·
                {esc(claim['language'])} · {esc(claim['statement_type'])} · checkworthiness {esc(claim['checkworthiness'])}
            </span>
        </div>
        <div style="font-size:0.92rem; line-height:1.55; white-space:pre-wrap;">{esc(claim['text'])}</div>
        <div style="font-size:0.76rem; color:var(--text-dim); margin-top:8px;">
            <strong>Current rationale:</strong> {esc(claim.get('verification_rationale') or 'none')}
        </div>
    </div>
    """)

    summary = claim.get("evidence_summary", {})
    suggested = claim.get("suggested_assessment", {})
    st.markdown(
        f"**Evidence summary:** {summary.get('independent_supporting', 0)} independent supporting · "
        f"{summary.get('independent_contradicting', 0)} independent contradicting · {summary.get('context', 0)} context. "
        f"**Rule-based suggestion:** `{suggested.get('status')}` / `{suggested.get('confidence')}` — "
        f"{suggested.get('rationale')}"
    )
    for note in summary.get("notes", []):
        st.caption(note)

    links = claim.get("evidence_links", [])
    if links:
        st.dataframe(
            [
                {
                    "relation": link["relation"],
                    "document": link.get("document_id"),
                    "token": link.get("evidence_token"),
                    "external": link.get("external_reference"),
                    "independence": link.get("independence_key"),
                    "added_by": link.get("added_by"),
                    "note": link.get("note"),
                }
                for link in links
            ],
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.caption("No evidence linked. The claim is not thereby false; it is simply unverified.")

    with st.expander("Link supporting / contradicting / context evidence", expanded=False):
        docs = _in_scope_documents(session, inv.id)
        doc_map = {d.id: _doc_label(d) for d in docs}
        with st.form(f"link_evidence_{claim['id']}"):
            relation = st.selectbox("Relation", list(service.verification.RELATIONS), key=f"rel_{claim['id']}")
            source_mode = st.radio("Source", ["In-scope document", "Registered evidence token", "External reference"],
                                   horizontal=True, key=f"mode_{claim['id']}")
            doc_id = None
            token = None
            external = None
            if source_mode == "In-scope document":
                if doc_map:
                    doc_id = st.selectbox("Document", list(doc_map.keys()), format_func=lambda i: doc_map[i],
                                          key=f"doc_{claim['id']}")
                else:
                    st.caption("No in-scope documents available.")
            elif source_mode == "Registered evidence token":
                token = st.text_input("Evidence token (EVID-nnnnnn)", key=f"tok_{claim['id']}")
            else:
                external = st.text_input("Reference (URL or citation)", key=f"ext_{claim['id']}")
            independence = st.text_input(
                "Independence key (optional)",
                help="Links sharing a key are treated as ONE origin (e.g. same wire report) and do not count twice.",
                key=f"ind_{claim['id']}",
            )
            note = st.text_area("Note", key=f"note_{claim['id']}")
            submitted = st.form_submit_button("Link evidence")
        if submitted:
            updated = _run(
                "Linking evidence", service.link_claim_evidence, session, inv.id, claim["id"], user,
                relation=relation, document_id=doc_id, evidence_token=token or None,
                external_reference=external or None, independence_key=independence or None, note=note or None,
            )
            if updated:
                st.success("Evidence linked. The status shown is a rule-based suggestion until an analyst records a decision.")
                st.rerun()

    with st.expander("Research leads in already-collected documents", expanded=False):
        st.caption("Token-overlap leads only. They are not fetched facts, and overlap is not support or contradiction.")
        if st.button("Find candidate documents", key=f"cand_btn_{claim['id']}"):
            candidates = _run("Searching in-scope documents", service.suggest_evidence_candidates,
                              session, inv.id, claim["id"], user, limit=8) or []
            if not candidates:
                st.caption("No candidate documents found by token overlap.")
            for cand in candidates:
                st.markdown(
                    f"**DOC-{cand['document_id']}** · {esc(cand.get('title') or 'untitled')} · "
                    f"{esc(cand.get('platform'))} · score {cand['score']} · shared: {esc(', '.join(cand['shared_terms']))}  \n"
                    f"> {esc(_truncate(cand.get('snippet'), 320))}"
                )

    with st.expander("Record an analyst verification decision", expanded=False):
        definitions = claim.get("status_definitions", {})
        chosen_status = st.selectbox(
            "Status", list(definitions.keys()),
            index=list(definitions.keys()).index(claim["verification_status"])
            if claim["verification_status"] in definitions else 0,
            format_func=lambda s: f"{s} — {definitions.get(s, '')}",
            key=f"rev_status_{claim['id']}",
        )
        confidence = st.selectbox("Confidence", ["insufficient", "low", "moderate", "high"],
                                  key=f"rev_conf_{claim['id']}")
        rationale = st.text_area(
            "Rationale (required for any substantive assessment)",
            help="Name the evidence you relied on and why it is sufficient (or why it is not).",
            key=f"rev_rat_{claim['id']}",
        )
        if st.button("Record analyst decision", key=f"rev_btn_{claim['id']}", type="primary"):
            updated = _run("Recording decision", service.review_claim, session, inv.id, claim["id"], user,
                           verification_status=chosen_status, confidence=confidence, rationale=rationale)
            if updated:
                st.success("Analyst decision recorded with a revision and an audit event.")
                st.rerun()


# ---------------------------------------------------------------------------
# Framing
# ---------------------------------------------------------------------------


def _frames_tab(session: Session, inv: Any, user: Any) -> None:
    render_callout(
        "These are CANDIDATE framing techniques detected from observable cues. A technique label describes how a "
        "sentence tries to persuade; it does not show falsity, intent, propaganda, coordination or attribution. "
        "Ordinary emotion, advocacy, satire and political disagreement are not techniques by themselves.",
        kind="warning", title="Framing observations are not conclusions",
    )
    taxonomy = service.taxonomy()
    cat_labels = {c["id"]: f"{c['label']} ({c['id']})" for c in taxonomy}
    with st.expander("Configurable taxonomy, scope and DISARM cross-references", expanded=False):
        st.caption("DISARM IDs are cross-references for analyst orientation only; a cue match does not establish a technique.")
        for cat in taxonomy:
            disarm = ", ".join(f"{d.get('id')} {d.get('name')}" for d in cat.get("disarm", [])) or "none"
            st.markdown(f"**{esc(cat['label'])}** · `{esc(cat['id'])}` · scope `{esc(cat.get('scope'))}` · DISARM: {esc(disarm)}")

    filters = st.columns(2)
    with filters[0]:
        category = st.selectbox("Category", ["(all)"] + list(cat_labels.keys()),
                                format_func=lambda c: "(all)" if c == "(all)" else cat_labels[c],
                                key=f"frame_cat_{inv.id}")
    with filters[1]:
        review = st.selectbox("Review status", ["(all)", "unreviewed", "accepted", "disputed", "rejected"],
                              key=f"frame_rev_{inv.id}")
    frames = _run("Loading framing observations", service.list_frames, session, inv.id, user,
                  category=None if category == "(all)" else category,
                  review_status=None if review == "(all)" else review) or []
    if not frames:
        render_empty_state("No framing observations", "Run extraction on the Overview tab first.", "🧩")
    else:
        labels = {
            f["id"]: f"#{f['id']} · {f['category']} · {f['confidence']} · {f['review_status']} · {_truncate(f['excerpt'], 80)}"
            for f in frames
        }
        selected = st.selectbox("Select an observation", list(labels.keys()), format_func=lambda i: labels[i],
                                key=f"frame_select_{inv.id}")
        frame = next((f for f in frames if f["id"] == selected), None)
        if frame:
            _panel(f"""
            <div class="neo-panel" style="padding: 12px 14px; margin-bottom:10px;">
                <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:6px;">
                    {status_badge_html('computed', f"{frame['category']} candidate")}
                    {status_badge_html('heuristic', f"confidence {frame['confidence']}")}
                    <span class="mono" style="font-size:0.72rem; color:var(--text-dim);">
                        DOC-{esc(frame['document_id'])} · {esc(frame['language'])} · method {esc(frame['method'])} {esc(frame['method_version'])}
                    </span>
                </div>
                <div style="font-size:0.92rem; white-space:pre-wrap;">{esc(frame['excerpt'])}</div>
                <div style="font-size:0.78rem; color:var(--text-secondary); margin-top:8px;"><strong>Why:</strong> {esc(frame['reason'])}</div>
                <div style="font-size:0.75rem; color:var(--text-dim); margin-top:6px;"><strong>Cues:</strong> {esc(', '.join(frame['cues']) or 'none')}</div>
                <div style="font-size:0.75rem; color:var(--text-dim); margin-top:4px;"><strong>Alternative interpretations:</strong> {esc('; '.join(frame['alternatives']) or 'none recorded')}</div>
                <div style="font-size:0.75rem; color:var(--text-dim); margin-top:4px;"><strong>Needs external context:</strong> {esc('yes' if frame['requires_context'] else 'no')}</div>
            </div>
            """)
            note = st.text_input("Analyst note (required to dispute or reject)", key=f"frame_note_{selected}")
            cols = st.columns(3)
            for col, decision in zip(cols, ("accepted", "disputed", "rejected")):
                with col:
                    if st.button(decision.title(), key=f"frame_{decision}_{selected}"):
                        updated = _run("Recording framing review", service.review_frame, session, inv.id, selected, user,
                                       review_status=decision, note=note or None)
                        if updated:
                            st.success(f"Marked {decision}.")
                            st.rerun()

    render_section_header("Repetition across sources", "Observation only; benign explanations are always listed")
    if st.button("Detect repeated sentences across at least 3 sources", key=f"rep_{inv.id}"):
        rows = _run("Detecting repetition", service.repetition_report, session, inv.id, user, min_sources=3) or []
        st.session_state[f"rep_rows_{inv.id}"] = rows
    rows = st.session_state.get(f"rep_rows_{inv.id}")
    if rows is not None:
        if not rows:
            st.caption("No sentence was repeated verbatim or near-verbatim across three or more sources.")
        for row in rows[:20]:
            st.markdown(
                f"**{row['count']} sources** · {row['match_type']} · {row['method']}  \n"
                f"> {esc(_truncate(row['sentence'], 300))}  \n"
                f"Sources: {esc(', '.join(row['sources']))}  \n"
                f"Alternative explanations: {esc('; '.join(row['alternative_explanations']))}"
            )


# ---------------------------------------------------------------------------
# Cross-language clusters
# ---------------------------------------------------------------------------


def _clusters_tab(session: Session, inv: Any, user: Any) -> None:
    render_callout(
        "Clusters are MACHINE SUGGESTIONS: claims the deterministic matcher judged likely to express the same claim "
        "across languages. Only anchored pairs above the threshold are linked. A shared subject is not a match. "
        "Promoting a cluster creates a reviewable narrative; it does not validate the claims.",
        kind="info", title="Cross-language comparison",
    )
    if st.button("Build cross-language claim clusters", key=f"cluster_build_{inv.id}"):
        _run("Clustering claims", service.build_claim_clusters, session, inv.id, user)
        st.rerun()
    clusters = _run("Loading clusters", service.list_clusters, session, inv.id, user) or []
    if not clusters:
        render_empty_state("No cross-language clusters", "Extract claims first, then build clusters.", "🌐")
        return
    labels = {
        c["id"]: f"#{c['id']} · {', '.join(c['languages']) or 'und'} · {c['review_status']} · {_truncate(c['title'], 80)}"
        for c in clusters
    }
    selected = st.selectbox("Select a cluster", list(labels.keys()), format_func=lambda i: labels[i],
                            key=f"cluster_select_{inv.id}")
    cluster = next((c for c in clusters if c["id"] == selected), None)
    if not cluster:
        return
    _panel(f"""
    <div class="neo-panel" style="padding: 12px 14px; margin-bottom:10px;">
        <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:6px;">
            {status_badge_html('computed', 'machine-suggested grouping')}
            {status_badge_html('info', f"{len(cluster['members'])} members")}
            <span class="mono" style="font-size:0.72rem; color:var(--text-dim);">
                {esc(cluster['method'])} {esc(cluster['method_version'])} · first observed DOC-{esc(cluster['first_observed_document_id'])} · {esc(cluster['first_observed_at'])}
            </span>
        </div>
        <div style="font-size:0.92rem; font-weight:700;">{esc(cluster['title'])}</div>
        <div style="font-size:0.80rem; color:var(--text-secondary); margin-top:4px;">{esc(cluster['description'])}</div>
        <div style="font-size:0.76rem; color:var(--text-dim); margin-top:6px;">
            Core concepts: {esc(', '.join(cluster['core_concepts']) or 'none')} ·
            Names: {esc(', '.join(cluster['core_names']) or 'none')} ·
            Narrative: {esc(cluster['narrative_id'] or 'not promoted')}
        </div>
    </div>
    """)
    st.markdown("**Matching evidence (pairwise)**")
    st.dataframe(
        [
            {"claim A": p.get("a"), "claim B": p.get("b"), "score (heuristic)": p.get("score"),
             "verdict": p.get("verdict"), "linked": p.get("linked")}
            for p in cluster.get("pairwise", [])
        ],
        use_container_width=True, hide_index=True,
    )
    st.markdown("**Member claims (original text preserved)**")
    for member in cluster["members"]:
        st.markdown(
            f"**Claim #{esc(member['id'])} · DOC-{esc(member['document_id'])} · {esc(member['language'])}**  \n"
            f"> {esc(member['text'])}\n\n"
            f"<span style='font-size:0.74rem;color:var(--text-dim);'>{esc(member['statement_type'])} · "
            f"{esc(member['verification_status'])} · {esc(member['review_status'])}</span>",
            unsafe_allow_html=True,
        )
    note = st.text_input("Analyst note", key=f"cluster_note_{selected}")
    cols = st.columns(3)
    with cols[0]:
        if st.button("Accept grouping", key=f"cluster_accept_{selected}"):
            if _run("Accepting cluster", service.review_cluster, session, inv.id, selected, user,
                    review_status="accepted", note=note or None):
                st.success("Grouping accepted.")
                st.rerun()
    with cols[1]:
        if st.button("Reject grouping", key=f"cluster_reject_{selected}"):
            if _run("Rejecting cluster", service.review_cluster, session, inv.id, selected, user,
                    review_status="rejected", note=note or None):
                st.success("Grouping rejected.")
                st.rerun()
    with cols[2]:
        if st.button("Promote to narrative", key=f"cluster_promote_{selected}"):
            result = _run("Promoting cluster", service.promote_cluster_to_narrative, session, inv.id, selected, user)
            if result:
                st.success(f"Narrative #{result['narrative_id']} linked. It is a reviewable candidate, not a validated narrative.")
                st.rerun()


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------


def _provenance_tab(session: Session, inv: Any, user: Any) -> None:
    render_callout(
        "The earliest record in this database is not the origin of a narrative. A relationship can be observed "
        "(shared text, hyperlink) while its direction remains unknown. Similarity never proves who copied whom.",
        kind="warning", title="Provenance rules",
    )
    if st.button("Derive provenance relationships", key=f"prov_build_{inv.id}"):
        result = _run("Building provenance", service.build_provenance_links, session, inv.id, user)
        if result:
            st.success(f"{result['created']} new relationship(s) across {result['documents']} document(s).")
            st.rerun()
    links = _run("Loading provenance", service.list_provenance, session, inv.id, user) or []
    if links:
        st.dataframe(
            [
                {
                    "from": f"DOC-{l['from_document_id']}", "to": f"DOC-{l['to_document_id']}",
                    "relation": l["relation"], "basis": l["basis"], "direction": l["direction_basis"],
                    "score (heuristic)": l["score"], "method": f"{l['method']} {l['method_version']}",
                }
                for l in links
            ],
            use_container_width=True, hide_index=True,
        )
    else:
        st.caption("No provenance relationships have been derived. This is not evidence that none exist.")

    render_section_header("Origin assessment", "Earliest observed vs. earliest known")
    subject_type = st.selectbox("Subject", ["cluster", "claim"], key=f"origin_type_{inv.id}")
    options: Dict[int, str] = {}
    if subject_type == "cluster":
        options = {c["id"]: _truncate(c["title"], 90) for c in (_run("Loading clusters", service.list_clusters, session, inv.id, user) or [])}
    else:
        options = {c["id"]: _truncate(c["text"], 90) for c in (_run("Loading claims", service.list_claims, session, inv.id, user) or [])}
    if not options:
        st.caption("No subjects available.")
        return
    subject_id = st.selectbox("Subject ID", list(options.keys()), format_func=lambda i: options[i],
                              key=f"origin_subject_{inv.id}")
    origin = _run("Loading origin assessment", service.get_origin, session, inv.id, subject_type, subject_id, user)
    if origin is None:
        if st.button("Compute earliest observed appearance", key=f"origin_compute_{inv.id}"):
            origin = _run("Computing origin", service.compute_origin, session, inv.id, subject_type, subject_id, user)
    if origin:
        _panel(f"""
        <div class="neo-panel" style="padding:12px 14px; margin-bottom:10px;">
            {status_badge_html('computed' if origin['status'] != 'established' else 'validated',
                               origin['status'].replace('_', ' '))}
            <div style="font-size:0.86rem; margin-top:6px;">
                Earliest observed: DOC-{esc(origin['earliest_observed_document_id'])} at {esc(origin['earliest_observed_at'])}<br>
                Earliest known reference: {esc(origin['earliest_known_reference'] or 'none recorded')}<br>
                Original publisher: {esc(origin['original_publisher'] or 'unknown')}<br>
                <span style="color:var(--text-dim);">{esc(origin['caveat'])}</span>
            </div>
        </div>
        """)
        with st.expander("Record earlier publication found through research", expanded=False):
            with st.form(f"origin_research_{subject_type}_{subject_id}"):
                reference = st.text_input("Reference (URL or citation) to the earlier publication")
                publisher = st.text_input("Original publisher, if established")
                status_choice = st.selectbox("Status", list(service.ORIGIN_STATUSES))
                basis = st.text_area("Basis: what does the reference show?")
                submitted = st.form_submit_button("Record origin research")
            if submitted:
                updated = _run("Recording origin research", service.record_origin_research,
                               session, inv.id, subject_type, subject_id, user,
                               earliest_known_reference=reference or None, original_publisher=publisher or None,
                               status=status_choice, basis=basis or None)
                if updated:
                    st.success("Origin research recorded.")
                    st.rerun()


# ---------------------------------------------------------------------------
# Attribution
# ---------------------------------------------------------------------------


def _attribution_tab(session: Session, inv: Any, user: Any) -> None:
    render_callout(
        "Attribution distinguishes content origin, publisher, operator, affiliation, ownership, funding, sponsorship, "
        "direction, authorization and state control. Evidence for one does not establish another. Content similarity, "
        "shared infrastructure or a state-media source are leads, not proof of control.",
        kind="warning", title="Attribution is a set of specific, typed claims",
    )
    rules = service.attribution_relationship_types()
    hypotheses = _run("Loading attribution hypotheses", service.list_attribution, session, inv.id, user) or []

    with st.expander("Create an attribution hypothesis", expanded=False):
        type_labels = {k: f"{k} — {v}" for k, v in rules["types"].items()}
        with st.form(f"attrib_create_{inv.id}"):
            subject = st.text_input("Subject (account, site, outlet, activity)")
            actor = st.text_input("Hypothesised actor (organisation, state or other)")
            relationship = st.selectbox("Relationship", list(type_labels.keys()),
                                        format_func=lambda k: type_labels[k])
            statement = st.text_area("Specific claim being assessed")
            methodology = st.text_area("Methodology (how the evidence was assessed)")
            alternatives = st.text_area("Alternative explanations")
            unproven = st.text_area("Links that remain unproven")
            submitted = st.form_submit_button("Create hypothesis")
        if submitted:
            created = _run("Creating hypothesis", service.create_attribution_hypothesis, session, inv.id, user,
                           subject=subject, actor=actor, relationship_type=relationship, statement=statement,
                           methodology=methodology or None, alternative_explanations=alternatives or None,
                           unproven_links=unproven or None)
            if created:
                st.success(f"Hypothesis #{created['id']} created at confidence '{created['confidence']}' (proposed).")
                st.rerun()

    if not hypotheses:
        render_empty_state("No attribution hypotheses", "Attribution is only recorded when a specific relationship is being tested.", "🎯")
        return
    labels = {h["id"]: f"#{h['id']} · {h['subject']} → {h['actor']} · {h['relationship_type']} · {h['confidence']} · {h['status']}"
              for h in hypotheses}
    selected = st.selectbox("Select a hypothesis", list(labels.keys()), format_func=lambda i: labels[i],
                            key=f"attrib_select_{inv.id}")
    hypothesis = next((h for h in hypotheses if h["id"] == selected), None)
    if not hypothesis:
        return
    assessment = hypothesis.get("assessment", {})
    _panel(f"""
    <div class="neo-panel" style="padding:12px 14px; margin-bottom:10px;">
        <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:6px;">
            {status_badge_html('computed', f"confidence {esc(hypothesis['confidence'])}")}
            {status_badge_html('draft' if hypothesis['status'] == 'proposed' else 'validated', hypothesis['status'])}
            <span class="mono" style="font-size:0.72rem; color:var(--text-dim);">v{esc(hypothesis['version'])} · {esc(hypothesis['relationship_type'])}</span>
        </div>
        <div style="font-size:0.92rem; font-weight:700;">{esc(hypothesis['subject'])} → {esc(hypothesis['actor'])}</div>
        <div style="font-size:0.84rem; margin-top:4px;">{esc(hypothesis['statement'])}</div>
        <div style="font-size:0.76rem; color:var(--text-dim); margin-top:6px;">
            {esc(hypothesis.get('relationship_definition') or '')}
        </div>
    </div>
    """)
    st.markdown(
        f"**Rule assessment:** maximum confidence `{assessment.get('max_confidence', 'insufficient')}` · "
        f"{assessment.get('independent_supporting_items', 0)} independent supporting · "
        f"{assessment.get('contradicting_items', 0)} contradicting"
    )
    for reason in assessment.get("reasons", []):
        st.caption(reason)
    for warning in assessment.get("warnings", []):
        st.warning(warning)
    evidence_rows = hypothesis.get("evidence", [])
    if evidence_rows:
        st.dataframe(
            [
                {"category": e["category"], "stance": e["stance"], "description": e["description"],
                 "token": e.get("evidence_token"), "document": e.get("document_id"),
                 "external": e.get("external_reference"), "independence": e.get("independence_key")}
                for e in evidence_rows
            ],
            use_container_width=True, hide_index=True,
        )
    else:
        st.caption("No evidence recorded. Confidence cannot exceed 'insufficient'.")

    with st.expander("Add evidence", expanded=False):
        docs = _in_scope_documents(session, inv.id)
        doc_map = {d.id: _doc_label(d) for d in docs}
        with st.form(f"attrib_evidence_{hypothesis['id']}"):
            category = st.selectbox("Category", list(rules["evidence_categories"]))
            stance = st.selectbox("Stance", ["supports", "contradicts"])
            description = st.text_area("What does this item show?")
            mode = st.radio("Source", ["In-scope document", "Evidence token", "External reference"],
                            horizontal=True)
            doc_id = None
            token = None
            external = None
            if mode == "In-scope document" and doc_map:
                doc_id = st.selectbox("Document", list(doc_map.keys()), format_func=lambda i: doc_map[i])
            elif mode == "Evidence token":
                token = st.text_input("EVID token")
            elif mode == "External reference":
                external = st.text_input("Reference")
            independence = st.text_input("Independence key")
            submitted = st.form_submit_button("Add evidence")
        if submitted:
            updated = _run("Adding evidence", service.add_attribution_evidence, session, inv.id, hypothesis["id"], user,
                           {"category": category, "stance": stance, "description": description,
                            "document_id": doc_id, "evidence_token": token or None,
                            "external_reference": external or None, "independence_key": independence or None})
            if updated:
                st.success("Evidence added and the rule assessment refreshed.")
                st.rerun()

    cols = st.columns(2)
    with cols[0]:
        if st.button("Recompute rule assessment", key=f"attrib_reassess_{hypothesis['id']}"):
            _run("Reassessing", service.reassess_attribution, session, inv.id, hypothesis["id"], user)
            st.rerun()
    with cols[1]:
        with st.expander("Record review decision", expanded=False):
            status_choice = st.selectbox("Status", ["proposed", "accepted", "modified", "disputed", "rejected"])
            confidence_choice = st.selectbox("Confidence", ["insufficient", "low", "moderate", "high"],
                                             index=["insufficient", "low", "moderate", "high"].index(
                                                 hypothesis["confidence"] if hypothesis["confidence"] in
                                                 ("insufficient", "low", "moderate", "high") else "insufficient"))
            rationale = st.text_area("Rationale (required to modify, dispute or reject)")
            if st.button("Record decision", key=f"attrib_review_{hypothesis['id']}"):
                updated = _run("Recording attribution review", service.review_attribution,
                               session, inv.id, hypothesis["id"], user, status=status_choice,
                               confidence=confidence_choice, rationale=rationale or None)
                if updated:
                    st.success("Decision recorded with revision and audit event.")
                    st.rerun()


# ---------------------------------------------------------------------------
# Audience
# ---------------------------------------------------------------------------


def _audience_tab(session: Session, inv: Any, user: Any) -> None:
    render_callout(
        "Intended audience, observed distribution, measured exposure and demonstrated effects are different things. "
        "Counts here describe only what was collected. Availability is not exposure, and engagement is not belief change. "
        "This page never profiles individuals.",
        kind="info", title="Aggregate audience analysis",
    )
    distribution = _run("Loading distribution", service.observed_distribution_summary, session, inv.id, user) or {}
    st.markdown(
        f"**Observed in collected data:** {distribution.get('items', 0)} item(s) · "
        f"first {distribution.get('first_seen') or 'unknown'} · last {distribution.get('last_seen') or 'unknown'} · "
        f"{distribution.get('undated_items', 0)} undated."
    )
    platforms = distribution.get("platforms", {})
    languages = distribution.get("languages", {})
    if platforms:
        st.dataframe([{"platform": k, "items": v} for k, v in platforms.items()],
                     use_container_width=True, hide_index=True)
    if languages:
        st.dataframe([{"language": k, "items": v} for k, v in languages.items()],
                     use_container_width=True, hide_index=True)
    for limitation in distribution.get("limitations", []):
        st.caption(limitation)
    signals = distribution.get("intended_audience_signals", {})
    if signals.get("signals"):
        with st.expander("Intended-audience HYPOTHESIS inputs (not a conclusion)", expanded=False):
            for signal in signals["signals"]:
                st.markdown(f"- {esc(signal)}")
            st.caption("Alternatives: " + "; ".join(signals.get("alternatives", [])))

    with st.expander("Record an audience assessment", expanded=False):
        with st.form(f"audience_create_{inv.id}"):
            kind = st.selectbox("Kind", list(service.audience_rules.KINDS))
            subject_type = st.selectbox("Subject type", ["investigation", "narrative", "cluster", "claim", "document", "source"])
            statement = st.text_area("Assessment statement")
            confidence = st.selectbox("Confidence", ["insufficient", "low", "moderate", "high"])
            metric_name = None
            metric_value = None
            metric_definition = None
            metric_source = None
            if kind == "measured_exposure":
                metric_name = st.selectbox("Metric", list(service.audience_rules.METRICS.keys()))
                metric_value = st.number_input("Value", min_value=0.0, step=1.0)
                metric_definition = st.text_input("Metric definition (as reported)")
                metric_source = st.text_input("Metric source")
            research_method = st.text_area("Research method (required for any effect assessment above 'insufficient')")
            limitations = st.text_area("Known limitations")
            submitted = st.form_submit_button("Record assessment")
        if submitted:
            created = _run("Recording audience assessment", service.create_audience_assessment,
                           session, inv.id, user, kind=kind, subject_type=subject_type, statement=statement,
                           confidence=confidence, metric_name=metric_name, metric_value=metric_value,
                           metric_definition=metric_definition, metric_source=metric_source,
                           research_method=research_method or None, limitations=limitations or None)
            if created:
                st.success("Assessment recorded.")
                st.rerun()

    rows = _run("Loading audience assessments", service.list_audience, session, inv.id, user) or []
    if rows:
        st.dataframe(
            [
                {"kind": r["kind"], "subject": f"{r['subject_type']}:{r.get('subject_id') or '-'}",
                 "confidence": r["confidence"], "statement": _truncate(r["statement"], 120),
                 "metric": r.get("metric_name"), "value": r.get("metric_value")}
                for r in rows
            ],
            use_container_width=True, hide_index=True,
        )
    else:
        st.caption("No audience assessments recorded.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def render_integrity_view(session: Session) -> None:
    user = get_ui_user()
    render_workspace_header(
        title="Information Integrity Analysis",
        subtitle="Claims · verification · framing · cross-language comparison · provenance · attribution · audience",
        badge="OSINT INFORMATION INTEGRITY",
        eyebrow="ANALYSIS · EVIDENCE-LINKED",
    )
    inv = get_active_investigation(session)
    if inv is None:
        render_empty_state(
            "Select an investigation",
            "Information-integrity analysis is case-scoped. Choose an authorized investigation in the sidebar; "
            "derived claims and assessments are stored against that case.",
            "🧭",
        )
        return
    st.caption(
        f"Case #{inv.id} · {inv.title} · every row below is a derived analytical record; source documents and "
        "evidence excerpts are never modified."
    )
    tabs = st.tabs(["Overview", "Claims", "Framing", "Cross-language", "Provenance", "Attribution", "Audience"])
    with tabs[0]:
        _overview_tab(session, inv, user)
    with tabs[1]:
        _claims_tab(session, inv, user)
    with tabs[2]:
        _frames_tab(session, inv, user)
    with tabs[3]:
        _clusters_tab(session, inv, user)
    with tabs[4]:
        _provenance_tab(session, inv, user)
    with tabs[5]:
        _attribution_tab(session, inv, user)
    with tabs[6]:
        _audience_tab(session, inv, user)
