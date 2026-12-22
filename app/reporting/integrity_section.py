"""
Evidence-linked information-integrity sections for the analyst report.

These sections are computed from STORED derived-analysis rows (claims, framing observations,
cross-language clusters, provenance links, origin assessments, attribution hypotheses, audience
assessments). They never call a model and never promote an automated suggestion to "validated".

If a capability has no recorded analysis the section says so explicitly. Absence of analysis is not
evidence of absence.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.integrity import service

_MAX_ROWS = 25


def _clip(value: Any, n: int = 220) -> str:
    text = str(value or "").replace("\n", " ").replace("|", "/")
    return text[:n] + ("…" if len(text) > n else "")


def _claims_section(rows: List[Dict[str, Any]], overview: Dict[str, Any]) -> str:
    if not rows:
        return (
            "No claims have been extracted for this investigation. This is a coverage gap, not evidence that all "
            "statements are accurate."
        )
    lines = [
        f"- {overview.get('claims', len(rows))} claim row(s); {overview.get('verifiable_claims', 0)} potentially verifiable.",
        "- Automated statuses are rule suggestions from linked evidence; only rows marked `origin=analyst` are analyst decisions.",
        "- A claim with no linked evidence is `unverified`/`requires_review`, never `contradicted`.",
        "",
        "| Claim | Type | Status | Confidence | Origin | Evidence links | Excerpt |",
        "|---|---|---|---|---|---|---|",
    ]
    for claim in rows[:_MAX_ROWS]:
        links = claim.get("evidence_link_count")
        lines.append(
            f"| C-{claim['id']} | {claim['statement_type']} | {claim['verification_status']} | "
            f"{claim['confidence']} | {claim['origin']} / {claim['review_status']} | "
            f"{links if links is not None else 'see case'} | {_clip(claim['text'])} |"
        )
    if len(rows) > _MAX_ROWS:
        lines.append(f"\n_Only the first {_MAX_ROWS} claims are shown; the full set is available in the Integrity workspace._")
    return "\n".join(lines)


def _frames_section(rows: List[Dict[str, Any]], overview: Dict[str, Any]) -> str:
    if not rows:
        return (
            "No framing observations have been recorded. Framing analysis is candidate detection from observable "
            "cues; it is not a judgment about the speaker's intent."
        )
    counts = overview.get("frames_by_category", {})
    lines = [
        f"- {overview.get('frames', len(rows))} candidate observation(s) across {len(counts)} categories.",
        "- A technique label describes how a sentence tries to persuade. It does not establish falsity, intent, "
        "propaganda, coordination or attribution.",
        "",
        "**Category counts (candidates):** " + (", ".join(f"{k}={v}" for k, v in counts.items()) or "none"),
        "",
    ]
    for frame in rows[:_MAX_ROWS]:
        lines.append(
            f"- **{frame['category']}** ({frame['confidence']}; {frame['review_status']}; {frame['language']}): "
            f"“{_clip(frame['excerpt'])}” — reason: {_clip(frame['reason'], 180)}"
        )
        if frame.get("alternatives"):
            lines.append(f"  - Alternative interpretations: {'; '.join(frame['alternatives'])}")
    if len(rows) > _MAX_ROWS:
        lines.append(f"\n_Only the first {_MAX_ROWS} observations are shown._")
    return "\n".join(lines)


def _cluster_section(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return (
            "No cross-language claim clusters are recorded. Cross-language comparison is therefore not available "
            "for this case; this is a coverage limitation, not a finding that narratives are language-specific."
        )
    lines = [
        "- Clusters are MACHINE SUGGESTIONS from a deterministic cross-lingual matcher. Only anchored "
        "`likely_same_claim` pairs are linked; a shared subject is not sufficient.",
        f"- {sum(1 for c in rows if c['review_status'] == 'accepted')} of {len(rows)} cluster(s) have been accepted by an analyst.",
        "",
    ]
    for cluster in rows[:_MAX_ROWS]:
        members = cluster.get("members", [])
        langs = ", ".join(cluster.get("languages", [])) or "und"
        lines.append(
            f"- **Cluster {cluster['id']}** ({cluster['review_status']}; languages: {langs}; "
            f"first observed DOC-{cluster['first_observed_document_id']} at {cluster['first_observed_at']}): "
            f"{_clip(cluster['title'], 160)}"
        )
        for member in members[:4]:
            lines.append(f"  - DOC-{member['document_id']} [{member['language']}]: “{_clip(member['text'], 160)}”")
        if len(members) > 4:
            lines.append(f"  - … {len(members) - 4} more member(s)")
    if len(rows) > _MAX_ROWS:
        lines.append(f"\n_Only the first {_MAX_ROWS} clusters are shown._")
    return "\n".join(lines)


def _provenance_section(links: List[Dict[str, Any]], origin: Optional[Dict[str, Any]]) -> str:
    observed = sum(1 for l in links if l["basis"] == "observed")
    inferred = len(links) - observed
    lines = [
        f"- {len(links)} relationship(s): {observed} observed (shared text/hyperlink in the records), "
        f"{inferred} inferred (translation-assisted similarity).",
        "- A similarity score is a ranking heuristic, not a probability. Direction is stated only for an explicit "
        "hyperlink or a usable timestamp; otherwise it is unknown.",
    ]
    for link in links[:10]:
        lines.append(
            f"- DOC-{link['from_document_id']} → DOC-{link['to_document_id']} · {link['relation']} · "
            f"basis {link['basis']} · direction {link['direction_basis']}"
        )
    if origin:
        lines += [
            "",
            f"**Origin assessment ({origin['subject_type']} {origin['subject_id']}):** {origin['status']}.",
            f"- Earliest observed in this dataset: DOC-{origin['earliest_observed_document_id']} at "
            f"{origin['earliest_observed_at']}.",
            f"- Earliest known from analyst research: {origin['earliest_known_reference'] or 'none recorded'} "
            f"({origin['earliest_known_at'] or 'date unknown'}).",
            f"- {origin['caveat']}",
        ]
    else:
        lines += [
            "",
            "No origin assessment is recorded. The earliest document in the database must not be described as the "
            "origin of the narrative.",
        ]
    return "\n".join(lines)


def _attribution_section(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return (
            "No attribution hypotheses are recorded. No actor, organization or state relationship is asserted by "
            "this report."
        )
    lines = [
        "- Attribution is recorded as specific, typed relationships. Evidence for publisher status does not establish "
        "ownership, funding, direction or state control.",
        f"- {sum(1 for h in rows if h['status'] == 'proposed')} of {len(rows)} hypothesis(es) remain proposed; "
        "only analyst-accepted hypotheses are analyst assessments.",
        "",
    ]
    for hypothesis in rows[:_MAX_ROWS]:
        assessment = hypothesis.get("assessment", {}) or {}
        lines.append(
            f"### {hypothesis['subject']} → {hypothesis['actor']} ({hypothesis['relationship_type']})\n"
            f"- Status: {hypothesis['status']}; recorded confidence: {hypothesis['confidence']}; "
            f"rule maximum: {assessment.get('max_confidence', 'insufficient')}.\n"
            f"- Claim: {_clip(hypothesis['statement'], 300)}\n"
            f"- Evidence: {len(hypothesis.get('evidence', []))} item(s); "
            f"{assessment.get('independent_supporting_items', 0)} independent supporting, "
            f"{assessment.get('contradicting_items', 0)} contradicting.\n"
            f"- Unproven links: {_clip(hypothesis.get('unproven_links') or 'none recorded', 220)}\n"
            f"- Alternative explanations: {_clip(hypothesis.get('alternative_explanations') or 'none recorded', 220)}"
        )
        for reason in assessment.get("reasons", []):
            lines.append(f"  - {reason}")
    if len(rows) > _MAX_ROWS:
        lines.append(f"\n_Only the first {_MAX_ROWS} hypotheses are shown._")
    return "\n".join(lines)


def _audience_section(distribution: Dict[str, Any], rows: List[Dict[str, Any]]) -> str:
    lines = [
        "Availability, exposure and effects are reported separately and are not interchangeable.",
        f"- Observed in the collected data: {distribution.get('items', 0)} item(s); "
        f"first {distribution.get('first_seen') or 'unknown'}, last {distribution.get('last_seen') or 'unknown'}; "
        f"{distribution.get('undated_items', 0)} undated.",
        f"- Platforms: {distribution.get('platforms', {})}",
        f"- Languages: {distribution.get('languages', {})}",
        f"- {distribution.get('caveat', '')}",
    ]
    signals = distribution.get("intended_audience_signals", {}) or {}
    if signals.get("signals"):
        lines.append("- Intended-audience HYPOTHESIS inputs (not a conclusion): " + "; ".join(signals["signals"]))
        lines.append("  - Alternatives: " + "; ".join(signals.get("alternatives", [])))
    if not rows:
        lines.append("- No audience assessments (exposure/effect) are recorded. Effects on belief or behaviour are unknown.")
        return "\n".join(lines)
    for kind in ("intended_audience", "observed_distribution", "measured_exposure", "demonstrated_effect"):
        group = [r for r in rows if r["kind"] == kind]
        if not group:
            continue
        lines.append(f"\n**{kind.replace('_', ' ').title()}**")
        for row in group[:_MAX_ROWS]:
            metric = ""
            if row.get("metric_name"):
                metric = (f" — metric {row['metric_name']}={row.get('metric_value')} "
                          f"(source: {row.get('metric_source')}; definition: {row.get('metric_definition')})")
            lines.append(
                f"- [{row['confidence']}] {_clip(row['statement'], 300)}{metric}"
                + (f" — limitations: {_clip(row.get('limitations'), 160)}" if row.get("limitations") else "")
            )
    return "\n".join(lines)


def build_integrity_sections(session: Session, investigation_id: int) -> Dict[str, str]:
    """
    Return report sections 14-19. Read-only, system-context; failures degrade to explicit unavailability.
    """
    try:
        overview = service.overview(session, investigation_id, None, system_context=True)
        claims = service.list_claims(session, investigation_id, None, limit=1000, system_context=True)
        for claim in claims:
            full = service.get_claim(session, investigation_id, claim["id"], None, system_context=True)
            claim["evidence_link_count"] = len((full or {}).get("evidence_links", []))
        frames = service.list_frames(session, investigation_id, None, limit=1000, system_context=True)
        clusters = service.list_clusters(session, investigation_id, None, limit=200, system_context=True)
        links = service.list_provenance(session, investigation_id, None, limit=500, system_context=True)
        hypotheses = service.list_attribution(session, investigation_id, None, limit=200, system_context=True)
        audience_rows = service.list_audience(session, investigation_id, None, limit=200, system_context=True)
        distribution = service.observed_distribution_summary(session, investigation_id, None, system_context=True)
        # The report names the best-documented cluster's origin, if an origin assessment exists.
        origin = None
        if clusters:
            origin = service.get_origin(session, investigation_id, "cluster", clusters[0]["id"], None,
                                        system_context=True)
        if origin is None and claims:
            origin = service.get_origin(session, investigation_id, "claim", claims[0]["id"], None,
                                        system_context=True)
    except Exception as exc:  # never break report generation because derived analysis is unavailable
        message = (
            f"Information-integrity analysis could not be read for this report ({type(exc).__name__}). "
            "Treat every integrity conclusion as unavailable for this run."
        )
        return {
            "14. Claims and Verification": message,
            "15. Framing Observations": message,
            "16. Cross-Language Relationships": message,
            "17. Provenance and Narrative Origin": message,
            "18. Attribution Assessment": message,
            "19. Audience, Distribution and Effects": message,
        }

    return {
        "14. Claims and Verification": _claims_section(claims, overview),
        "15. Framing Observations": _frames_section(frames, overview),
        "16. Cross-Language Relationships": _cluster_section(clusters),
        "17. Provenance and Narrative Origin": _provenance_section(links, origin),
        "18. Attribution Assessment": _attribution_section(hypotheses),
        "19. Audience, Distribution and Effects": _audience_section(distribution, audience_rows),
    }


__all__ = ["build_integrity_sections"]
