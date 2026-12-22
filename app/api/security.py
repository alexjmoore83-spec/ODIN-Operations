"""
REST API authentication & error-hygiene helpers.

The API reuses the platform session system (``AuthService``): clients obtain a signed session
token from ``POST /api/auth/login`` and send it as ``Authorization: Bearer <token>``. Tokens are
the same tokens the Streamlit workstation issues, so revocation (logout) in either surface is
honoured by both, provided they share ``AUTH_SECRET_KEY`` and ``DATA_DIR``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.models import Role, User, UserSession
from app.auth.service import AuthConfigurationError, AuthService, is_production_environment
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("api.security")

_bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Platform session token from POST /api/auth/login, sent as 'Authorization: Bearer <token>'.",
)

INVALID_TOKEN_DETAIL = "Invalid, expired or revoked session token."
MISSING_TOKEN_DETAIL = "Not authenticated. Send 'Authorization: Bearer <token>' obtained from POST /api/auth/login."

# Synthetic operator used ONLY when API_REQUIRE_AUTH=false outside production (isolated local dev).
# The password hash is deliberately not a valid hash format, so it can never be used to log in.
LOCAL_DEV_API_USER = User(
    username="local-dev-unauthenticated",
    role=Role.ADMIN,
    password_hash="!unauthenticated-local-development",
    display_name="Local development (API auth disabled)",
    is_active=True,
    authorized_investigation_ids=None,
)


@dataclass(frozen=True)
class ApiPrincipal:
    user: User
    session: UserSession
    token: str


def get_api_auth_service() -> AuthService:
    """
    Return the shared AuthService singleton (the same instance/factory the Streamlit app uses).
    Override via ``api_app.dependency_overrides[get_api_auth_service]`` in tests.
    """
    from app.auth.streamlit_auth import get_auth_service

    return get_auth_service()


def api_auth_required() -> bool:
    """Authentication is mandatory unless explicitly disabled outside production (fail closed)."""
    if is_production_environment():
        return True
    return bool(getattr(settings, "API_REQUIRE_AUTH", True))


def validate_api_security_settings() -> None:
    """Startup guard: refuse insecure API configuration in production; warn in development."""
    require_auth = bool(getattr(settings, "API_REQUIRE_AUTH", True))
    if not require_auth:
        if is_production_environment():
            raise AuthConfigurationError(
                "API_REQUIRE_AUTH=false is not permitted in production. Remove the override so that "
                "every /api route requires a platform session bearer token."
            )
        logger.warning(
            "API_REQUIRE_AUTH=false: REST API routes accept unauthenticated requests with full "
            "(administrator-equivalent) access. Use only for isolated local development."
        )


def new_correlation_id() -> str:
    return uuid.uuid4().hex[:16]


def internal_error(context: str, exc: BaseException, status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR) -> HTTPException:
    """Log ``exc`` server-side and return a generic HTTPException carrying only a correlation id."""
    cid = new_correlation_id()
    logger.error(f"[{cid}] {context} failed: {type(exc).__name__}: {exc}", exc_info=exc)
    return HTTPException(
        status_code=status_code,
        detail=f"{context} failed due to an internal error. Correlation ID: {cid}",
        headers={"X-Correlation-ID": cid},
    )


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _authenticate_bearer(
    credentials: Optional[HTTPAuthorizationCredentials], auth_service: AuthService
) -> ApiPrincipal:
    if credentials is None or not (credentials.credentials or "").strip():
        raise _unauthorized(MISSING_TOKEN_DETAIL)
    token = credentials.credentials.strip()
    if len(token) > 4096:
        raise _unauthorized(INVALID_TOKEN_DETAIL)

    valid, session, _reason = auth_service.validate_session(token)
    if not valid or session is None:
        raise _unauthorized(INVALID_TOKEN_DETAIL)

    user = auth_service.provider.get_user(session.username)
    if user is None or not user.is_active:
        raise _unauthorized(INVALID_TOKEN_DETAIL)
    return ApiPrincipal(user=user, session=session, token=token)


def require_api_session(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    auth_service: AuthService = Depends(get_api_auth_service),
) -> ApiPrincipal:
    """Always requires a valid bearer token (used by logout)."""
    return _authenticate_bearer(credentials, auth_service)


def require_api_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    auth_service: AuthService = Depends(get_api_auth_service),
) -> User:
    """
    Resolve the authenticated, active platform user from ``Authorization: Bearer <token>``.
    When API auth is disabled (development only) and no token is sent, a synthetic local
    operator is returned. A token that *is* sent is always validated (never silently ignored).
    """
    if credentials is None and not api_auth_required():
        return LOCAL_DEV_API_USER
    return _authenticate_bearer(credentials, auth_service).user
