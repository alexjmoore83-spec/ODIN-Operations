"""
Analyst-Oriented Intelligence Report Generator.
Constructs the complete 13-section structured report specified in Section 29.

Every statement is computed from the investigation's authoritative data scope
(``app.investigations.scoping``) or explicitly marked NOT ESTABLISHED / NOT AVAILABLE.
Analyst-validated findings are reported separately from draft findings, and nothing
unvalidated is described as verified.
"""

from datetime import datetime, timezone
from typing import Dict, List, Any, Optional
from sqlalchemy.orm import Session

from app.database.models import Investigation
from app.evidence.provenance import get_evidence_provenance
from app.investigations.scoping import get_investigation_scope_summary
from app.reporting import data_scope as ds
from app.core.logging import get_logger

logger = get_logger("reporting.analyst_report")


def _audit_report(session, user, system_context, investigation_id, report_type, markdown_text, grouped) -> None:
    """Audit-trail entry binding the report's SHA-256 to who generated it, for which case."""
    import hashlib

    from app.core import audit

    audit.record(
        session, "report.generate", actor=audit.actor_of(user, system_context, "report"),
        target=f"investigation:{investigation_id}",
        details={"type": report_type, "sha256": hashlib.sha256(markdown_text.encode("utf-8")).hexdigest(),
                 "validated": len(grouped.get("validated", [])) if isinstance(grouped, dict) else None,
                 "draft": len(grouped.get("drafts", [])) if isinstance(grouped, dict) else None},
    )

BASELINE_ALTERNATIVES = (
    "1. Observed message clustering may reflect authentic, non-coordinated public reactions to shared real-world events.\n"
    "2. High centrality accounts may represent popular organic influencers rather than orchestrated campaign nodes.\n"
    "3. Cross-platform time delays may reflect standard organic reposting behavior."
)


