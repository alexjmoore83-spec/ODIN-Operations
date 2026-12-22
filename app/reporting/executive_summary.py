"""
Executive Summary / Brief Generator.
Constructs the concise 8-section executive intelligence brief specified in Section 29.

Every bullet is computed from the investigation's scoped records or explicitly marked
NOT ESTABLISHED. Analyst-validated findings are separated from drafts; drafts are never
described as verified or presented as decision-ready.
"""

from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session

from app.database.models import Investigation
from app.investigations.scoping import get_investigation_scope_summary
from app.reporting import data_scope as ds
from app.core.logging import get_logger

logger = get_logger("reporting.executive_summary")


def generate_executive_brief(
    session: Session,
    investigation_id: int,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Dict[str, Any]:
    """
    Generate an 8-section Executive Brief for senior stakeholders.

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
    evidence_items = sorted(inv.evidence_items, key=lambda e: e.id or 0)
    grouped = ds.classify_findings(session, investigation_id, list(inv.findings))
    integrity = ds.evidence_integrity(session, evidence_items[:5])
    ts_now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    disclosure = ds.synthetic_disclosure(summary)

    n_val, n_draft = len(grouped["validated"]), len(grouped["drafts"])

    # 1. Executive Summary (computed)
    exec_lines = [
        f"Investigation '{inv.title}' (#{inv.id}, status {inv.status}).",
        f"Data scope: {summary['document_count']} in-scope document(s) and {summary['evidence_count']} attached evidence item(s); "
        f"source publication dates {ds.fmt_ts(summary['publication_range']['earliest'])} to "
        f"{ds.fmt_ts(summary['publication_range']['latest'])}.",
        f"Findings: {n_val} analyst-validated, {n_draft} draft (require validation).",
    ]
    if n_val == 0:
        exec_lines.append("No analyst-validated assessment exists yet; this brief contains no decision-ready conclusions.")
    if disclosure:
        exec_lines.append(disclosure)
    exec_summary = " ".join(exec_lines)

    # 2. Key Findings (validated vs draft)
    if not grouped["validated"] and not grouped["drafts"]:
        key_findings = "- NOT ESTABLISHED: no findings have been recorded for this investigation."
    else:
        kf = [f"**Analyst-validated findings ({n_val})**"]
        kf += [
            f"- {e['finding']} (Confidence: {e['confidence']} | Evidence: {', '.join(e['evidence']) or 'no evidence tokens cited'})"
            for e in grouped["validated"]
        ] or ["- None."]
        kf.append("")
        kf.append(f"**Draft findings - require validation ({n_draft})** - not for decision use.")
        kf += [
            f"- [DRAFT - NOT VALIDATED] {e['finding']} (Evidence cited: {', '.join(e['evidence']) or 'none'})"
            for e in grouped["drafts"]
        ] or ["- None."]
        key_findings = "\n".join(kf)

    # 3. What Changed (computed from publication timestamps)
    what_changed = ds.volume_change_section(docs)

    # 4. Why It Matters
    if n_val:
        why_it_matters = (
            f"- Relevance rests on the {n_val} analyst-validated finding(s) above, in relation to the research question: "
            f"\"{inv.research_question}\"\n"
            "- Impact on audiences or decisions is an analyst judgment and is NOT ESTABLISHED by platform data."
        )
    else:
        why_it_matters = (
            "- NOT ESTABLISHED: significance cannot be assessed until findings are analyst-validated.\n"
            f"- Research question under examination: \"{inv.research_question}\""
        )

    # 5. Evidence
    evid_lines = []
    for ev in evidence_items[:5]:
        excerpt_clean = (ev.excerpt or "")[:80]
        evid_lines.append(
            f"- **{ev.evidence_id}**: \"{excerpt_clean}...\" ({ds.integrity_label(integrity.get(ev.evidence_id))})"
        )
    if len(evidence_items) > 5:
        evid_lines.append(f"- ... {len(evidence_items) - 5} further evidence item(s) in the full analyst report.")
    evidence_sec = "\n".join(evid_lines) if evid_lines else "- No evidence attached to this investigation."

    # 6. Confidence
    confidence = ds.confidence_statement(grouped)

    # 7. Known Limitations
    lims = []
    if disclosure:
        lims.append(f"- {disclosure}")
    lims.append("- Dataset comprises records collected into this platform only; unmonitored private forums are not represented.")
    if summary.get("snippet_metadata_available") and summary.get("snippet_only_document_count"):
        lims.append(f"- {summary['snippet_only_document_count']} in-scope document(s) are snippet-only (full text not collected).")
    if summary["unregistered_document_count"]:
        lims.append(f"- {summary['unregistered_document_count']} in-scope document(s) are not registered as evidence.")
    if n_draft:
        lims.append(f"- {n_draft} finding(s) are unvalidated drafts.")
    known_limitations = "\n".join(lims)

    # 8. Questions for Further Investigation (driven by data gaps)
    qs = []
    if n_draft:
        qs.append(f"Do the {n_draft} draft finding(s) withstand analyst validation against the attached evidence?")
    if not evidence_items:
        qs.append("What primary evidence should be attached to support or refute the research question?")
    qs.append("Do independent sources outside the current collection show earlier appearances of the reported content?")
    qs.append(f"What additional collection would answer: \"{inv.research_question}\"?")
    questions = "\n".join(f"{i}. {q}" for i, q in enumerate(qs, 1))

    sections = {
        "Executive Summary": exec_summary,
        "Key Findings": key_findings,
        "What Changed": what_changed,
        "Why It Matters": why_it_matters,
        "Evidence": evidence_sec,
        "Confidence": confidence,
        "Known Limitations": known_limitations,
        "Questions for Further Investigation": questions,
    }

    md_lines = [
        f"# Executive Intelligence Brief: {inv.title}",
        f"**Date:** {ts_now} | **Level:** Executive Decision Support | **Status:** {inv.status}\n",
    ]
    if disclosure:
        md_lines.append(f"> **{disclosure}**\n")
    md_lines.append("---")
    for title, content in sections.items():
        md_lines.append(f"\n### {title}\n\n{content}")

    from app.reporting.analyst_report import _audit_report

    markdown_text = "\n".join(md_lines)
    _audit_report(session, user, system_context, investigation_id, "Executive Brief", markdown_text,
                  {"validated": [None] * n_val, "drafts": [None] * n_draft})

    return {
        "report_type": "Executive Brief",
        "investigation_id": investigation_id,
        "title": inv.title,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sections": sections,
        "markdown": markdown_text,
        "data_scope": summary,
        "findings_summary": {"validated_count": n_val, "draft_count": n_draft},
    }
