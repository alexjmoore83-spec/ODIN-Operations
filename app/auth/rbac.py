"""
Role-Based Access Control (RBAC) Governance.
Enforces explicit capability boundaries between ADMIN and ANALYST roles.
"""

from typing import Optional
from app.auth.models import Role, User


def is_admin(user: Optional[User]) -> bool:
    """Check if the user has Administrator role and is active."""
    if not user or not getattr(user, "is_active", True):
        return False
    return user.role == Role.ADMIN


def is_analyst(user: Optional[User]) -> bool:
    """Check if the user has Analyst role (or Admin acting with analyst permissions) and is active."""
    if not user or not getattr(user, "is_active", True):
        return False
    return user.role in (Role.ADMIN, Role.ANALYST)


def can_manage_users(user: Optional[User]) -> bool:
    """Only Administrator can manage authorized users and identity configuration."""
    return is_admin(user)


def can_access_settings(user: Optional[User]) -> bool:
    """Only Administrator can modify platform settings and AI provider keys/routing."""
    return is_admin(user)


def can_validate_findings(user: Optional[User]) -> bool:
    """
    Only Administrator / Senior Operator can provide final human validation sign-off on findings.
    Analysts can create, edit, and submit findings for review, but cannot self-validate.
    Preserves the strict human validation boundary.
    """
    return is_admin(user)


def can_export_case_bundles(user: Optional[User]) -> bool:
    """Only Administrator can export and import portable .odin-case bundles."""
    return is_admin(user)


def can_access_investigation(user: Optional[User], investigation_id: int) -> bool:
    """
    Check if a user is authorized to view and interact with a specific investigation.
    Administrators have global visibility across all investigations.
    Analysts have access if explicitly authorized or if unscoped.
    """
    if not user:
        return False
    if is_admin(user):
        return True
    return user.can_access_investigation(investigation_id)


def can_manage_collection_and_watchlists(user: Optional[User]) -> bool:
    """Both Admin and authorized Analysts can configure and execute collections and watchlists."""
    return is_analyst(user)


def can_submit_finding(user: Optional[User]) -> bool:
    """Both Admin and Analysts can formulate, edit, and submit draft findings for review."""
    return is_analyst(user)
