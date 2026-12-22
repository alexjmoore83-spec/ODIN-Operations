"""
Streamlit Authentication and Session Gate Integration.
Enforces authentication boundaries before granting access to analytical views.
Guarantees that client-side session-state tampering cannot bypass authentication.
Preserves the approved visual layout and design language.
"""

import re
from typing import Optional
import streamlit as st

from app.auth.models import Role, User, UserSession
from app.auth.provider import LocalConfigAuthProvider
from app.auth.service import AuthService
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("auth.streamlit")

# Global singleton authentication service instance
_auth_service_instance: Optional[AuthService] = None

# Alphabet of tokens minted by AuthService.create_session: hex session id, URL-safe base64
# payload and hex HMAC joined by '.'. Anything else is never written into the cookie script.
_COOKIE_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-]{1,4096}")


def get_auth_service() -> AuthService:
    """Retrieve or initialize the global AuthService singleton."""
    global _auth_service_instance
    if _auth_service_instance is None:
        provider = LocalConfigAuthProvider()
        _auth_service_instance = AuthService(
            provider=provider,
            secret_key=getattr(settings, "AUTH_SECRET_KEY", None),
            session_lifetime_minutes=getattr(settings, "AUTH_SESSION_LIFETIME_MINUTES", 480),
            max_failed_attempts=getattr(settings, "AUTH_MAX_FAILED_ATTEMPTS", 5),
            lockout_minutes=getattr(settings, "AUTH_LOCKOUT_MINUTES", 15),
            idle_timeout_minutes=getattr(settings, "AUTH_IDLE_TIMEOUT_MINUTES", 0),
            ip_max_failed_attempts=getattr(settings, "AUTH_IP_MAX_FAILED_ATTEMPTS", 0),
        )
    elif isinstance(_auth_service_instance.provider, LocalConfigAuthProvider) and len(_auth_service_instance.provider._users) == 0:
        _auth_service_instance.provider.reload_from_environment()
    return _auth_service_instance


def get_persisted_session_token() -> Optional[str]:
    """
    Retrieve persisted session token from incoming browser cookies or opt-in query params.

    Security Architecture Note:
    - Primary persistence is via browser cookies (`odin_session`).
    - Query parameter fallback (`?session=...`) is DISABLED by default (`AUTH_ALLOW_QUERY_PARAM=False`).
      Passing session tokens via query parameters exposes tokens in web server access logs,
      reverse proxy logs, browser history, and HTTP Referer headers before client-side purge.
    - Note on client-side cookies: Browser cookies set via `document.cookie` cannot specify the `HttpOnly`
      flag, meaning client-side scripts have DOM access to the cookie. Server-side session integrity
      and fast revocation (via `AuthService` revocation registry) mitigate token theft risks.
    """
    # 1. Primary: Browser cookie sent in HTTP request
    try:
        if hasattr(st, "context") and hasattr(st.context, "cookies"):
            cookie_val = st.context.cookies.get("odin_session")
            if isinstance(cookie_val, str) and cookie_val.strip():
                return cookie_val.strip()
    except Exception:
        pass

    # 2. Secondary fallback: Query parameter (strictly opt-in via AUTH_ALLOW_QUERY_PARAM)
    # Disabled by default to protect against token leakage in server logs and browser history.
    if getattr(settings, "AUTH_ALLOW_QUERY_PARAM", False):
        try:
            q_val = st.query_params.get("session")
            if q_val and isinstance(q_val, str) and q_val.strip():
                return q_val.strip()
        except Exception:
            pass

    return None


def set_client_session_cookie(token: str, max_age_seconds: int = 28800) -> None:
    """Emit client JavaScript to write session cookie in browser."""
    safe_token = str(token or "").strip()
    if not _COOKIE_TOKEN_RE.fullmatch(safe_token):
        # Strict allowlist instead of stripping a few characters: a value outside the token
        # alphabet could break out of the JS string / <script> element, so it is never emitted.
        logger.warning("Refusing to write session cookie: token contains unexpected characters.")
        return
    js_code = f"""
    <script>
        (function() {{
            var isSecure = window.location.protocol === "https:";
            var secureFlag = isSecure ? "; Secure" : "";
            document.cookie = "odin_session={safe_token}; path=/; max-age={int(max_age_seconds)}; SameSite=Lax" + secureFlag;
        }})();
    </script>
    """
    st.html(js_code, unsafe_allow_javascript=True)


def clear_client_session_cookie() -> None:
    """Emit client JavaScript to clear session cookie in browser."""
    js_code = """
    <script>
        (function() {{
            var isSecure = window.location.protocol === "https:";
            var secureFlag = isSecure ? "; Secure" : "";
            document.cookie = "odin_session=; path=/; max-age=0; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax" + secureFlag;
        }})();
    </script>
    """
    st.html(js_code, unsafe_allow_javascript=True)
    if "session" in st.query_params:
        try:
            del st.query_params["session"]
        except Exception:
            pass


