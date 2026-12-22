"""
Idle session timeout and per-source (client address) login throttling.

Uses the injectable clock (no sleeping), synthetic users and a temporary data directory.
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

SECRET = "idle-ip-test-signing-key-000000000000000000"
PW = "idle-ip-passphrase-test-only-1!"


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture(scope="module")
def pw_hash():
    return hash_password(PW)


@pytest.fixture
def make(tmp_path, monkeypatch, pw_hash):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    users = [User(username=f"u{i}", role=Role.ANALYST, password_hash=pw_hash) for i in range(6)]

    def _make(**kw):
        clock = Clock()
        svc = AuthService(provider=LocalConfigAuthProvider(users_override=users), secret_key=SECRET,
                          session_lifetime_minutes=600, max_failed_attempts=3, lockout_minutes=2, **kw)
        svc._clock = clock
        return svc, clock, users

    return _make


# ----------------------------------------------------------------------------- idle timeout

def test_active_session_survives_beyond_idle_timeout_when_used(make):
    svc, clock, users = make(idle_timeout_minutes=10)
    tok = svc.create_session(users[0]).token
    for _ in range(5):  # 5 x 8 minutes = 40 minutes total, never idle > 10
        clock.t += 8 * 60
        assert svc.validate_session(tok)[0] is True


def test_idle_session_is_rejected_and_stays_revoked(make):
    svc, clock, users = make(idle_timeout_minutes=10)
    tok = svc.create_session(users[0]).token
    assert svc.validate_session(tok)[0]
    clock.t += 11 * 60
    ok, sess, err = svc.validate_session(tok)
    assert ok is False and sess is None and "inactivity" in err.lower()
    # Not resurrectable by simply coming back: the revocation is persisted.
    clock.t += 1
    ok2, _, err2 = svc.validate_session(tok)
    assert ok2 is False and "revoked" in err2.lower()
    # ... including in a fresh process sharing the registry.
    other, _, _ = make(idle_timeout_minutes=10)
    assert other.validate_session(tok)[0] is False


def test_idle_timeout_disabled_by_default_value_zero(make):
    svc, clock, users = make(idle_timeout_minutes=0)
    tok = svc.create_session(users[0]).token
    clock.t += 5 * 3600
    assert svc.validate_session(tok)[0] is True


def test_idle_expiry_is_audited_without_the_token(make, tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    import app.database.session as sess_mod
    from app.core import audit
    from app.database.models import Base
    from app.database.session import ensure_audit_triggers

    eng = create_engine(f"sqlite:///{tmp_path / 'a.db'}")
    Base.metadata.create_all(eng)
    ensure_audit_triggers(eng)
    monkeypatch.setattr(sess_mod, "engine", eng)
    svc, clock, users = make(idle_timeout_minutes=5)
    tok = svc.create_session(users[1]).token
    svc.validate_session(tok)
    clock.t += 6 * 60
    svc.validate_session(tok)
    rows = [e for e in audit.events(eng) if e["action"] == "auth.session_idle_expired"]
    assert len(rows) == 1 and rows[0]["actor"] == "u1" and tok not in repr(rows)
    eng.dispose()


# ----------------------------------------------------------------------------- per-source throttle

def test_one_address_spraying_many_usernames_gets_locked_out(make):
    svc, clock, users = make(ip_max_failed_attempts=5)
    for i in range(5):  # one failure each on five DIFFERENT accounts: no per-user lockout would ever trigger
        r = svc.login(f"u{i}", "wrong-password", client_ip="203.0.113.7")
        assert not r.success
    assert svc.login("u5", PW, client_ip="203.0.113.7").is_locked_out, "even a correct login is refused while the address is locked"
    # A different address is unaffected.
    assert svc.login("u5", PW, client_ip="203.0.113.8").success


def test_ip_lockout_expires(make):
    svc, clock, users = make(ip_max_failed_attempts=3)
    for i in range(3):
        svc.login(f"u{i}", "wrong", client_ip="198.51.100.1")
    assert svc.login("u4", PW, client_ip="198.51.100.1").is_locked_out
    clock.t += 3 * 60  # lockout is 2 minutes
    assert svc.login("u4", PW, client_ip="198.51.100.1").success


def test_success_does_not_reset_the_address_counter(make):
    svc, clock, users = make(ip_max_failed_attempts=4)
    ip = "192.0.2.9"
    svc.login("u0", "wrong", client_ip=ip)
    svc.login("u1", "wrong", client_ip=ip)
    assert svc.login("u2", PW, client_ip=ip).success  # attacker's own valid account
    svc.login("u3", "wrong", client_ip=ip)
    svc.login("u4", "wrong", client_ip=ip)
    assert svc.login("u5", PW, client_ip=ip).is_locked_out


def test_throttle_inactive_without_client_ip_or_when_disabled(make):
    svc, clock, users = make(ip_max_failed_attempts=2)
    for i in range(5):
        svc.login(f"u{i}", "wrong")  # no client_ip supplied (Streamlit path): per-username rules only
    assert svc.login("u5", PW).success
    off, _, _ = make(ip_max_failed_attempts=0)
    for i in range(5):
        off.login(f"u{i}", "wrong", client_ip="203.0.113.50")
    assert off.login("u5", PW, client_ip="203.0.113.50").success


def test_ip_lockout_message_is_uniform_and_has_no_account_information(make):
    svc, clock, users = make(ip_max_failed_attempts=2)
    svc.login("u0", "wrong", client_ip="203.0.113.60")
    last = svc.login("no-such-user", "wrong", client_ip="203.0.113.60")
    assert last.is_locked_out
    assert "u0" not in (last.error_message or "") and "no-such-user" not in (last.error_message or "")


def test_locked_attempt_audit_is_rate_limited(make, tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    import app.database.session as sess_mod
    from app.core import audit
    from app.database.models import Base
    from app.database.session import ensure_audit_triggers

    eng = create_engine(f"sqlite:///{tmp_path / 'b.db'}")
    Base.metadata.create_all(eng)
    ensure_audit_triggers(eng)
    monkeypatch.setattr(sess_mod, "engine", eng)
    svc, clock, users = make(ip_max_failed_attempts=2)
    for _ in range(2):
        svc.login("u0", "wrong", client_ip="203.0.113.70")
    for _ in range(200):  # a flood while locked must not write 200 rows
        svc.login("u0", "wrong", client_ip="203.0.113.70")
    n = len([e for e in audit.events(eng, limit=1000) if e["outcome"] == "ip_locked"])
    assert n == 1, n
    assert audit.verify(eng)["ok"]
    eng.dispose()


# ----------------------------------------------------------------------------- API wiring

def test_api_login_uses_the_socket_address_not_a_spoofable_header(make):
    svc, clock, users = make(ip_max_failed_attempts=3)
    api_app.dependency_overrides[get_api_auth_service] = lambda: svc
    try:
        c = TestClient(api_app)
        # Rotating X-Forwarded-For must NOT give the attacker a fresh bucket.
        for i in range(3):
            r = c.post("/api/auth/login", json={"username": f"u{i}", "password": "wrong"},
                       headers={"X-Forwarded-For": f"10.9.9.{i}"})
        r = c.post("/api/auth/login", json={"username": "u5", "password": PW}, headers={"X-Forwarded-For": "10.1.2.3"})
        assert r.status_code == 429 and "Retry-After" in r.headers
    finally:
        api_app.dependency_overrides.pop(get_api_auth_service, None)


def test_settings_defaults_are_secure():
    assert settings.AUTH_IDLE_TIMEOUT_MINUTES > 0
    assert settings.AUTH_IP_MAX_FAILED_ATTEMPTS > 0