def generate_analyst_report(
    session: Session,
    investigation_id: int,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Dict[str, Any]:
    """
    Generate a full 13-section Analyst Report for an investigation.

    Fail closed: an authenticated ``user`` authorized for the investigation is required (raises
    ``InvestigationAccessDenied``). ``user=None`` is accepted only when authentication is disabled
    (isolated local development) or when the caller passes the explicit ``system_context=True``
    (trusted offline tooling and tests of report content).
    Raises ``ValueError`` when the investigation does not exist.
    """
    from app.investigations.access import require_case_action

    require_case_action(user, investigation_id, "generate a report", system_context=system_context)

    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        raise ValueError(f"Investigation {investigation_id} not found.")

    summary = get_investigation_scope_summary(session, investigation_id)
    docs = ds.load_scope_documents(session, summary)
    findings = list(inv.findings)
    evidence_items = sorted(inv.evidence_items, key=lambda e: e.id or 0)
    created_at_str = (
        inv.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        if inv.created_at
        else "NOT AVAILABLE"
    )

    ev_records = []
    for ev in evidence_items:
        prov = get_evidence_provenance(session, ev.evidence_id)
        if prov:
            ev_records.append(prov)
    integrity = ds.evidence_integrity(session, evidence_items)
    grouped = ds.classify_findings(session, investigation_id, findings)

    # 1. Research Question
    research_question = inv.research_question

    # 2. Scope (data-scope disclosure, computed)
    scope = (
        "This report is computed only from the records below (investigation scope = documents linked through "
        "attached evidence or through collection provenance metadata naming this investigation).\n"
        + ds.format_scope_disclosure(summary)
    )

    # 3. Collection
    hashed = sum(1 for d in docs if d.content_hash)
    collection_summary = "\n".join([
        f"- {summary['document_count']} in-scope document(s); {summary['evidence_count']} evidence item(s) attached; "
        f"{summary['unregistered_document_count']} in-scope document(s) not yet registered as evidence.",
        f"- Content hashes recorded for {hashed} of {len(docs)} in-scope document(s).",
        f"- {ds.integrity_summary(integrity)}",
        f"- Investigation record created: {created_at_str}.",
    ])

    # 4. Methodology (what this report actually computed)
    methodology = (
        "Deterministic, report-time computation over the scoped records listed in Section 2:\n"
        "- Narrative analysis: lifecycle statistics from source publication timestamps of in-scope documents "
        "that the clustering pipeline associated with a narrative.\n"
        "- Network analysis: account/mention/hashtag/domain graph and betweenness centrality over in-scope documents; "
        "coordination indicators from text similarity, temporal proximity, shared URLs and hashtags.\n"
        "- Propagation analysis: first appearance per platform among in-scope documents.\n"
        "- Evidence integrity: SHA-256 of stored document text recomputed and compared with the recorded hash; "
        "excerpts located in source text.\n"
        "- Information integrity (sections 14-19): deterministic claim extraction, rule-based verification suggestions, "
        "lexicon framing candidates, cross-lingual claim matching, observable/inferred provenance, typed attribution "
        "hypotheses and aggregate audience records. Machine suggestions are labelled; only analyst decisions are "
        "analyst assessments.\n"
        "- Findings are reported as recorded; only analyst-validated findings are treated as assessments."
    )

    # 5. Key Findings (validated vs draft, never conflated)
    if not findings:
        key_findings_text = "- Ongoing collection; preliminary findings pending analyst sign-off."
    else:
        parts = [f"**Analyst-validated findings ({len(grouped['validated'])})**"]
        parts += [ds.format_finding_line(e, "[HUMAN VALIDATED]") for e in grouped["validated"]] or ["- None."]
        parts.append("")
        parts.append(
            f"**Draft findings - require validation ({len(grouped['drafts'])})** "
            "- not analyst-validated; must not be relied on as conclusions."
        )
        parts += [ds.format_finding_line(e, "[REQUIRES VALIDATION]") for e in grouped["drafts"]] or ["- None."]
        key_findings_text = "\n".join(parts)

    # 6-8. Computed analytics over the scope
    narrative_analysis, narrative_data = ds.narrative_section(session, docs, summary["include_synthetic"])
    network_analysis, network_data = ds.network_section(docs)
    propagation_analysis, propagation_data = ds.propagation_section(docs)

    # 9. Evidence
    evidence_table = []
    for ev in ev_records:
        hash_str = str(ev.get("content_hash_sha256") or "N/A")[:10]
        excerpt = str(ev.get("excerpt") or "").replace("|", "/").replace("\n", " ")[:60]
        evidence_table.append(
            f"| {ev.get('evidence_id', 'EVID')} | {ev.get('platform', 'N/A')} | {ev.get('author', 'N/A')} | "
            f"{excerpt}... | {hash_str}... | {ds.integrity_label(integrity.get(ev.get('evidence_id')))} |"
        )
    evidence_section = (
        "| Evidence ID | Platform | Author | Excerpt | SHA-256 (prefix) | Integrity check |\n"
        "|---|---|---|---|---|---|\n" + "\n".join(evidence_table)
        if evidence_table
        else "No evidence attached to investigation yet."
    )

    # 10. Alternative Explanations (Enriched with structured ACH if hypotheses exist)
    from app.investigations.ach import compute_ach_matrix, format_ach_summary_markdown

    ach_data = compute_ach_matrix(session, investigation_id, include_unvalidated=False)
    if ach_data.get("hypotheses"):
        alternative_explanations = (
            "Structured Analysis of Competing Hypotheses (ACH) was performed to evaluate contradictory and "
            "corroborating evidence across competing interpretations:\n\n"
            f"{format_ach_summary_markdown(ach_data)}\n\n"
            "Baseline Alternative Hypotheses to Consider:\n" + BASELINE_ALTERNATIVES
        )
    else:
        alternative_explanations = (
            "No structured ACH hypotheses are recorded. Baseline alternative hypotheses to consider:\n"
            + BASELINE_ALTERNATIVES
        )

    # 11. Confidence
    confidence = ds.confidence_statement(grouped)

    # 12. Limitations (computed from the scope)
    limitation_lines = []
    disclosure = ds.synthetic_disclosure(summary)
    if disclosure:
        limitation_lines.append(f"- {disclosure}")
    limitation_lines.append(
        "- Collection is limited to records held in this platform; private messaging groups, end-to-end encrypted "
        "chats, and non-indexed platforms are unmonitored."
    )
    if summary.get("snippet_metadata_available") and summary.get("snippet_only_document_count"):
        limitation_lines.append(
            f"- {summary['snippet_only_document_count']} in-scope document(s) are snippet-only (full text not collected); "
            "content analysis of them is partial."
        )
    if summary["unregistered_document_count"]:
        limitation_lines.append(
            f"- {summary['unregistered_document_count']} in-scope document(s) are not registered as evidence and cannot be cited."
        )
    mismatches = sum(1 for c in integrity.values() if c["hash_status"] == "mismatch")
    not_found = sum(1 for c in integrity.values() if c["excerpt_status"] == "not_found")
    if mismatches or not_found:
        limitation_lines.append(
            f"- Integrity exceptions: {mismatches} hash mismatch(es) and {not_found} excerpt(s) not found in source text."
        )
    erased_n = sum(1 for c in integrity.values() if c["hash_status"] == "erased")
    if erased_n:
        limitation_lines.append(
            f"- {erased_n} evidence item(s) cite source content that was erased on request (personal-data erasure); "
            "their excerpts can no longer be verified against the source."
        )
    if grouped["drafts"]:
        limitation_lines.append(f"- {len(grouped['drafts'])} finding(s) remain drafts pending analyst validation.")
    limitation_lines.append("- Potential selection bias exists in collection queries and keyword ingestion rules.")
    limitations = "\n".join(limitation_lines)

    # 13. Further Research (driven by gaps in the data)
    steps = []
    if grouped["drafts"]:
        steps.append(f"Review and validate or reject the {len(grouped['drafts'])} draft finding(s).")
    if summary["unregistered_document_count"]:
        steps.append(f"Register relevant in-scope documents as evidence ({summary['unregistered_document_count']} unregistered).")
    if mismatches or not_found:
        steps.append("Investigate evidence items failing integrity re-verification before citing them.")
    if network_data.get("bridging_nodes"):
        steps.append("Review the computed highest-betweenness nodes manually before drawing any conclusion about their role.")
    if not evidence_items:
        steps.append("Attach primary evidence; no conclusion can be supported without it.")
    steps.append("Ingest additional independent sources to test for earlier origin timestamps outside the current collection.")
    steps.append("Solicit independent human peer review of any coordination indicators.")
    further_research = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))

    sections = {
        "1. Research Question": research_question,
        "2. Scope": scope,
        "3. Collection": collection_summary,
        "4. Methodology": methodology,
        "5. Key Findings": key_findings_text,
        "6. Narrative Analysis": narrative_analysis,
        "7. Network Analysis": network_analysis,
        "8. Propagation Analysis": propagation_analysis,
        "9. Evidence": evidence_section,
        "10. Alternative Explanations": alternative_explanations,
        "11. Confidence": confidence,
        "12. Limitations": limitations,
        "13. Further Research": further_research,
    }
    # Evidence-linked information-integrity sections (claims, framing, cross-language relationships, provenance,
    # attribution, aggregate audience). Computed from stored derived rows; never from a model's wording.
    from app.reporting.integrity_section import build_integrity_sections

    sections.update(build_integrity_sections(session, investigation_id))

    md_lines = [
        f"# Intelligence Analyst Report: {inv.title}",
        f"**Date:** {created_at_str} | **Status:** {inv.status} | **Sources:** PUBLIC SOURCE\n",
    ]
    if disclosure:
        md_lines.append(f"> **{disclosure}**\n")
    md_lines.append("---")
    for sec_title, content in sections.items():
        md_lines.append(f"\n## {sec_title}\n\n{content}")

    markdown_text = "\n".join(md_lines)
    _audit_report(session, user, system_context, investigation_id, "Analyst Report", markdown_text, grouped)

    return {
        "report_type": "Analyst Report",
        "investigation_id": investigation_id,
        "title": inv.title,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sections": sections,
        "markdown": markdown_text,
        "data_scope": summary,
        "findings_summary": {
            "validated_count": len(grouped["validated"]),
            "draft_count": len(grouped["drafts"]),
        },
        "evidence_integrity": integrity,
        "computed": {
            "narratives": narrative_data,
            "network": network_data,
            "propagation": propagation_data,
        },
    }