def get_current_session() -> Optional[UserSession]:
    """Retrieve validated server session from session state or persisted token."""
    token = st.session_state.get("auth_token") or get_persisted_session_token()
    if not token:
        return None
    auth_svc = get_auth_service()
    valid, session, _ = auth_svc.validate_session(token)
    if valid and session:
        if "auth_token" not in st.session_state:
            st.session_state["auth_token"] = session.token
            st.session_state["auth_username"] = session.username
            st.session_state["auth_role"] = session.role.value
        return session
    return None


def get_current_user() -> Optional[User]:
    """Retrieve currently authenticated user."""
    session = get_current_session()
    if not session:
        return None
    auth_svc = get_auth_service()
    return auth_svc.provider.get_user(session.username)


def _login_lockout_note(auth_svc: AuthService) -> str:
    """Truthful description of the failed-login protection implemented by AuthService."""
    attempts = getattr(auth_svc, "max_failed_attempts", None)
    lock_s = getattr(auth_svc, "lockout_duration_seconds", None)
    if attempts and lock_s:
        return (
            f"Failed sign-in attempts are rate-limited: {int(attempts)} failures trigger a temporary "
            f"{max(1, int(lock_s) // 60)}-minute lockout."
        )
    return "Failed sign-in attempts are rate-limited."


def render_login_gate() -> None:
    """
    Render the authentication portal (restrained neon login card).
    Halts further Streamlit execution until valid credentials are provided.
    """
    from app.ui.asset_loader import svg_data_uri
    from app.ui.components import clean_html, esc

    # DEF-SEC-001: Purge any unauthenticated or rejected session token query parameter from URL bar
    if "session" in st.query_params:
        try:
            del st.query_params["session"]
        except Exception:
            pass

    auth_svc = get_auth_service()
    env_label = f"{getattr(settings, 'APP_ENV', 'development')} · v{getattr(settings, 'APP_VERSION', '')}"

    st.markdown(
        clean_html(f"""
        <div role="banner" style="max-width: 460px; margin: 7vh auto 18px auto; text-align: center;">
            <img src="{svg_data_uri('emblem.svg')}" alt="ODIN Operations platform emblem"
                 style="width: 68px; height: 68px; margin-bottom: 14px; filter: drop-shadow(0 0 18px rgb(var(--cyan-rgb) / 0.35));">
            <div style="font-family: var(--font-mono); font-size: 0.66rem; font-weight: 700; letter-spacing: 0.22em; text-transform: uppercase; color: var(--accent-cyan);">
                ODIN Operations · OSINT Analytics Workstation
            </div>
            <div style="font-family: var(--font-display); font-size: 1.7rem; font-weight: 800; color: var(--text-primary); letter-spacing: 0.01em; margin: 6px 0 4px 0;">
                Sign in to continue
            </div>
            <div style="font-size: 0.82rem; color: var(--text-muted);">
                Access is limited to provisioned analyst and administrator accounts.
            </div>
        </div>
        """),
        unsafe_allow_html=True,
    )

    col_l, col_m, col_r = st.columns([1, 1.6, 1])
    with col_m:
        with st.container(border=True):
            st.markdown(
                clean_html(f"""
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;">
                    <span style="font-family: var(--font-mono); font-size: 0.68rem; font-weight: 700; letter-spacing: 0.16em; text-transform: uppercase; color: var(--text-secondary);">Operator authentication</span>
                    <span style="font-family: var(--font-mono); font-size: 0.64rem; color: var(--text-dim);">{esc(env_label)}</span>
                </div>
                """),
                unsafe_allow_html=True,
            )

            with st.form("auth_login_form", clear_on_submit=False):
                username_input = st.text_input(
                    "Operator Username",
                    placeholder="Enter authorized username",
                    key="login_username_input",
                )
                password_input = st.text_input(
                    "Access Credential",
                    type="password",
                    placeholder="Enter password",
                    key="login_password_input",
                )
                submit_btn = st.form_submit_button(
                    "Authenticate & Enter Workstation",
                    type="primary",
                    use_container_width=True,
                )

                if submit_btn:
                    if not username_input or not password_input:
                        st.error("Please enter both username and password.")
                    else:
                        result = auth_svc.login(username_input, password_input)
                        if result.success and result.session:
                            st.session_state["auth_token"] = result.session.token
                            st.session_state["auth_username"] = result.user.username
                            st.session_state["auth_role"] = result.user.role.value
                            st.session_state["auth_cookie_synced"] = False
                            logger.info(f"User '{result.user.username}' signed in successfully.")
                            st.rerun()
                        else:
                            st.error(result.error_message or "Authentication failed.")

            st.markdown(
                clean_html(f"""
                <div style="font-size: 0.72rem; color: var(--text-dim); text-align: center; margin-top: 12px; line-height: 1.5;">
                    <span aria-hidden="true">🔒</span> {esc(_login_lockout_note(auth_svc))}
                </div>
                """),
                unsafe_allow_html=True,
            )
        st.markdown(
            clean_html("""
            <div class="scope-badge" style="display: block; text-align: center; margin: 14px auto 0 auto; width: fit-content;">
                Public-source &amp; synthetic data only
            </div>
            """),
            unsafe_allow_html=True,
        )


