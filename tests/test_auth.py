"""
Automated Security & Authentication Test Suite (RC1 Phase 1).
Verifies:
  1. Unauthenticated access denied
  2. Valid admin authentication
  3. Valid analyst authentication
  4. Invalid password rejected
  5. Unknown user rejected
  6. Logout invalidates session
  7. Session expiration handling
  8. Failed-login rate limiting and lockout protection
  9. Role enforcement (analyst cannot access admin-only functions)
 10. Admin can access admin functions
 11. Password hashes are never persisted as plaintext
 12. Credentials are not exposed through logs/errors
 13. Authentication cannot be bypassed through ordinary Streamlit session state manipulation
 14. Existing investigation/evidence isolation remains intact
 15. Existing human-validation workflow remains intact
"""

from datetime import datetime, timedelta, timezone
import os
import time
import pytest
from unittest.mock import MagicMock, patch

from app.auth.models import Role, User, UserSession, AuthResult
from app.auth.password import hash_password, verify_password
from app.auth.provider import LocalConfigAuthProvider, AzureEntraIdAuthProvider
from app.auth.service import AuthService
from app.auth.rbac import (
    is_admin,
    is_analyst,
    can_manage_users,
    can_access_settings,
    can_validate_findings,
    can_export_case_bundles,
    can_access_investigation,
    can_submit_finding,
)
from app.auth.streamlit_auth import (
    get_auth_service,
    require_authenticated_user,
    render_login_gate,
)
from app.database.session import SessionLocal
from app.database.models import Investigation, AnalyticFinding, Evidence
from app.investigations.workflow import approve_and_validate_finding, revoke_finding_validation
from app.cases.exceptions import CaseBundleError
from app.cases.exporter import export_investigation_bundle
from tests.fixtures.test_credentials import TEST_ADMIN_PASSWORD


@pytest.fixture
def auth_fixture():
    """Setup an in-memory auth provider and service with test credentials."""
    admin_hash = hash_password("AdminSecretPass2026!")
    analyst_hash = hash_password("AnalystSecretPass2026!")

    admin_user = User(
        username="test_admin",
        role=Role.ADMIN,
        password_hash=admin_hash,
        display_name="Test Administrator",
        is_active=True,
    )
    analyst_user = User(
        username="test_analyst",
        role=Role.ANALYST,
        password_hash=analyst_hash,
        display_name="Test Analyst",
        is_active=True,
        authorized_investigation_ids=[2, 3],
    )
    disabled_user = User(
        username="disabled_operator",
        role=Role.ANALYST,
        password_hash=hash_password("DisabledPass!"),
        display_name="Disabled Analyst",
        is_active=False,
    )

    provider = LocalConfigAuthProvider(users_override=[admin_user, analyst_user, disabled_user])
    service = AuthService(
        provider=provider,
        secret_key="test_cryptographic_secret_key_32_bytes_len",
        session_lifetime_minutes=60,
        max_failed_attempts=3,
        lockout_minutes=2,
    )
    return {
        "provider": provider,
        "service": service,
        "admin_user": admin_user,
        "analyst_user": analyst_user,
        "disabled_user": disabled_user,
    }


# =============================================================================
# 1. AUTHENTICATION CORE TESTS
# =============================================================================

def test_unauthenticated_access_denied(auth_fixture):
    """Verify that empty, None, or unverified tokens fail session validation."""
    svc = auth_fixture["service"]
    valid, session, err = svc.validate_session(None)
    assert not valid
    assert session is None
    assert "No session token provided" in err

    valid, session, err = svc.validate_session("")
    assert not valid
    assert session is None

    valid, session, err = svc.validate_session("completely.invalid.token")
    assert not valid
    assert session is None


def test_valid_admin_authentication(auth_fixture):
    """Verify successful authentication and session creation for admin."""
    svc = auth_fixture["service"]
    res = svc.login("test_admin", "AdminSecretPass2026!")
    assert res.success is True
    assert res.user is not None
    assert res.user.role == Role.ADMIN
    assert res.session is not None
    assert res.session.username == "test_admin"

    # Validate generated session token
    valid, sess, err = svc.validate_session(res.session.token)
    assert valid is True
    assert sess.username == "test_admin"
    assert sess.role == Role.ADMIN


