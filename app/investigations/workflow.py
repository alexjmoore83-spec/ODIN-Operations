"""
Analyst Investigation Workspace Workflow Engine.
Provides core operations for managing active investigation scopes,
linking evidence, promoting AI synthesis to draft findings, and enforcing
human-analyst validation boundaries.
"""

from typing import Tuple, Optional, List, Dict, Any
from sqlalchemy.orm import Session
from sqlalchemy import or_

from app.database.models import (
    Investigation,
    AnalyticFinding,
    Evidence,
    Hypothesis,
    EvidenceHypothesisEvaluation,
)
from app.evidence.citations import extract_citations, validate_citations, sanitize_citations
from app.core.logging import get_logger

logger = get_logger("investigations.workflow")


def _actor_label(user: Optional[Any], system_context: bool) -> str:
    """Audit label for the account (or trusted internal path) performing a validation action."""
    username = getattr(user, "username", None) if user is not None else None
    if system_context:
        return f"system_context(caller={username})" if username else "system_context"
    return username or "anonymous"


def _audit(session: Session, action: str, user: Optional[Any], system_context: bool, target: str,
           outcome: str = "ok", details: Optional[Dict[str, Any]] = None) -> None:
    """Append a tamper-evident audit event; never raises into the business operation."""
    from app.core import audit

    audit.record(session, action, actor=audit.actor_of(user, system_context, "workflow"), target=target,
                 outcome=outcome, details=details)


