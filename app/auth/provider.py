"""
Authentication Provider Abstraction Layer.
Provides a unified interface for credential verification and user discovery.
Supports Local Configuration authentication (current local/on-prem deployment)
and prepares for Azure Entra ID / App Service Easy Auth integration.
"""

from abc import ABC, abstractmethod
import base64
import json
import os
import threading
from typing import Any, Dict, List, Mapping, Optional, Tuple

from app.auth.models import Role, User
from app.auth.password import verify_password
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("auth.provider")

# Well-formed scrypt hash of a random value; verified against for unknown users so that
# response timing does not reveal whether a username exists.
_DUMMY_PASSWORD_HASH = (
    "scrypt$16384$8$1$00000000000000000000000000000000$"
    "0000000000000000000000000000000000000000000000000000000000000000"
)


class BaseAuthProvider(ABC):
    """Abstract base class for all authentication providers."""

    @abstractmethod
    def authenticate(self, username: str, password: str) -> Tuple[bool, Optional[User], Optional[str]]:
        """
        Authenticate a user against credentials.
        Returns: (success: bool, user: Optional[User], error_message: Optional[str])
        """
        pass

    @abstractmethod
    def get_user(self, username: str) -> Optional[User]:
        """Retrieve a user account by username."""
        pass

    @abstractmethod
    def list_users(self) -> List[User]:
        """List all authorized accounts."""
        pass


class LocalConfigAuthProvider(BaseAuthProvider):
    """
    Local Configuration Authentication Provider.
    Loads authorized administrator and analyst accounts from secure environment variables
    or structured configuration abstractions.
    Never stores plaintext credentials.
    """

    def __init__(self, users_override: Optional[List[User]] = None):
        self._users: Dict[str, User] = {}
        if users_override is not None:
            for u in users_override:
                self._users[u.username.lower().strip()] = u
        else:
            self.reload_from_environment()

    def reload_from_environment(self) -> None:
        """Load configured authorized accounts from environment variables and settings."""
        self._users.clear()

        # 1. Check for structured AUTH_USERS_JSON configuration
        users_json = (getattr(settings, "AUTH_USERS_JSON", "") or os.getenv("AUTH_USERS_JSON", "")).strip()
        if users_json:
            try:
                parsed = json.loads(users_json)
                if isinstance(parsed, list):
                    for item in parsed:
                        role_val = Role.ADMIN if str(item.get("role", "")).upper() == "ADMIN" else Role.ANALYST
                        u = User(
                            username=item["username"],
                            role=role_val,
                            password_hash=item["password_hash"],
                            display_name=item.get("display_name"),
                            is_active=item.get("is_active", True),
                            authorized_investigation_ids=item.get("authorized_investigation_ids"),
                        )
                        self._users[u.username.lower().strip()] = u
            except Exception as e:
                logger.error(f"Failed to parse AUTH_USERS_JSON: {e}")

        # 2. Check dedicated variables for Owner/Admin account
        admin_user = (getattr(settings, "AUTH_ADMIN_USERNAME", "") or os.getenv("AUTH_ADMIN_USERNAME", "admin")).strip()
        admin_hash = (getattr(settings, "AUTH_ADMIN_PASSWORD_HASH", "") or os.getenv("AUTH_ADMIN_PASSWORD_HASH", "")).strip()
        admin_display = (getattr(settings, "AUTH_ADMIN_DISPLAY_NAME", None) or os.getenv("AUTH_ADMIN_DISPLAY_NAME", "Platform Administrator")).strip()
        if admin_hash:
            self._users[admin_user.lower()] = User(
                username=admin_user,
                role=Role.ADMIN,
                password_hash=admin_hash,
                display_name=admin_display,
                is_active=True,
                authorized_investigation_ids=None,  # Administrator has access to all investigations
            )

        # 3. Check dedicated variables for authorized Analyst accounts (colleagues)
        for i in range(1, 4):
            an_user = (getattr(settings, f"AUTH_ANALYST{i}_USERNAME", "") or os.getenv(f"AUTH_ANALYST{i}_USERNAME", f"analyst{i}")).strip()
            an_hash = (getattr(settings, f"AUTH_ANALYST{i}_PASSWORD_HASH", "") or os.getenv(f"AUTH_ANALYST{i}_PASSWORD_HASH", "")).strip()
            if an_hash:
                inv_ids_str = (getattr(settings, f"AUTH_ANALYST{i}_INVESTIGATIONS", "") or os.getenv(f"AUTH_ANALYST{i}_INVESTIGATIONS", "")).strip()
                inv_ids = [int(x.strip()) for x in inv_ids_str.split(",") if x.strip().isdigit()] if inv_ids_str else None
                an_display = (getattr(settings, f"AUTH_ANALYST{i}_DISPLAY_NAME", None) or os.getenv(f"AUTH_ANALYST{i}_DISPLAY_NAME", f"OSINT Analyst {i}")).strip()
                self._users[an_user.lower()] = User(
                    username=an_user,
                    role=Role.ANALYST,
                    password_hash=an_hash,
                    display_name=an_display,
                    is_active=True,
                    authorized_investigation_ids=inv_ids,
                )

        logger.info(f"LocalConfigAuthProvider initialized with {len(self._users)} authorized user(s).")

    def get_user(self, username: str) -> Optional[User]:
        if not username:
            return None
        return self._users.get(username.lower().strip())

    def list_users(self) -> List[User]:
        return list(self._users.values())

    def authenticate(self, username: str, password: str) -> Tuple[bool, Optional[User], Optional[str]]:
        if not username or not password:
            return False, None, "Invalid username or password."

        user = self.get_user(username)
        if not user:
            # Perform dummy hash verification to prevent timing attack enumeration
            verify_password(password, _DUMMY_PASSWORD_HASH)
            return False, None, "Invalid username or password."

        # Verify the password before revealing account state, so that the "disabled" message
        # cannot be used to enumerate accounts without knowing their credential.
        if not verify_password(password, user.password_hash):
            return False, None, "Invalid username or password."

        if not user.is_active:
            return False, None, "Account is disabled."

        return True, user, None


