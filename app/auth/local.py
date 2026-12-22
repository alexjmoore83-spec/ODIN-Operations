"""
Open-access identity for the community edition.

When ``AUTH_ENABLED=false`` there is no login page. The person at the workstation acts as its owner, with full rights
(validate findings, export case bundles, settings). Using a named identity instead of ``None`` keeps every action
attributed in the audit trail. The password hash is not a valid hash, so this account can never be used to sign in.
"""

from app.auth.models import Role, User

LOCAL_USERNAME = "local_analyst"


def local_workstation_user() -> User:
    return User(
        username=LOCAL_USERNAME,
        role=Role.ADMIN,
        password_hash="!",
        display_name="Local analyst (this computer)",
        is_active=True,
        authorized_investigation_ids=None,
    )