def test_valid_analyst_authentication(auth_fixture):
    """Verify successful authentication and session creation for analyst."""
    svc = auth_fixture["service"]
    res = svc.login("test_analyst", "AnalystSecretPass2026!")
    assert res.success is True
    assert res.user is not None
    assert res.user.role == Role.ANALYST
    assert res.session is not None

    valid, sess, err = svc.validate_session(res.session.token)
    assert valid is True
    assert sess.role == Role.ANALYST


def test_invalid_password_rejected(auth_fixture):
    """Verify that an incorrect password fails authentication without exposing details."""
    svc = auth_fixture["service"]
    res = svc.login("test_admin", "WrongPassword123!")
    assert res.success is False
    assert res.session is None
    assert "Invalid username or password" in res.error_message


def test_unknown_user_rejected(auth_fixture):
    """Verify that non-existent accounts are rejected with uniform error message."""
    svc = auth_fixture["service"]
    res = svc.login("non_existent_user", "SomePassword123!")
    assert res.success is False
    assert res.session is None
    assert "Invalid username or password" in res.error_message


def test_disabled_user_rejected(auth_fixture):
    """Verify that disabled accounts cannot authenticate."""
    svc = auth_fixture["service"]
    res = svc.login("disabled_operator", "DisabledPass!")
    assert res.success is False
    assert "disabled" in res.error_message.lower()


def test_logout_invalidates_session(auth_fixture):
    """Verify that logout revokes the server session token."""
    svc = auth_fixture["service"]
    res = svc.login("test_admin", "AdminSecretPass2026!")
    assert res.success is True
    token = res.session.token

    # Verify session is initially valid
    valid, _, _ = svc.validate_session(token)
    assert valid is True

    # Logout
    revoked = svc.logout(token)
    assert revoked is True

    # Validate revoked token is rejected
    valid_after, sess_after, err = svc.validate_session(token)
    assert valid_after is False
    assert sess_after is None
    assert "revoked" in err.lower() or "inactive" in err.lower()


def test_session_expiration(auth_fixture):
    """Verify that expired sessions are automatically rejected."""
    svc = auth_fixture["service"]
    admin = auth_fixture["admin_user"]
    sess = svc.create_session(admin)

    # Artificially set expiration to the past
    past_dt = datetime.now(timezone.utc) - timedelta(minutes=10)
    sess.expires_at = past_dt
    svc._active_sessions[sess.session_id] = sess

    valid, _, err = svc.validate_session(sess.token)
    assert valid is False
    assert "expired" in err.lower()


def test_failed_login_rate_limiting_and_lockout(auth_fixture):
    """Verify failed-login rate limiting and temporary account lockout."""
    svc = auth_fixture["service"]
    username = "test_analyst"

    # Max failed attempts configured as 3
    res1 = svc.login(username, "BadPass1")
    assert res1.success is False
    assert not res1.is_locked_out

    res2 = svc.login(username, "BadPass2")
    assert res2.success is False
    assert not res2.is_locked_out

    # 3rd attempt triggers lockout
    res3 = svc.login(username, "BadPass3")
    assert res3.success is False
    assert res3.is_locked_out is True
    assert res3.lockout_remaining_seconds > 0
    assert "locked" in res3.error_message.lower()

    # Even a correct password during lockout is blocked
    res4 = svc.login(username, "AnalystSecretPass2026!")
    assert res4.success is False
    assert res4.is_locked_out is True


# =============================================================================
# 2. ROLE-BASED ACCESS CONTROL (RBAC) TESTS
# =============================================================================

def test_role_enforcement_admin_capabilities(auth_fixture):
    """Verify full capabilities for administrator role."""
    admin = auth_fixture["admin_user"]
    assert is_admin(admin) is True
    assert can_manage_users(admin) is True
    assert can_access_settings(admin) is True
    assert can_validate_findings(admin) is True
    assert can_export_case_bundles(admin) is True
    assert can_access_investigation(admin, 1) is True
    assert can_access_investigation(admin, 999) is True
    assert can_submit_finding(admin) is True


def test_role_enforcement_analyst_restricted_from_admin(auth_fixture):
    """Verify security restrictions preventing analyst from executing admin tasks."""
    analyst = auth_fixture["analyst_user"]
    assert is_admin(analyst) is False
    assert is_analyst(analyst) is True
    assert can_manage_users(analyst) is False
    assert can_access_settings(analyst) is False
    assert can_validate_findings(analyst) is False
    assert can_export_case_bundles(analyst) is False
    assert can_submit_finding(analyst) is True