def save_synthesis_as_finding(
    session: Session,
    investigation_id: int,
    synthesis: str,
    default_confidence: str = "Moderate",
    methodology: str = "AI-assisted synthesis (requires human review)",
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[Optional[AnalyticFinding], bool, str]:
    """
    Promote an AI synthesis into an AnalyticFinding record linked to an investigation.
    
    Guarantees:
    1. Investigation must exist in database.
    2. Synthesis must not be empty.
    3. Validates citations against database evidence registry using authoritative firewall;
       neutralizes invalid/unauthorized tokens before storage.
    4. Enforces duplicate protection without database schema changes.
    5. Enforces human validation boundary: analyst_validated is strictly False.
    6. Default confidence is conservative ('Moderate').
    7. Fully rolls back transactions upon database errors.
    """
    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Invalid investigation ID: {investigation_id}."

    if not synthesis or not synthesis.strip():
        return None, False, "Cannot save empty synthesis as an analytic finding."

    refusal = _actor_check(user, investigation_id, "save a finding", system_context)
    if refusal:
        return None, False, refusal
    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return None, False, f"Target investigation #{investigation_id} not found."

    clean_synthesis = synthesis.strip()
    if len(clean_synthesis) > 30000:
        clean_synthesis = clean_synthesis[:30000] + "\n\n[TRUNCATED: Synthesis exceeded maximum record size]"

    # Normalize confidence to recognized levels
    valid_confidences = {"High", "Moderate", "Low"}
    norm_confidence = default_confidence if default_confidence in valid_confidences else "Moderate"

    # 1. Extract and Validate Citations strictly using authoritative citation firewall.
    #    Tokens attached to a *different* investigation are rejected (cross-case contamination).
    audit = validate_citations(session, clean_synthesis, investigation_id=investigation_id)
    valid_tokens: List[str] = audit.get("valid_citations", [])

    # If synthesis contained invalid citations, sanitize them so unverified tokens are not permanently stored
    if audit.get("invalid_citations"):
        clean_synthesis, _ = sanitize_citations(clean_synthesis, audit["invalid_citations"])

    # 2. Duplicate Protection Check against existing findings
    existing = (
        session.query(AnalyticFinding)
        .filter_by(investigation_id=investigation_id, finding=clean_synthesis)
        .first()
    )
    if existing:
        logger.info(
            f"Duplicate finding detected for investigation #{investigation_id}: Finding #{existing.id}"
        )
        return existing, False, f"Finding already recorded in Investigation #{investigation_id} (Finding #{existing.id})."

    # 3. Formulate Draft AnalyticFinding
    new_finding = AnalyticFinding(
        investigation_id=investigation_id,
        finding=clean_synthesis,
        confidence=norm_confidence,
        methodology=methodology,
        analyst_validated=False,  # Human validation boundary strictly enforced
    )
    new_finding.set_evidence_ids(valid_tokens)

    try:
        session.add(new_finding)
        session.commit()
        session.refresh(new_finding)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to commit finding for investigation #{investigation_id}: {e}")
        return None, False, f"Database transaction failed: {e}"

    _audit(session, "finding.create", user, system_context, f"finding:{new_finding.id}",
           details={"investigation": investigation_id, "origin": "ai_synthesis", "citations": len(valid_tokens)})
    logger.info(
        f"Saved AI synthesis as draft Finding #{new_finding.id} for investigation #{investigation_id} "
        f"with {len(valid_tokens)} verified citations."
    )
    return new_finding, True, "Finding saved for analyst review."


VALID_CONFIDENCE_LEVELS = ("Low", "Moderate", "High")


def record_analyst_finding(
    session: Session,
    investigation_id: int,
    finding_text: str,
    evidence_tokens: Optional[List[str]] = None,
    confidence: str = "Moderate",
    methodology: Optional[str] = None,
    user: Optional[Any] = None,
) -> Tuple[Optional[AnalyticFinding], bool, str]:
    """
    Record an analyst-authored draft finding through the service boundary.

    Guarantees:
    1. Caller must be an active Admin/Analyst authorized for the investigation
       (``user=None`` is only accepted when authentication is disabled for local dev).
    2. Every referenced EVID token must exist AND be attached to this investigation.
    3. The finding is ALWAYS stored with analyst_validated=False; validation is a separate,
       administrator-only action (approve_and_validate_finding).
    """
    from app.investigations.access import can_view_investigation
    from app.auth.rbac import can_submit_finding
    from app.core.config import settings

    if user is not None:
        if not getattr(user, "is_active", False) or not can_submit_finding(user):
            return None, False, "Permission denied: an active analyst account is required to record findings."
    elif getattr(settings, "AUTH_ENABLED", True):
        return None, False, "Authentication required: sign in to record findings."

    if not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Invalid investigation ID: {investigation_id}."
    if not can_view_investigation(user, investigation_id):
        return None, False, f"Access denied: you are not authorized for Investigation #{investigation_id}."

    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return None, False, f"Target investigation #{investigation_id} not found."

    text = (finding_text or "").strip()
    if not text:
        return None, False, "Finding statement cannot be empty."
    if len(text) > 10000:
        return None, False, "Finding statement exceeds 10,000 characters."

    tokens = [t.strip() for t in (evidence_tokens or []) if t and t.strip()]
    tokens = list(dict.fromkeys(tokens))
    if tokens:
        found = {
            ev.evidence_id: ev
            for ev in session.query(Evidence).filter(Evidence.evidence_id.in_(tokens)).all()
        }
        missing = [t for t in tokens if t not in found]
        if missing:
            return None, False, f"Unknown evidence token(s): {', '.join(missing)}."
        out_of_scope = [t for t in tokens if found[t].investigation_id != investigation_id]
        if out_of_scope:
            return (
                None,
                False,
                f"Evidence token(s) {', '.join(out_of_scope)} are not attached to Investigation #{investigation_id}. "
                "Attach evidence to the case before citing it.",
            )

    finding = AnalyticFinding(
        investigation_id=investigation_id,
        finding=text,
        confidence=confidence if confidence in VALID_CONFIDENCE_LEVELS else "Moderate",
        methodology=(methodology or "").strip() or "Analyst-authored assertion (requires validation)",
        analyst_validated=False,
    )
    finding.set_evidence_ids(tokens)
    try:
        session.add(finding)
        session.commit()
        session.refresh(finding)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to record analyst finding for investigation #{investigation_id}: {e}")
        return None, False, "Database transaction failed while recording the finding."

    actor = getattr(user, "username", "local-dev (auth disabled)")
    _audit(session, "finding.create", user, False, f"finding:{finding.id}",
           details={"investigation": investigation_id, "origin": "analyst", "citations": len(tokens)})
    logger.info(
        f"Analyst finding #{finding.id} recorded in investigation #{investigation_id} by {actor} "
        f"with {len(tokens)} evidence token(s); status=REQUIRES VALIDATION."
    )
    return finding, True, f"Finding #{finding.id} recorded. Status: REQUIRES VALIDATION."


def _actor_check(
    user: Optional[Any], investigation_id: int, action: str, system_context: bool = False
) -> Optional[str]:
    """Return a refusal message when the caller may not perform ``action`` (fail closed; see access.py)."""
    from app.investigations.access import authorize_case_action

    return authorize_case_action(user, investigation_id, action, system_context=system_context)


def create_investigation(
    session: Session,
    title: str,
    research_question: str,
    user: Optional[Any] = None,
) -> Tuple[Optional[Investigation], bool, str]:
    """
    Open a new investigation through the service boundary.

    * Requires an active analyst/admin when a user is supplied (and refuses anonymous callers
      when authentication is enabled).
    * Case-scoped analysts cannot open cases: they could not access the case they create, and
      expanding their own scope is an administrator decision.
    * Status is always OPEN; the creation is audit-logged with the actor.
    """
    from app.auth.rbac import can_submit_finding, is_admin
    from app.core.config import settings

    clean_title = (title or "").strip()
    clean_question = (research_question or "").strip()
    if not clean_title or not clean_question:
        return None, False, "Both a title and a research question are required."
    if len(clean_title) > 255:
        return None, False, "Title must be 255 characters or fewer."

    if user is None:
        if getattr(settings, "AUTH_ENABLED", True):
            return None, False, "Authentication required: sign in to open investigations."
    else:
        if not getattr(user, "is_active", False) or not can_submit_finding(user):
            return None, False, "Permission denied: an active analyst account is required to open investigations."
        if not is_admin(user) and getattr(user, "authorized_investigation_ids", None) is not None:
            return None, False, (
                "Your account is scoped to specific investigations, so a new case would not be visible to you. "
                "Ask an administrator to open it and grant access."
            )

    inv = Investigation(title=clean_title, research_question=clean_question, status="OPEN")
    try:
        session.add(inv)
        session.commit()
        session.refresh(inv)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to create investigation: {e}")
        return None, False, "Database transaction failed while creating the investigation."
    _audit(session, "investigation.create", user, False, f"investigation:{inv.id}")
    logger.info(
        f"AUDIT investigation_created id={inv.id} actor={getattr(user, 'username', 'local-dev (auth disabled)')}"
    )
    return inv, True, f"Investigation #{inv.id} opened."


def attach_evidence_to_investigation(
    session: Session,
    investigation_id: int,
    evidence_id: str,
    allow_transfer: bool = False,
    *,
    user: Optional[Any] = None,
    system_context: bool = False,
) -> Tuple[Optional[Evidence], bool, str]:
    """
    Attach an existing evidence record to an investigation.
    
    Guarantees:
    1. Investigation must exist in database.
    2. Evidence record must exist in database.
    3. Duplicate protection: if already attached to this investigation, returns (ev, False, message).
    4. Cross-case protection: if already attached to another investigation, rejects unless allow_transfer=True.
    5. Explicit: only establishes the investigation_id link; never alters text, provenance, hash, or tokens.
    6. Fully rolls back transactions upon database errors.
    7. Returns (evidence, success, status_message).
    """
    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Target investigation #{investigation_id} not found."

    if not evidence_id or not evidence_id.strip():
        return None, False, "Evidence ID cannot be empty."

    clean_ev_id = evidence_id.strip()

    refusal = _actor_check(user, investigation_id, "attach evidence", system_context)
    if refusal:
        return None, False, refusal

    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return None, False, f"Target investigation #{investigation_id} not found."

    ev = session.query(Evidence).filter_by(evidence_id=clean_ev_id).first()
    if not ev:
        return None, False, f"Evidence record '{clean_ev_id}' not found in database."

    # Transferring evidence away from another case also requires access to that case.
    if not system_context and ev.investigation_id not in (None, investigation_id):
        other_refusal = _actor_check(user, ev.investigation_id, "transfer evidence", system_context)
        if other_refusal:
            return ev, False, other_refusal

    # Duplicate Protection Check
    if ev.investigation_id == investigation_id:
        return ev, False, f"Evidence {clean_ev_id} is already attached to Investigation #{investigation_id}."

    # Cross-Case Contamination Protection
    if ev.investigation_id is not None and ev.investigation_id != investigation_id and not allow_transfer:
        return (
            ev,
            False,
            f"Evidence {clean_ev_id} is currently attached to Investigation #{ev.investigation_id}. "
            f"Detach it from Investigation #{ev.investigation_id} first or specify allow_transfer=True to prevent cross-case contamination.",
        )

    try:
        ev.investigation_id = investigation_id
        session.commit()
        session.refresh(ev)
        session.refresh(inv)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to attach evidence {clean_ev_id} to investigation #{investigation_id}: {e}")
        return None, False, f"Database transaction failed: {e}"

    _audit(session, "evidence.attach", user, system_context, f"evidence:{clean_ev_id}",
           details={"investigation": investigation_id})
    logger.info(
        f"AUDIT evidence_attached token={clean_ev_id} investigation={investigation_id} "
        f"actor={getattr(user, 'username', 'internal')}"
    )
    return ev, True, f"Evidence {clean_ev_id} successfully attached to Investigation #{investigation_id}."


def detach_evidence_from_investigation(
    session: Session,
    investigation_id: int,
    evidence_id: str,
    *,
    user: Optional[Any] = None,
    system_context: bool = False,
) -> Tuple[Optional[Evidence], bool, str]:
    """
    Safely detach an existing evidence record from an investigation without deleting
    the underlying evidence record.
    
    Guarantees:
    1. Investigation must exist in database.
    2. Evidence record must exist and currently be attached to this investigation.
    3. Never deletes the underlying Evidence record or its document/source associations.
    4. Sets evidence.investigation_id = None.
    5. Fully rolls back transactions upon database errors.
    6. Returns (evidence, success, status_message).
    """
    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Target investigation #{investigation_id} not found."

    if not evidence_id or not evidence_id.strip():
        return None, False, "Evidence ID cannot be empty."

    clean_ev_id = evidence_id.strip()

    refusal = _actor_check(user, investigation_id, "detach evidence", system_context)
    if refusal:
        return None, False, refusal

    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return None, False, f"Target investigation #{investigation_id} not found."

    ev = session.query(Evidence).filter_by(evidence_id=clean_ev_id, investigation_id=investigation_id).first()
    if not ev:
        return None, False, f"Evidence {clean_ev_id} is not currently attached to Investigation #{investigation_id}."

    try:
        ev.investigation_id = None
        session.commit()
        session.refresh(ev)
        session.refresh(inv)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to detach evidence {clean_ev_id} from investigation #{investigation_id}: {e}")
        return None, False, f"Database transaction failed: {e}"

    _audit(session, "evidence.detach", user, system_context, f"evidence:{clean_ev_id}",
           details={"investigation": investigation_id})
    logger.info(f"Detached evidence {clean_ev_id} from investigation #{investigation_id}; underlying record preserved.")
    return ev, True, f"Evidence {clean_ev_id} removed from Investigation #{investigation_id} (evidence preserved in database)."


def search_available_evidence(
    session: Session,
    investigation_id: int,
    search_term: Optional[str] = None,
    limit: int = 50,
    include_other_investigations: bool = False,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> List[Evidence]:
    """
    Search for evidence records available for attachment to the given investigation.
    By default, returns unattached platform catalog evidence (investigation_id is None).
    If include_other_investigations=True, also includes evidence attached to other investigations.
    Supports matching evidence_id, excerpt, or evidence_type.
    """
    if not system_context:
        from app.investigations.scoping import catalog_restricted

        if catalog_restricted(user):
            return []  # case-restricted (or anonymous) callers do not browse the unassigned catalog
        if include_other_investigations and user is not None:
            from app.investigations.access import accessible_investigation_ids

            allowed = accessible_investigation_ids(session, user)
            if allowed is not None:  # never list evidence of cases the caller cannot access
                include_other_investigations = False
    if include_other_investigations:
        q = session.query(Evidence).filter(
            (Evidence.investigation_id != investigation_id) | (Evidence.investigation_id.is_(None))
        )
    else:
        q = session.query(Evidence).filter(Evidence.investigation_id.is_(None))

    if search_term and search_term.strip():
        term = f"%{search_term.strip()}%"
        q = q.filter(
            or_(
                Evidence.evidence_id.ilike(term),
                Evidence.excerpt.ilike(term),
                Evidence.evidence_type.ilike(term),
            )
        )
    return q.order_by(Evidence.collected_at.desc()).limit(limit).all()


def approve_and_validate_finding(
    session: Session,
    investigation_id: int,
    finding_id: int,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[Optional[AnalyticFinding], bool, str]:
    """
    Explicitly approve and validate an analytic finding for an investigation.
    
    Guarantees:
    1. Finding must exist and belong to the active investigation.
    2. Authoritative evidence validation:
       Every EVID token in finding.get_evidence_ids() must exist in the database Evidence registry
       AND must either belong to this investigation or be unassigned catalog evidence.
       If any token is invalid, unrecorded, or assigned to a different investigation, approval is PREVENTED.
    3. Mutates ONLY analyst_validated = True.
    4. Does not alter finding text, confidence, methodology, or evidence tokens.
    5. Role boundary: Requires an active Administrator user, or explicit system_context=True.
       Direct calls with user=None, invalid users, inactive users, or unauthorized users fail closed immediately.
    6. Fully rolls back transactions upon database errors.
    7. Returns (finding, success, status_message).
    """
    actor = _actor_label(user, system_context)
    if not system_context:
        if user is None:
            logger.warning(f"AUDIT finding-approval DENIED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: unauthenticated")
            _audit(session, "finding.validate", user, False, f"finding:{finding_id}", "denied", {"reason": "unauthenticated", "investigation": investigation_id})
            return None, False, "Authentication required: A verified administrator user is required to validate findings."
        if not getattr(user, "is_active", False):
            logger.warning(f"AUDIT finding-approval DENIED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: inactive account")
            _audit(session, "finding.validate", user, False, f"finding:{finding_id}", "denied", {"reason": "inactive", "investigation": investigation_id})
            return None, False, "Permission denied: Inactive user accounts cannot validate findings."
        from app.auth.rbac import can_validate_findings
        from app.investigations.access import can_view_investigation
        if not can_validate_findings(user):
            logger.warning(f"AUDIT finding-approval DENIED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: not an administrator")
            _audit(session, "finding.validate", user, False, f"finding:{finding_id}", "denied", {"reason": "not_admin", "investigation": investigation_id})
            return None, False, "Permission denied: Administrator privileges required to validate findings."
        if not can_view_investigation(user, investigation_id):
            logger.warning(f"AUDIT finding-approval DENIED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: no investigation access")
            _audit(session, "finding.validate", user, False, f"finding:{finding_id}", "denied", {"reason": "no_case_access", "investigation": investigation_id})
            return None, False, f"Access denied: you are not authorized for Investigation #{investigation_id}."
    else:
        logger.info(
            f"AUDIT Privileged system_context invoked for finding approval: actor={actor} "
            f"Finding #{finding_id} in Investigation #{investigation_id}."
        )

    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Investigation #{investigation_id} not found."

    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return None, False, f"Investigation #{investigation_id} not found."

    finding = session.query(AnalyticFinding).filter_by(id=finding_id, investigation_id=investigation_id).first()
    if not finding:
        return None, False, f"Finding #{finding_id} not found in Investigation #{investigation_id}."

    # Authoritative Evidence Registry & Case Scope Verification
    referenced_tokens = finding.get_evidence_ids()
    if referenced_tokens:
        invalid_tokens = []
        unscoped_tokens = []
        for tok in referenced_tokens:
            ev_rec = session.query(Evidence).filter_by(evidence_id=tok).first()
            if not ev_rec:
                invalid_tokens.append(tok)
            elif ev_rec.investigation_id is not None and ev_rec.investigation_id != investigation_id:
                unscoped_tokens.append(f"{tok} (assigned to Case #{ev_rec.investigation_id})")

        if invalid_tokens:
            logger.warning(
                f"Approval rejected for Finding #{finding_id}: Referenced unauthorized/nonexistent tokens: {invalid_tokens}"
            )
            return (
                finding,
                False,
                f"Cannot validate Finding #{finding_id}: Referenced token(s) {', '.join(invalid_tokens)} do not exist in the authoritative Evidence registry.",
            )

        if unscoped_tokens:
            logger.warning(
                f"Approval rejected for Finding #{finding_id}: Referenced tokens assigned to other cases: {unscoped_tokens}"
            )
            return (
                finding,
                False,
                f"Cannot validate Finding #{finding_id}: Referenced token(s) {', '.join(unscoped_tokens)} are assigned to another investigation and outside Case #{investigation_id} scope.",
            )

    try:
        finding.analyst_validated = True
        session.commit()
        session.refresh(finding)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to approve finding #{finding_id} in investigation #{investigation_id}: {e}")
        return finding, False, f"Database transaction failed: {e}"

    _audit(session, "finding.validate", user, system_context, f"finding:{finding_id}",
           details={"investigation": investigation_id})
    logger.info(
        f"AUDIT finding-approval GRANTED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: "
        "marked HUMAN VALIDATED."
    )
    return finding, True, f"Finding #{finding_id} successfully approved and marked as HUMAN VALIDATED."


def revoke_finding_validation(
    session: Session,
    investigation_id: int,
    finding_id: int,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[Optional[AnalyticFinding], bool, str]:
    """
    Revoke human validation for a finding, returning it to REQUIRES VALIDATION status.
    
    Guarantees:
    1. Finding must exist and belong to the active investigation.
    2. Role boundary: Requires an active Administrator user, or explicit system_context=True.
       Direct calls with user=None, invalid users, inactive users, or unauthorized users fail closed immediately.
    3. Sets analyst_validated = False.
    4. Does not alter finding text, confidence, methodology, or evidence tokens.
    5. Fully rolls back transactions upon database errors.
    6. Returns (finding, success, status_message).
    """
    actor = _actor_label(user, system_context)
    if not system_context:
        if user is None:
            logger.warning(f"AUDIT finding-revocation DENIED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: unauthenticated")
            _audit(session, "finding.revoke_validation", user, False, f"finding:{finding_id}", "denied", {"reason": "unauthenticated", "investigation": investigation_id})
            return None, False, "Authentication required: A verified administrator user is required to revoke finding validation."
        if not getattr(user, "is_active", False):
            logger.warning(f"AUDIT finding-revocation DENIED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: inactive account")
            _audit(session, "finding.revoke_validation", user, False, f"finding:{finding_id}", "denied", {"reason": "inactive", "investigation": investigation_id})
            return None, False, "Permission denied: Inactive user accounts cannot revoke finding validation."
        from app.auth.rbac import can_validate_findings
        from app.investigations.access import can_view_investigation
        if not can_validate_findings(user):
            logger.warning(f"AUDIT finding-revocation DENIED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: not an administrator")
            _audit(session, "finding.revoke_validation", user, False, f"finding:{finding_id}", "denied", {"reason": "not_admin", "investigation": investigation_id})
            return None, False, "Permission denied: Administrator privileges required to revoke finding validation."
        if not can_view_investigation(user, investigation_id):
            logger.warning(f"AUDIT finding-revocation DENIED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: no investigation access")
            _audit(session, "finding.revoke_validation", user, False, f"finding:{finding_id}", "denied", {"reason": "no_case_access", "investigation": investigation_id})
            return None, False, f"Access denied: you are not authorized for Investigation #{investigation_id}."
    else:
        logger.info(
            f"AUDIT Privileged system_context invoked for finding revocation: actor={actor} "
            f"Finding #{finding_id} in Investigation #{investigation_id}."
        )

    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Investigation #{investigation_id} not found."

    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return None, False, f"Investigation #{investigation_id} not found."

    finding = session.query(AnalyticFinding).filter_by(id=finding_id, investigation_id=investigation_id).first()
    if not finding:
        return None, False, f"Finding #{finding_id} not found in Investigation #{investigation_id}."

    try:
        finding.analyst_validated = False
        session.commit()
        session.refresh(finding)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to revoke finding #{finding_id} in investigation #{investigation_id}: {e}")
        return finding, False, f"Database transaction failed: {e}"

    _audit(session, "finding.revoke_validation", user, system_context, f"finding:{finding_id}",
           details={"investigation": investigation_id})
    logger.info(
        f"AUDIT finding-revocation GRANTED actor={actor} finding=#{finding_id} investigation=#{investigation_id}: "
        "returned to REQUIRES VALIDATION."
    )
    return finding, True, f"Finding #{finding_id} returned to REQUIRES VALIDATION."


# =============================================================================
# ANALYSIS OF COMPETING HYPOTHESES (ACH) WORKFLOW OPERATIONS
# =============================================================================


class CrossInvestigationBoundaryError(ValueError):
    """Raised when an operation attempts to link or evaluate evidence across distinct investigation boundaries."""
    pass


def create_hypothesis(
    session: Session,
    investigation_id: int,
    title: str,
    description: str,
    status: str = "ACTIVE",
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[Optional[Hypothesis], bool, str]:
    """
    Create a new hypothesis scoped to an investigation.
    """
    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Invalid investigation ID: {investigation_id}."

    if not title or not title.strip():
        return None, False, "Hypothesis title cannot be empty."

    if not description or not description.strip():
        return None, False, "Hypothesis description cannot be empty."

    refusal = _actor_check(user, investigation_id, "create a hypothesis", system_context)
    if refusal:
        return None, False, refusal
    inv = session.query(Investigation).filter_by(id=investigation_id).first()
    if not inv:
        return None, False, f"Target investigation #{investigation_id} not found."

    valid_statuses = {"ACTIVE", "ACCEPTED", "REFUTED", "INCONCLUSIVE"}
    norm_status = status.upper().strip() if status else "ACTIVE"
    if norm_status not in valid_statuses:
        norm_status = "ACTIVE"

    hyp = Hypothesis(
        investigation_id=investigation_id,
        title=title.strip(),
        description=description.strip(),
        status=norm_status,
    )

    try:
        session.add(hyp)
        session.commit()
        session.refresh(hyp)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to create hypothesis for investigation #{investigation_id}: {e}")
        return None, False, f"Database transaction failed: {e}"

    logger.info(f"Created Hypothesis #{hyp.id} ('{hyp.title}') for investigation #{investigation_id}.")
    return hyp, True, f"Hypothesis #{hyp.id} created successfully."


def update_hypothesis(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
    title: Optional[str] = None,
    description: Optional[str] = None,
    status: Optional[str] = None,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[Optional[Hypothesis], bool, str]:
    """
    Update an existing hypothesis.
    """
    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Invalid investigation ID: {investigation_id}."

    refusal = _actor_check(user, investigation_id, "update a hypothesis", system_context)
    if refusal:
        return None, False, refusal
    hyp = session.query(Hypothesis).filter_by(id=hypothesis_id, investigation_id=investigation_id).first()
    if not hyp:
        return None, False, f"Hypothesis #{hypothesis_id} not found in Investigation #{investigation_id}."

    if title is not None:
        if not title.strip():
            return None, False, "Hypothesis title cannot be empty."
        hyp.title = title.strip()

    if description is not None:
        if not description.strip():
            return None, False, "Hypothesis description cannot be empty."
        hyp.description = description.strip()

    if status is not None:
        norm_status = status.upper().strip()
        valid_statuses = {"ACTIVE", "ACCEPTED", "REFUTED", "INCONCLUSIVE"}
        if norm_status in valid_statuses:
            hyp.status = norm_status

    try:
        session.commit()
        session.refresh(hyp)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to update hypothesis #{hypothesis_id}: {e}")
        return None, False, f"Database transaction failed: {e}"

    logger.info(f"Updated Hypothesis #{hyp.id} in investigation #{investigation_id}.")
    return hyp, True, f"Hypothesis #{hyp.id} updated successfully."


def delete_hypothesis(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[bool, str]:
    """
    Delete a hypothesis and cascade its evaluations, preserving underlying Evidence records.
    """
    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return False, f"Invalid investigation ID: {investigation_id}."

    refusal = _actor_check(user, investigation_id, "delete a hypothesis", system_context)
    if refusal:
        return False, refusal
    hyp = session.query(Hypothesis).filter_by(id=hypothesis_id, investigation_id=investigation_id).first()
    if not hyp:
        return False, f"Hypothesis #{hypothesis_id} not found in Investigation #{investigation_id}."

    try:
        session.delete(hyp)
        session.commit()
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to delete hypothesis #{hypothesis_id}: {e}")
        return False, f"Database transaction failed: {e}"

    logger.info(f"Deleted Hypothesis #{hypothesis_id} from investigation #{investigation_id}; underlying evidence preserved.")
    return True, f"Hypothesis #{hypothesis_id} deleted successfully."


def set_evidence_hypothesis_evaluation(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
    evidence_id: str,
    assessment: str,
    diagnostic_weight: float = 1.0,
    analyst_note: Optional[str] = None,
    is_ai_suggested: bool = False,
    analyst_validated: Optional[bool] = None,
    raise_on_cross_case: bool = False,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[Optional[EvidenceHypothesisEvaluation], bool, str]:
    """
    Create or update an evidence-hypothesis evaluation cell in the ACH matrix.
    
    Guarantees:
    1. Investigation and Hypothesis must exist and match.
    2. Enforces cross-investigation boundary: Evidence.investigation_id == Hypothesis.investigation_id.
       Cross-investigation evaluation rolls back safely and returns error.
    3. Assessment must be in {"CONSISTENT", "INCONSISTENT", "NEUTRAL", "NOT_ESTABLISHED"}.
    4. Diagnostic weight is clamped between 0.1 and 2.0 (default 1.0).
    5. Human-authored default: is_ai_suggested=False, analyst_validated=True.
       AI-suggested default: is_ai_suggested=True, analyst_validated=False.
    6. Prevents duplicate evaluation records: updates existing record in place (upsert).
    7. Fully rolls back on error.
    """
    if investigation_id is None or not isinstance(investigation_id, int) or investigation_id <= 0:
        return None, False, f"Invalid investigation ID: {investigation_id}."

    if not evidence_id or not evidence_id.strip():
        return None, False, "Evidence ID cannot be empty."
    clean_ev_id = evidence_id.strip()

    norm_assessment = assessment.upper().strip() if assessment else ""
    valid_assessments = {"CONSISTENT", "INCONSISTENT", "NEUTRAL", "NOT_ESTABLISHED"}
    if norm_assessment not in valid_assessments:
        return None, False, f"Invalid assessment '{assessment}'. Must be one of: {', '.join(sorted(valid_assessments))}."

    # Validate Hypothesis
    refusal = _actor_check(user, investigation_id, "evaluate evidence against a hypothesis", system_context)
    if refusal:
        return None, False, refusal
    hyp = session.query(Hypothesis).filter_by(id=hypothesis_id).first()
    if not hyp:
        return None, False, f"Hypothesis #{hypothesis_id} not found."
    if hyp.investigation_id != investigation_id:
        return None, False, f"Hypothesis #{hypothesis_id} belongs to Investigation #{hyp.investigation_id}, not #{investigation_id}."

    # Validate Evidence & Cross-Investigation Barrier
    ev = session.query(Evidence).filter_by(evidence_id=clean_ev_id).first()
    if not ev:
        return None, False, f"Evidence record '{clean_ev_id}' not found in database."

    # Enforce strict case boundary: Evidence.investigation_id == Hypothesis.investigation_id
    if ev.investigation_id != hyp.investigation_id:
        session.rollback()
        err_msg = (
            f"Cross-investigation evaluation rejected: Evidence {clean_ev_id} is assigned to "
            f"Case #{ev.investigation_id}, whereas Hypothesis #{hypothesis_id} belongs to Case #{hyp.investigation_id}."
        )
        logger.warning(err_msg)
        if raise_on_cross_case:
            raise CrossInvestigationBoundaryError(err_msg)
        return None, False, err_msg

    # Diagnostic weight
    try:
        w = float(diagnostic_weight)
        if w < 0.1:
            w = 0.1
        elif w > 2.0:
            w = 2.0
    except (ValueError, TypeError):
        w = 1.0

    # Validation state determination
    if analyst_validated is None:
        effective_validated = not is_ai_suggested
    else:
        effective_validated = bool(analyst_validated)

    # Upsert logic
    eval_rec = (
        session.query(EvidenceHypothesisEvaluation)
        .filter_by(hypothesis_id=hypothesis_id, evidence_id=clean_ev_id)
        .first()
    )

    try:
        if eval_rec:
            eval_rec.assessment = norm_assessment
            eval_rec.diagnostic_weight = w
            eval_rec.analyst_note = analyst_note
            eval_rec.is_ai_suggested = is_ai_suggested
            eval_rec.analyst_validated = effective_validated
        else:
            eval_rec = EvidenceHypothesisEvaluation(
                hypothesis_id=hypothesis_id,
                evidence_id=clean_ev_id,
                assessment=norm_assessment,
                diagnostic_weight=w,
                analyst_note=analyst_note,
                is_ai_suggested=is_ai_suggested,
                analyst_validated=effective_validated,
            )
            session.add(eval_rec)
        session.commit()
        session.refresh(eval_rec)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to set evaluation for H#{hypothesis_id} / {clean_ev_id}: {e}")
        return None, False, f"Database transaction failed: {e}"

    logger.info(
        f"Set ACH evaluation for H#{hypothesis_id} and {clean_ev_id}: {norm_assessment} "
        f"(weight={w}, validated={effective_validated})."
    )
    return eval_rec, True, f"Evaluation recorded: {clean_ev_id} is {norm_assessment} with Hypothesis #{hypothesis_id}."


def delete_evaluation(
    session: Session,
    investigation_id: int,
    hypothesis_id: int,
    evidence_id: str,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[bool, str]:
    """
    Delete an evaluation cell, preserving the underlying Evidence record.
    """
    refusal = _actor_check(user, investigation_id, "delete an evaluation", system_context)
    if refusal:
        return False, refusal
    clean_ev_id = evidence_id.strip() if evidence_id else ""
    eval_rec = (
        session.query(EvidenceHypothesisEvaluation)
        .join(Hypothesis)
        .filter(
            Hypothesis.investigation_id == investigation_id,
            EvidenceHypothesisEvaluation.hypothesis_id == hypothesis_id,
            EvidenceHypothesisEvaluation.evidence_id == clean_ev_id,
        )
        .first()
    )
    if not eval_rec:
        return False, f"Evaluation for H#{hypothesis_id} and {clean_ev_id} not found."

    try:
        session.delete(eval_rec)
        session.commit()
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to delete evaluation H#{hypothesis_id} / {clean_ev_id}: {e}")
        return False, f"Database transaction failed: {e}"

    logger.info(f"Deleted evaluation H#{hypothesis_id} / {clean_ev_id}; evidence record preserved.")
    return True, f"Evaluation removed (evidence {clean_ev_id} preserved)."


def validate_evaluation(
    session: Session,
    investigation_id: int,
    evaluation_id: int,
    approve: bool = True,
    user: Optional[Any] = None,
    *,
    system_context: bool = False,
) -> Tuple[Optional[EvidenceHypothesisEvaluation], bool, str]:
    """
    Analyst validates or revokes approval for an AI-suggested evaluation.
    """
    refusal = _actor_check(user, investigation_id, "validate an evaluation", system_context)
    if refusal:
        return None, False, refusal
    eval_rec = (
        session.query(EvidenceHypothesisEvaluation)
        .join(Hypothesis)
        .filter(
            Hypothesis.investigation_id == investigation_id,
            EvidenceHypothesisEvaluation.id == evaluation_id,
        )
        .first()
    )
    if not eval_rec:
        return None, False, f"Evaluation #{evaluation_id} not found in Investigation #{investigation_id}."

    try:
        eval_rec.analyst_validated = approve
        session.commit()
        session.refresh(eval_rec)
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to update validation on evaluation #{evaluation_id}: {e}")
        return None, False, f"Database transaction failed: {e}"

    status_str = "VALIDATED" if approve else "REVOKED / UNVALIDATED"
    logger.info(f"Analyst set evaluation #{evaluation_id} to {status_str}.")
    return eval_rec, True, f"Evaluation #{evaluation_id} marked as {status_str}."