class AzureEntraIdAuthProvider(BaseAuthProvider):
    """
    Azure Entra ID / App Service Easy Auth Provider Abstraction (dormant; not wired by default).
    Extracts authenticated user identity from Azure App Service injected headers:
      - X-MS-CLIENT-PRINCIPAL       (base64 JSON principal with claims; preferred)
      - X-MS-CLIENT-PRINCIPAL-NAME
      - X-MS-CLIENT-PRINCIPAL-ID
      - X-MS-CLIENT-PRINCIPAL-ROLES (comma-separated role claims, when injected by a trusted proxy)
    Maps Entra ID app-role claims to platform roles.

    Security model (fail closed):
      * Password login is NOT supported: ``authenticate()`` always fails. Interactive sign-in is
        performed by the Easy Auth gateway (OAuth2/OIDC), never by this application.
      * Header-based identity is only trusted when ``easy_auth_enabled=True`` is passed explicitly.
        Those headers are trivially spoofable unless the app is reachable *only* through
        App Service Easy Auth, which strips client-supplied ``X-MS-CLIENT-PRINCIPAL*`` headers.
      * ADMIN is granted only when a role claim matches ``admin_roles``; usernames are never
        inspected for role decisions.
      * ``get_user()`` only returns principals previously established through trusted headers.
    """

    _ROLE_CLAIM_TYPES = {
        "roles",
        "role",
        "http://schemas.microsoft.com/ws/2008/06/identity/claims/role",
    }

    def __init__(self, admin_roles: Optional[List[str]] = None, easy_auth_enabled: bool = False):
        self.admin_roles = [r.strip().lower() for r in (admin_roles or ["odin-admins", "platform-admin"]) if r.strip()]
        self.easy_auth_enabled = bool(easy_auth_enabled)
        self._principals: Dict[str, User] = {}
        self._lock = threading.Lock()
        logger.info(
            "AzureEntraIdAuthProvider initialized "
            f"(Easy Auth header trust {'ENABLED' if self.easy_auth_enabled else 'disabled'})."
        )

    def authenticate(self, username: str, password: str) -> Tuple[bool, Optional[User], Optional[str]]:
        # Fail closed: Entra ID credentials are never verified by this application.
        return False, None, (
            "Password sign-in is not supported for Azure Entra ID accounts; "
            "authenticate through the organization's Easy Auth gateway."
        )

    @staticmethod
    def _decode_principal_claims(encoded: str) -> List[Dict[str, Any]]:
        try:
            padded = encoded + "=" * ((4 - len(encoded) % 4) % 4)
            data = json.loads(base64.b64decode(padded.encode("utf-8")).decode("utf-8"))
        except Exception:
            return []
        claims = data.get("claims") if isinstance(data, dict) else None
        return [c for c in claims if isinstance(c, dict)] if isinstance(claims, list) else []

    def authenticate_from_headers(self, headers: Mapping[str, str]) -> Tuple[bool, Optional[User], Optional[str]]:
        """Extract identity from Azure App Service Easy Auth headers (only when explicitly enabled)."""
        if not self.easy_auth_enabled:
            return False, None, "Azure Easy Auth header authentication is not enabled."

        normalized = {str(k).lower(): str(v) for k, v in (headers or {}).items() if v is not None}
        principal_name = normalized.get("x-ms-client-principal-name", "").strip()
        if not principal_name:
            return False, None, "No Azure client principal header detected."

        roles: List[str] = [
            r.strip().lower() for r in normalized.get("x-ms-client-principal-roles", "").split(",") if r.strip()
        ]
        encoded_principal = normalized.get("x-ms-client-principal", "").strip()
        if encoded_principal:
            for claim in self._decode_principal_claims(encoded_principal):
                if str(claim.get("typ", "")).lower() in self._ROLE_CLAIM_TYPES and claim.get("val"):
                    roles.append(str(claim["val"]).strip().lower())

        role = Role.ADMIN if any(r in self.admin_roles for r in roles) else Role.ANALYST

        user = User(
            username=principal_name,
            role=role,
            password_hash="!azure-managed-identity",  # never a valid local hash
            display_name=principal_name,
            is_active=True,
            authorized_investigation_ids=None,
        )
        with self._lock:
            self._principals[principal_name.lower()] = user
        return True, user, None

    def get_user(self, username: str) -> Optional[User]:
        if not username:
            return None
        with self._lock:
            return self._principals.get(username.strip().lower())

    def list_users(self) -> List[User]:
        with self._lock:
            return list(self._principals.values())