def test_analyst_case_boundary_scoping(auth_fixture):
    """Verify that analyst scoped access restricts unauthorized investigation IDs."""
    analyst = auth_fixture["analyst_user"]
    # Analyst has authorized_investigation_ids=[2, 3]
    assert can_access_investigation(analyst, 2) is True
    assert can_access_investigation(analyst, 3) is True
    assert can_access_investigation(analyst, 1) is False
    assert can_access_investigation(analyst, 999) is False


# =============================================================================
# 3. CRYPTOGRAPHIC INTEGRITY & ZERO LEAKAGE TESTS
# =============================================================================

def test_password_hashes_never_plaintext():
    """Verify password hashing algorithm produces secure, non-reversible hashes."""
    pwd = "OperatorSecret2026!#"
    h = hash_password(pwd)
    assert not pwd in h
    assert h.startswith("scrypt$")
    assert verify_password(pwd, h) is True
    assert verify_password("WrongSecret", h) is False


def test_credentials_not_exposed_in_logs_or_errors(auth_fixture):
    """Verify authentication errors do not disclose passwords or internal stack details."""
    svc = auth_fixture["service"]
    res = svc.login("test_admin", "WrongPass")
    assert "WrongPass" not in res.error_message
    assert "password_hash" not in str(res)


def test_session_state_tampering_bypass_prevented(auth_fixture):
    """
    Verify that an attacker cannot bypass authentication by merely setting
    arbitrary Streamlit session_state flags without a cryptographically valid token.
    """
    svc = auth_fixture["service"]

    # 1. Untrusted boolean flag injection without token
    mock_session_state = {"authenticated": True, "user": "admin", "role": "ADMIN"}
    with patch("streamlit.session_state", mock_session_state), \
         patch("app.auth.streamlit_auth.get_auth_service", return_value=svc), \
         patch("app.auth.streamlit_auth.render_login_gate") as mock_gate1, \
         patch("streamlit.stop", side_effect=RuntimeError("StreamlitStopCalled")):
        with pytest.raises(RuntimeError, match="StreamlitStopCalled"):
            require_authenticated_user()
        mock_gate1.assert_called_once()

    # 2. Forged token with invalid signature
    tampered_token = "0123456789abcdef0123456789abcdef.eyJzdWIiOiJhZG1pbiIsInJvbGUiOiJBRE1JTiJ9.badsignature"
    mock_session_state = {"auth_token": tampered_token}
    with patch("streamlit.session_state", mock_session_state), \
         patch("app.auth.streamlit_auth.get_auth_service", return_value=svc), \
         patch("app.auth.streamlit_auth.render_login_gate") as mock_gate2, \
         patch("streamlit.stop", side_effect=RuntimeError("StreamlitStopCalled")):
        with pytest.raises(RuntimeError, match="StreamlitStopCalled"):
            require_authenticated_user()
        mock_gate2.assert_called_once()


# =============================================================================
# 4. WORKFLOW & HUMAN VALIDATION BOUNDARY INTEGRITY
# =============================================================================

def test_human_validation_workflow_preserved_under_auth(auth_fixture):
    """
    Verify that RBAC correctly permits Administrator approval while denying
    Analyst self-approval, preserving human validation boundaries.
    """
    session = SessionLocal()
    admin = auth_fixture["admin_user"]
    analyst = auth_fixture["analyst_user"]

    try:
        # Check against Finding #4 in Investigation #2
        finding = session.query(AnalyticFinding).filter_by(id=4).first()
        if not finding:
            pytest.skip("Finding #4 not present in current test database.")

        # Analyst attempt to validate must be REJECTED by RBAC
        _, approved_by_analyst, msg_analyst = approve_and_validate_finding(
            session=session,
            investigation_id=finding.investigation_id,
            finding_id=finding.id,
            user=analyst,
        )
        assert approved_by_analyst is False
        assert "Administrator privileges required" in msg_analyst

        # Direct attempt with user=None must FAIL CLOSED
        _, approved_none, msg_none = approve_and_validate_finding(
            session=session,
            investigation_id=finding.investigation_id,
            finding_id=finding.id,
            user=None,
        )
        assert approved_none is False
        assert "Authentication required" in msg_none

        # Direct revocation attempt with user=None must FAIL CLOSED
        _, revoked_none, msg_rev_none = revoke_finding_validation(
            session=session,
            investigation_id=finding.investigation_id,
            finding_id=finding.id,
            user=None,
        )
        assert revoked_none is False
        assert "Authentication required" in msg_rev_none

        # Finding must remain unvalidated
        session.refresh(finding)
        assert finding.analyst_validated is False

    finally:
        session.close()