def render_user_sidebar_controls(user: User) -> None:
    """
    Render authenticated identity badge and logout control in the sidebar.
    Preserves existing sidebar hierarchy and typography.
    """
    from app.ui.components import clean_html, esc, status_badge_html

    auth_svc = get_auth_service()
    is_admin_role = user.role == Role.ADMIN
    role_badge = status_badge_html("success" if is_admin_role else "info", user.role.value)
    scoped_ids = getattr(user, "authorized_investigation_ids", None)
    if is_admin_role or scoped_ids is None:
        scope_text = "All investigations"
    else:
        scope_text = f"{len(scoped_ids)} authorized investigation(s)"

    st.sidebar.markdown(
        clean_html(f"""
        <div style="background: var(--bg-elevated); border: 1px solid var(--border-subtle); padding: 8px 10px; border-radius: var(--radius-sm); margin-bottom: 10px; font-size: 0.74rem;">
            <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px;">
                <span style="font-weight: 700; color: var(--text-primary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">{esc(user.username)}</span>
                {role_badge}
            </div>
            <div style="color: var(--text-dim); font-size: 0.68rem; margin-top: 2px;">
                {esc(user.display_name or 'Authorized operator')} · {esc(scope_text)}
            </div>
        </div>
        """),
        unsafe_allow_html=True,
    )

    if st.sidebar.button("🔒 Sign Out", key="sb_btn_logout", use_container_width=True):
        token = st.session_state.get("auth_token") or get_persisted_session_token()
        if token:
            auth_svc.logout(token)
        clear_client_session_cookie()
        st.session_state.pop("auth_token", None)
        st.session_state.pop("auth_username", None)
        st.session_state.pop("auth_role", None)
        st.session_state.pop("auth_cookie_synced", None)
        st.session_state.pop("current_user", None)
        st.session_state.pop("main_nav_selection", None)
        st.session_state.pop("_last_synced_nav_param", None)
        if "nav" in st.query_params:
            try:
                del st.query_params["nav"]
            except Exception:
                pass
        if "inv" in st.query_params:
            try:
                del st.query_params["inv"]
            except Exception:
                pass
        st.rerun()


def require_authenticated_user() -> User:
    """
    Enforce authentication guard with browser refresh session persistence.
    If authenticated, returns the verified User object.
    If unauthenticated or session is invalid/expired/tampered, renders the login gate and calls st.stop().
    """
    auth_svc = get_auth_service()
    token = st.session_state.get("auth_token")

    # If no token in session_state, check for persisted browser token (cookie or query param)
    if not token:
        token = get_persisted_session_token()

    # If no token available from any source, user is unauthenticated
    if not token:
        render_login_gate()
        st.stop()

    # Cryptographically validate token against server registry
    valid, session, err = auth_svc.validate_session(token)
    if not valid or not session:
        # Clear untrusted or stale state
        st.session_state.pop("auth_token", None)
        st.session_state.pop("auth_username", None)
        st.session_state.pop("auth_role", None)
        st.session_state.pop("auth_cookie_synced", None)
        clear_client_session_cookie()
        if err:
            st.warning(err)
        render_login_gate()
        st.stop()

    user = auth_svc.provider.get_user(session.username)
    if not user or not user.is_active:
        st.session_state.pop("auth_token", None)
        st.session_state.pop("auth_cookie_synced", None)
        clear_client_session_cookie()
        st.error("Authorized account no longer accessible.")
        render_login_gate()
        st.stop()

    # Hydrate session state if this was restored on refresh
    if "auth_token" not in st.session_state or st.session_state["auth_token"] != session.token:
        st.session_state["auth_token"] = session.token
        st.session_state["auth_username"] = user.username
        st.session_state["auth_role"] = user.role.value
        st.session_state["auth_cookie_synced"] = True

    # DEF-SEC-001: Purge sensitive session token from URL query parameters immediately
    # to prevent leakage via browser address bar, history, logs, and HTTP Referer headers.
    # Note on architectural limitations: Client-side removal of query parameters prevents shoulder-surfing
    # and browser history leakage, but does NOT prevent initial transmission to web server access logs
    # or upstream reverse proxies during the initial HTTP GET request. Hence AUTH_ALLOW_QUERY_PARAM
    # is disabled by default.
    if "session" in st.query_params:
        try:
            del st.query_params["session"]
        except Exception:
            pass

    # Ensure browser cookie is in sync
    if not st.session_state.get("auth_cookie_synced"):
        set_client_session_cookie(session.token, auth_svc.session_lifetime_seconds)
        st.session_state["auth_cookie_synced"] = True

    return user
