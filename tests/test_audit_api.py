"""
``GET /api/audit``: administrator-only, authenticated, verified, and free of credentials.
Uses the hermetic test database and synthetic in-process users.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.security import get_api_auth_service
from app.api_app import api_app
from app.auth.models import Role, User
from app.auth.password import hash_password
from app.auth.provider import LocalConfigAuthProvider
from app.auth.service import AuthService
from app.core.config import settings

SECRET = "audit-api-test-signing-key-0000000000000000"
PW = "audit-api-passphrase-test-only-1!"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    h = hash_password(PW)
    users = [
        User(username="aud_admin", role=Role.ADMIN, password_hash=h),
        User(username="aud_analyst", role=Role.ANALYST, password_hash=h, authorized_investigation_ids=[2]),
        User(username="aud_viewer", role=Role.VIEWER, password_hash=h) if hasattr(Role, "VIEWER") else
        User(username="aud_unscoped", role=Role.ANALYST, password_hash=h, authorized_investigation_ids=None),
    ]
    svc = AuthService(provider=LocalConfigAuthProvider(users_override=users), secret_key=SECRET, session_lifetime_minutes=60)
    api_app.dependency_overrides[get_api_auth_service] = lambda: svc
    try:
        yield {"svc": svc, "users": {u.username: u for u in users}}
    finally:
        api_app.dependency_overrides.pop(get_api_auth_service, None)


def _h(env, name):
    return {"Authorization": f"Bearer {env['svc'].create_session(env['users'][name]).token}"}


@pytest.fixture
def client():
    return TestClient(api_app)


def test_unauthenticated_request_is_rejected(env, client):
    assert client.get("/api/audit").status_code == 401


def test_analyst_is_forbidden_and_the_attempt_is_recorded(env, client):
    r = client.get("/api/audit", headers=_h(env, "aud_analyst"))
    assert r.status_code == 403
    assert "events" not in r.text
    admin = client.get("/api/audit?action=audit.view", headers=_h(env, "aud_admin"))
    assert admin.status_code == 200
    denied = [e for e in admin.json()["events"] if e["actor"] == "aud_analyst" and e["outcome"] == "denied"]
    assert denied, "the denied attempt must be visible to the administrator"


def test_admin_sees_verified_chain_without_credentials(env, client):
    # Generate some events, including a failed login with a recognisable password string.
    env["svc"].login("aud_admin", "definitely-not-the-password-123")
    ok = env["svc"].login("aud_admin", PW)
    assert ok.success
    r = client.get("/api/audit?limit=50", headers=_h(env, "aud_admin"))
    assert r.status_code == 200
    body = r.json()
    assert body["verification"]["ok"] is True and body["verification"]["count"] >= 2
    actions = {e["action"] for e in body["events"]}
    assert "auth.login" in actions
    blob = r.text
    assert PW not in blob and "definitely-not-the-password-123" not in blob
    assert ok.session.token not in blob
    assert "password_hash" not in blob and "scrypt$" not in blob


def test_limit_is_bounded(env, client):
    assert client.get("/api/audit?limit=0", headers=_h(env, "aud_admin")).status_code == 422
    assert client.get("/api/audit?limit=100000", headers=_h(env, "aud_admin")).status_code == 422
