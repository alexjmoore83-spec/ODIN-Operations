"""Community edition: open access (no login) by default, with the local user acting as the workstation owner."""

from app.auth.local import LOCAL_USERNAME, local_workstation_user
from app.auth.models import Role
from app.auth.password import verify_password
from app.auth.rbac import can_access_investigation, can_export_case_bundles, can_validate_findings, is_admin
from app.core.config import Settings


def test_shipped_default_is_open_access(monkeypatch):
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    assert Settings(_env_file=None).AUTH_ENABLED is False


def test_local_user_has_full_rights_for_the_whole_workstation():
    u = local_workstation_user()
    assert u.username == LOCAL_USERNAME and u.role == Role.ADMIN and u.is_active
    assert is_admin(u) and can_validate_findings(u) and can_export_case_bundles(u)
    assert can_access_investigation(u, 1) and can_access_investigation(u, 999)


def test_local_user_can_never_be_used_to_sign_in():
    u = local_workstation_user()
    for guess in ("", "!", "local_analyst", "admin", "password"):
        assert not verify_password(guess, u.password_hash)