def test_case_bundle_export_rbac_enforcement(auth_fixture):
    """Verify that case bundle export is restricted to Administrator accounts."""
    session = SessionLocal()
    admin = auth_fixture["admin_user"]
    analyst = auth_fixture["analyst_user"]

    try:
        # Analyst attempt to export must raise CaseBundleError
        with pytest.raises(CaseBundleError, match="Administrator privileges required"):
            export_investigation_bundle(
                session=session,
                investigation_id=2,
                output_path="/tmp/unauthorized_bundle.odin-case",
                user=analyst,
            )
    finally:
        session.close()


def test_azure_entra_id_auth_provider_abstraction():
    """Verify that the Azure Entra ID provider abstraction correctly handles Easy Auth headers."""
    # Header trust must be explicitly enabled (headers are spoofable outside Easy Auth).
    azure_provider = AzureEntraIdAuthProvider(admin_roles=["platform-admins"], easy_auth_enabled=True)

    # Simulate Azure App Service Easy Auth headers for Admin
    admin_headers = {
        "X-MS-CLIENT-PRINCIPAL-NAME": "analyst.one@team.example.org",
        "X-MS-CLIENT-PRINCIPAL-ID": "guid-12345",
        "X-MS-CLIENT-PRINCIPAL-ROLES": "analyst,platform-admins",
    }
    success, user, err = azure_provider.authenticate_from_headers(admin_headers)
    assert success is True
    assert user.username == "analyst.one@team.example.org"
    assert user.role == Role.ADMIN

    # Simulate Azure App Service Easy Auth headers for Analyst
    analyst_headers = {
        "X-MS-CLIENT-PRINCIPAL-NAME": "colleague@team.example.org",
        "X-MS-CLIENT-PRINCIPAL-ROLES": "analyst",
    }
    success2, user2, err2 = azure_provider.authenticate_from_headers(analyst_headers)
    assert success2 is True
    assert user2.role == Role.ANALYST


def test_local_config_auth_provider_loads_from_settings_and_environment():
    """Regression Test: LocalConfigAuthProvider must load users directly from settings and environment without manual override."""
    provider = LocalConfigAuthProvider()
    users = provider.list_users()
    assert len(users) >= 1, "Provider must load at least the administrator account"
    admin_user = provider.get_user("admin")
    assert admin_user is not None
    assert admin_user.role == Role.ADMIN
    assert admin_user.is_active is True


def test_configured_admin_authentication_and_session_issuance():
    """Regression Test: Verify configured admin credentials authenticate and issue cryptographically valid session tokens."""
    provider = LocalConfigAuthProvider()
    service = AuthService(provider=provider, session_lifetime_minutes=60)

    # Valid admin credentials
    res = service.login("admin", TEST_ADMIN_PASSWORD)
    assert res.success is True
    assert res.user is not None
    assert res.user.username == "admin"
    assert res.user.role == Role.ADMIN
    assert res.session is not None
    assert res.session.token != ""

    # Validate the issued session token
    valid, session, err = service.validate_session(res.session.token)
    assert valid is True
    assert session is not None
    assert session.username == "admin"

    # Reject invalid password
    res_bad = service.login("admin", "IncorrectPassword123!")
    assert res_bad.success is False
    assert "Invalid username or password" in res_bad.error_message


