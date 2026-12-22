"""
Authentication & Authorization Package.
Production-ready access control, session governance, and RBAC enforcement.
"""

from app.auth.models import Role, User, UserSession, AuthResult
from app.auth.password import hash_password, verify_password
from app.auth.provider import BaseAuthProvider, LocalConfigAuthProvider, AzureEntraIdAuthProvider
from app.auth.service import AuthService
from app.auth.rbac import (
    is_admin,
    is_analyst,
    can_manage_users,
    can_access_settings,
    can_validate_findings,
    can_export_case_bundles,
    can_access_investigation,
    can_manage_collection_and_watchlists,
    can_submit_finding,
)
from app.auth.streamlit_auth import (
    get_auth_service,
    get_current_session,
    get_current_user,
    require_authenticated_user,
    render_login_gate,
    render_user_sidebar_controls,
)

__all__ = [
    "Role",
    "User",
    "UserSession",
    "AuthResult",
    "hash_password",
    "verify_password",
    "BaseAuthProvider",
    "LocalConfigAuthProvider",
    "AzureEntraIdAuthProvider",
    "AuthService",
    "is_admin",
    "is_analyst",
    "can_manage_users",
    "can_access_settings",
    "can_validate_findings",
    "can_export_case_bundles",
    "can_access_investigation",
    "can_manage_collection_and_watchlists",
    "can_submit_finding",
    "get_auth_service",
    "get_current_session",
    "get_current_user",
    "require_authenticated_user",
    "render_login_gate",
    "render_user_sidebar_controls",
]
