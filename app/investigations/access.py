"""
Investigation-level access control enforced at the service boundary.

UI pages, the REST API and services must call these helpers instead of filtering
investigation lists ad hoc. Semantics:

* Authentication enabled (default): ``user=None`` has access to nothing.
* Administrators can access every investigation.
* Analysts can access the investigations listed in ``authorized_investigation_ids``
  (``None`` means the account is unscoped and may access all investigations).
* Authentication disabled (``AUTH_ENABLED=false``, isolated local development only):
  ``user=None`` is treated as a local operator with access to all investigations.
"""

from __future__ import annotations

from typing import Any, List, Optional, Set

from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.models import Investigation


class InvestigationAccessDenied(PermissionError):
    """Raised when a caller is not authorized for the requested investigation."""


def auth_enforced() -> bool:
    return bool(getattr(settings, "AUTH_ENABLED", True))


def _is_active(user: Any) -> bool:
    return bool(user is not None and getattr(user, "is_active", False))


def can_view_investigation(user: Any, investigation_id: Optional[int]) -> bool:
    """True when ``user`` may read/act on ``investigation_id``."""
    if investigation_id is None:
        return False
    if user is None:
        return not auth_enforced()
    if not _is_active(user):
        return False
    from app.auth.rbac import can_access_investigation

    try:
        return can_access_investigation(user, int(investigation_id))
    except (TypeError, ValueError):
        return False


def require_investigation_access(user: Any, investigation_id: Optional[int]) -> None:
    """Raise InvestigationAccessDenied unless ``user`` may access ``investigation_id``."""
    if not can_view_investigation(user, investigation_id):
        raise InvestigationAccessDenied(
            f"Access denied: you are not authorized for Investigation #{investigation_id}."
        )


def accessible_investigation_ids(session: Session, user: Any) -> Optional[Set[int]]:
    """
    Return the set of investigation IDs visible to ``user``; ``None`` means *all*.
    An empty set means no access.
    """
    if user is None:
        return None if not auth_enforced() else set()
    if not _is_active(user):
        return set()
    from app.auth.rbac import is_admin

    if is_admin(user):
        return None
    scoped = getattr(user, "authorized_investigation_ids", None)
    if scoped is None:
        return None
    return {int(i) for i in scoped}


def get_accessible_investigations(session: Session, user: Any) -> List[Investigation]:
    """Investigations the user may see, ordered by ID."""
    q = session.query(Investigation).order_by(Investigation.id.asc())
    allowed = accessible_investigation_ids(session, user)
    if allowed is None:
        return q.all()
    if not allowed:
        return []
    return q.filter(Investigation.id.in_(allowed)).all()


def authorize_case_action(
    user: Any,
    investigation_id: Optional[int],
    action: str,
    *,
    system_context: bool = False,
    require_admin: bool = False,
) -> Optional[str]:
    """
    Single, fail-closed authorization decision for a service-layer WRITE or privileged read.
    Returns a refusal message, or ``None`` when the action is permitted. Never raises.

    * ``system_context=True`` is the explicit, audit-logged internal path (scheduler, scripts, tests of
      business logic). It is never inferred from ``user=None``.
    * ``user=None`` is accepted only when authentication is disabled (isolated local development).
    * Otherwise the user must be active, hold an analyst/admin role (admin when ``require_admin``), and
      be authorized for ``investigation_id``. ``investigation_id=None`` denotes a GLOBAL (unscoped) item,
      which case-scoped analysts may read but not modify.
    * Messages never reveal whether the target exists.
    """
    from app.auth.rbac import can_submit_finding, is_admin
    from app.core import audit
    from app.core.logging import get_logger

    log = get_logger("investigations.access")
    actor = getattr(user, "username", None) or "anonymous"

    def _deny(reason: str, message: str) -> str:
        audit.record_default(
            "authz.denied", actor=actor, target=f"investigation:{investigation_id}", outcome="denied",
            details={"action": action, "reason": reason},
        )
        return message

    if system_context:
        log.info(f"AUDIT privileged system_context action={action!r} investigation={investigation_id}")
        return None
    if user is None:
        if auth_enforced():
            log.warning(f"AUDIT DENIED action={action!r} actor=anonymous investigation={investigation_id}: unauthenticated")
            return _deny("unauthenticated", f"Authentication required: sign in to {action}.")
        return None
    if not _is_active(user) or not can_submit_finding(user):
        log.warning(f"AUDIT DENIED action={action!r} actor={actor} investigation={investigation_id}: role/inactive")
        return _deny("role_or_inactive", f"Permission denied: an active analyst account is required to {action}.")
    if require_admin and not is_admin(user):
        log.warning(f"AUDIT DENIED action={action!r} actor={actor} investigation={investigation_id}: not admin")
        return _deny("not_admin", f"Permission denied: Administrator privileges required to {action}.")
    if investigation_id is None:
        if not is_admin(user) and getattr(user, "authorized_investigation_ids", None) is not None:
            log.warning(f"AUDIT DENIED action={action!r} actor={actor}: global item, scoped analyst")
            return _deny("global_item_scoped_analyst", "Access denied: global (unscoped) items are read-only for case-scoped analysts.")
        return None
    if not can_view_investigation(user, investigation_id):
        log.warning(f"AUDIT DENIED action={action!r} actor={actor} investigation={investigation_id}: no case access")
        return _deny("no_case_access", f"Access denied: you are not authorized for Investigation #{investigation_id}.")
    return None


def require_case_action(
    user: Any,
    investigation_id: Optional[int],
    action: str,
    *,
    system_context: bool = False,
    require_admin: bool = False,
) -> None:
    """Raise InvestigationAccessDenied (a PermissionError) unless ``authorize_case_action`` permits."""
    refusal = authorize_case_action(
        user, investigation_id, action, system_context=system_context, require_admin=require_admin
    )
    if refusal:
        raise InvestigationAccessDenied(refusal)