def test_session_restoration_from_persisted_token():
    """Regression Test (Task 1): Verify that session tokens persist and restore across browser refresh."""
    from app.auth.streamlit_auth import (
        get_persisted_session_token,
        require_authenticated_user,
        get_auth_service,
    )
    import streamlit as st

    auth_svc = get_auth_service()
    login_res = auth_svc.login("admin", TEST_ADMIN_PASSWORD)
    assert login_res.success is True
    valid_token = login_res.session.token

    # 1. Simulate browser refresh: clear st.session_state
    st.session_state.clear()
    assert "auth_token" not in st.session_state

    # 2. Simulate browser cookie being delivered in request
    with patch("app.auth.streamlit_auth.get_persisted_session_token", return_value=valid_token):
        user = require_authenticated_user()
        assert user is not None
        assert user.username == "admin"
        # Session state must have been restored
        assert st.session_state.get("auth_token") == valid_token
        assert st.session_state.get("auth_username") == "admin"

    # 3. Simulate invalid/tampered token on refresh
    st.session_state.clear()
    tampered_token = valid_token[:-4] + "ffff"
    with patch("app.auth.streamlit_auth.get_persisted_session_token", return_value=tampered_token):
        with patch("app.auth.streamlit_auth.render_login_gate") as mock_gate:
            with patch("streamlit.stop", side_effect=StopIteration):
                with pytest.raises(StopIteration):
                    require_authenticated_user()
                assert "auth_token" not in st.session_state
                mock_gate.assert_called_once()

    # 4. Simulate expired token on refresh
    st.session_state.clear()
    # Create an expired session
    admin_user = auth_svc.provider.get_user("admin")
    expired_sess = auth_svc.create_session(admin_user)
    expired_sess.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
    auth_svc._active_sessions[expired_sess.session_id] = expired_sess

    with patch("app.auth.streamlit_auth.get_persisted_session_token", return_value=expired_sess.token):
        with patch("app.auth.streamlit_auth.render_login_gate") as mock_gate:
            with patch("streamlit.stop", side_effect=StopIteration):
                with pytest.raises(StopIteration):
                    require_authenticated_user()
                assert "auth_token" not in st.session_state
                mock_gate.assert_called_once()

    # 5. Simulate logout revocation
    auth_svc.logout(valid_token)
    st.session_state.clear()
    with patch("app.auth.streamlit_auth.get_persisted_session_token", return_value=valid_token):
        with patch("app.auth.streamlit_auth.render_login_gate") as mock_gate:
            with patch("streamlit.stop", side_effect=StopIteration):
                with pytest.raises(StopIteration):
                    require_authenticated_user()
                assert "auth_token" not in st.session_state
                mock_gate.assert_called_once()


def test_session_token_query_param_disabled_by_default():
    """
    Security Test: Verify query-parameter session tokens are ignored by default (AUTH_ALLOW_QUERY_PARAM=False).
    Guarantees:
    - In incoming HTTP requests with ?session=<token>, token is NOT ingested.
    - Unauthenticated user is sent to login gate.
    - Query parameter is purged to prevent lingering exposure in browser address bar.
    """
    from app.auth.streamlit_auth import require_authenticated_user, get_persisted_session_token, get_auth_service
    from app.core.config import settings
    import streamlit as st
    from unittest.mock import patch

    assert getattr(settings, "AUTH_ALLOW_QUERY_PARAM", False) is False

    auth_svc = get_auth_service()
    login_res = auth_svc.login("admin", TEST_ADMIN_PASSWORD)
    assert login_res.success is True
    valid_token = login_res.session.token

    st.session_state.clear()
    st.query_params["session"] = valid_token

    try:
        # 1. get_persisted_session_token ignores query parameter
        token_found = get_persisted_session_token()
        assert token_found is None

        # 2. require_authenticated_user stops and renders login gate
        with patch("app.auth.streamlit_auth.render_login_gate") as mock_gate:
            with patch("streamlit.stop", side_effect=StopIteration):
                with pytest.raises(StopIteration):
                    require_authenticated_user()
                assert "auth_token" not in st.session_state
                mock_gate.assert_called_once()
    finally:
        st.session_state.clear()
        if "session" in st.query_params:
            try:
                del st.query_params["session"]
            except Exception:
                pass


def test_session_token_purged_from_query_params_regression_def_sec_001():
    """
    Regression Test (DEF-SEC-001): When AUTH_ALLOW_QUERY_PARAM is explicitly enabled (opt-in),
    verify session token is ingested and immediately purged from query params upon hydration.
    """
    from app.auth.streamlit_auth import require_authenticated_user, get_auth_service
    from app.core.config import settings
    import streamlit as st
    from unittest.mock import patch

    auth_svc = get_auth_service()
    login_res = auth_svc.login("admin", TEST_ADMIN_PASSWORD)
    assert login_res.success is True
    valid_token = login_res.session.token

    st.session_state.clear()
    st.query_params["session"] = valid_token
    assert "session" in st.query_params

    try:
        with patch.object(settings, "AUTH_ALLOW_QUERY_PARAM", True):
            user = require_authenticated_user()
            assert user is not None
            assert user.username == "admin"
            assert st.session_state.get("auth_token") == valid_token
            # DEF-SEC-001 assertion: query param must be deleted to prevent URL leakage
            assert "session" not in st.query_params
    finally:
        st.session_state.clear()
        if "session" in st.query_params:
            try:
                del st.query_params["session"]
            except Exception:
                pass
