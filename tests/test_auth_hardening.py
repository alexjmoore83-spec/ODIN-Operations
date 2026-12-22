"""
WS-A regression tests: session revocation persistence, sliding-window lockout, secret-key
policy, session validation invariants and fail-closed Azure Entra ID provider.
"""

import base64
import json
import os
import time

import pytest

import app.auth.service as service_module
from app.auth.models import Role, User
from app.auth.password import hash_password
from app.auth.provider import AzureEntraIdAuthProvider, LocalConfigAuthProvider
from app.auth.service import (
    REVOCATION_FILENAME,
    AuthConfigurationError,
    AuthService,
)
from app.core.config import settings

SECRET = "wsa-auth-hardening-test-signing-key-000000000000000"
USER_PW = "wsa-hardening-user-passphrase-1!"
DISABLED_PW = "wsa-hardening-disabled-passphrase-2!"


@pytest.fixture(scope="module")
def hashes():
    return {"user": hash_password(USER_PW), "disabled": hash_password(DISABLED_PW)}


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def provider(hashes):
    return LocalConfigAuthProvider(
        users_override=[
            User(username="op_user", role=Role.ANALYST, password_hash=hashes["user"]),
            User(username="op_admin", role=Role.ADMIN, password_hash=hashes["user"]),
            User(username="op_disabled", role=Role.ANALYST, password_hash=hashes["disabled"], is_active=False),
        ]
    )


def _service(provider, **kwargs):
    params = dict(provider=provider, secret_key=SECRET, session_lifetime_minutes=60, max_failed_attempts=3, lockout_minutes=2)
    params.update(kwargs)
    return AuthService(**params)


@pytest.fixture
def warnings_log(monkeypatch):
    records = []
    original = service_module.logger.warning

    def _record(msg, *args, **kwargs):
        records.append(str(msg))
        return original(msg, *args, **kwargs)

    monkeypatch.setattr(service_module.logger, "warning", _record)
    return records


def _bump_mtime(path):
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


# =============================================================================
# Revocation registry persistence
# =============================================================================

def test_revocation_persisted_atomically(data_dir, provider, monkeypatch):
    svc = _service(provider)
    token = svc.create_session(provider.get_user("op_user")).token

    replace_calls = []
    real_replace = os.replace

    def _tracking_replace(src, dst):
        replace_calls.append((str(src), str(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(service_module.os, "replace", _tracking_replace)
    assert svc.logout(token) is True

    reg = data_dir / REVOCATION_FILENAME
    assert replace_calls and replace_calls[-1][1] == str(reg)
    assert os.path.dirname(replace_calls[-1][0]) == str(data_dir)  # temp file in same directory
    data = json.loads(reg.read_text())
    assert token.split(".")[0] in data
    assert not [p for p in data_dir.iterdir() if p.name.endswith(".tmp")]


def test_failed_write_leaves_existing_registry_intact(data_dir, provider, monkeypatch, warnings_log):
    svc = _service(provider)
    t1 = svc.create_session(provider.get_user("op_user")).token
    svc.logout(t1)
    reg = data_dir / REVOCATION_FILENAME
    before = reg.read_text()

    def _failing_dump(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(service_module.json, "dump", _failing_dump)
    t2 = svc.create_session(provider.get_user("op_user")).token
    assert svc.logout(t2) is True
    assert reg.read_text() == before  # original untouched
    assert not [p for p in data_dir.iterdir() if p.name.endswith(".tmp")]
    assert any("Could not persist" in w for w in warnings_log)
    # Still revoked in this process.
    assert svc.validate_session(t2)[0] is False


def test_revocation_honoured_across_instances_sharing_data_dir(data_dir, provider):
    svc_a = _service(provider)
    svc_b = _service(provider)

    token = svc_a.create_session(provider.get_user("op_user")).token
    valid, session, _ = svc_b.validate_session(token)  # restored in B (e.g. another worker)
    assert valid and session.username == "op_user"

    svc_a.logout(token)
    valid, _, err = svc_b.validate_session(token)
    assert valid is False
    assert "revoked" in err.lower()

    # And the other direction, after B has already cached a registry signature.
    token2 = svc_b.create_session(provider.get_user("op_admin")).token
    assert svc_a.validate_session(token2)[0] is True
    svc_b.logout(token2)
    assert svc_a.validate_session(token2)[0] is False

    # A brand-new instance (process restart) loads both revocations.
    svc_c = _service(provider)
    assert svc_c.validate_session(token)[0] is False
    assert svc_c.validate_session(token2)[0] is False


def test_concurrent_writers_merge_instead_of_overwrite(data_dir, provider):
    svc_a = _service(provider)
    svc_b = _service(provider)  # loaded before A writes: stale in-memory view
    ta = svc_a.create_session(provider.get_user("op_user")).token
    tb = svc_b.create_session(provider.get_user("op_user")).token

    svc_a.logout(ta)
    svc_b.logout(tb)  # must merge A's entry rather than clobber it

    data = json.loads((data_dir / REVOCATION_FILENAME).read_text())
    assert ta.split(".")[0] in data and tb.split(".")[0] in data


def test_expired_entries_pruned_on_write(data_dir, provider):
    reg = data_dir / REVOCATION_FILENAME
    stale_sid, live_sid = "a" * 32, "b" * 32
    reg.write_text(json.dumps({stale_sid: time.time() - 10, live_sid: time.time() + 3600}))

    svc = _service(provider)
    token = svc.create_session(provider.get_user("op_user")).token
    svc.logout(token)

    data = json.loads(reg.read_text())
    assert stale_sid not in data
    assert live_sid in data
    assert token.split(".")[0] in data


def test_corrupt_registry_fails_safe(data_dir, provider, warnings_log):
    reg = data_dir / REVOCATION_FILENAME
    reg.write_text("{this is not json")

    svc = _service(provider)  # must not crash
    assert any("corrupt" in w.lower() for w in warnings_log)

    revoked = svc.create_session(provider.get_user("op_user")).token
    svc.logout(revoked)
    assert json.loads(reg.read_text())  # rewritten as valid JSON

    # Corruption after a revocation is known in memory must not resurrect the session.
    warnings_log.clear()
    reg.write_text("[1, 2, 3")
    _bump_mtime(reg)
    valid, _, err = svc.validate_session(revoked)
    assert valid is False and "revoked" in err.lower()
    assert any("corrupt" in w.lower() for w in warnings_log)

    # Wrong JSON type is treated as corrupt too.
    reg.write_text(json.dumps(["not", "a", "dict"]))
    _bump_mtime(reg)
    assert svc.validate_session(revoked)[0] is False

    # Next logout rewrites a valid registry that keeps in-memory revocations.
    other = svc.create_session(provider.get_user("op_user")).token
    svc.logout(other)
    data = json.loads(reg.read_text())
    assert revoked.split(".")[0] in data and other.split(".")[0] in data


def test_logout_rejects_garbage_identifiers(data_dir, provider):
    svc = _service(provider)
    assert svc.logout(None) is False
    assert svc.logout("") is False
    assert svc.logout("../../etc/passwd") is False
    assert svc.logout("x" * 5000) is False
    assert not (data_dir / REVOCATION_FILENAME).exists()


# =============================================================================
# Sliding-window lockout & enumeration resistance
# =============================================================================

class _Clock:
    def __init__(self, start=1_000_000.0):
        self.now = start

    def __call__(self):
        return self.now


def test_lockout_uses_sliding_window(data_dir, provider):
    svc = _service(provider)  # 3 failures within a 120 s window -> 120 s lockout
    clock = _Clock()
    svc._clock = clock

    assert svc.login("op_user", "bad-1").is_locked_out is False
    clock.now += 50
    assert svc.login("op_user", "bad-2").is_locked_out is False
    clock.now += 150  # both earlier failures fall out of the window
    assert svc.login("op_user", "bad-3").is_locked_out is False
    clock.now += 10
    assert svc.login("op_user", "bad-4").is_locked_out is False
    clock.now += 10
    res = svc.login("op_user", "bad-5")  # 3 failures within 120 s
    assert res.is_locked_out is True
    assert res.lockout_remaining_seconds == 120

    clock.now += 60
    blocked = svc.login("op_user", USER_PW)
    assert blocked.success is False and blocked.is_locked_out is True
    assert 0 < blocked.lockout_remaining_seconds <= 60

    clock.now += 61
    ok = svc.login("op_user", USER_PW)
    assert ok.success is True


def test_successful_login_resets_failures(data_dir, provider):
    svc = _service(provider)
    svc._clock = _Clock()
    svc.login("op_user", "bad-1")
    svc.login("op_user", "bad-2")
    assert svc.login("op_user", USER_PW).success is True
    assert svc.login("op_user", "bad-3").is_locked_out is False


def test_unknown_and_known_usernames_are_indistinguishable(data_dir, provider):
    svc = _service(provider)
    svc._clock = _Clock()
    known = [svc.login("op_user", f"bad-{i}") for i in range(4)]
    unknown = [svc.login("nobody_here", f"bad-{i}") for i in range(4)]
    for k, u in zip(known, unknown):
        assert (k.success, k.is_locked_out, k.error_message) == (u.success, u.is_locked_out, u.error_message)


def test_disabled_account_not_disclosed_without_valid_password(data_dir, provider):
    svc = _service(provider)
    wrong = svc.login("op_disabled", "wrong-password")
    assert wrong.success is False
    assert wrong.error_message == "Invalid username or password."
    right = svc.login("op_disabled", DISABLED_PW)
    assert right.success is False and right.session is None


def test_failed_attempt_tracking_is_bounded(data_dir, provider, monkeypatch):
    monkeypatch.setattr(service_module, "_MAX_TRACKED_LOGIN_KEYS", 50)
    svc = _service(provider, max_failed_attempts=100)
    clock = _Clock()
    svc._clock = clock
    for i in range(60):
        svc._record_failed_attempt(f"spray-{i}")
    clock.now += 10_000  # all failures now outside the window
    svc._record_failed_attempt("spray-final")
    assert len(svc._failed_attempts) <= 2


# =============================================================================
# Secret key policy
# =============================================================================

def test_missing_secret_key_warns_in_development(data_dir, provider, warnings_log, monkeypatch):
    monkeypatch.setattr(settings, "APP_ENV", "development")
    svc = AuthService(provider=provider, secret_key="")
    assert len(svc.secret_key) == 64
    assert any("AUTH_SECRET_KEY" in w and "restart" in w for w in warnings_log)


@pytest.mark.parametrize("env", ["production", "prod", "PRODUCTION"])
def test_missing_secret_key_refused_in_production(data_dir, provider, monkeypatch, env):
    monkeypatch.setattr(settings, "APP_ENV", env)
    with pytest.raises(AuthConfigurationError, match="AUTH_SECRET_KEY"):
        AuthService(provider=provider, secret_key=None)
    # A configured key is accepted in production.
    AuthService(provider=provider, secret_key=SECRET)


# =============================================================================
# Session validation invariants
# =============================================================================

def test_signed_token_restored_in_fresh_instance(data_dir, provider):
    token = _service(provider).create_session(provider.get_user("op_user")).token
    fresh = _service(provider)
    valid, session, _ = fresh.validate_session(token)
    assert valid and session.username == "op_user" and session.role == Role.ANALYST


def test_registry_session_rechecks_user_state(data_dir, provider):
    svc = _service(provider)
    token = svc.create_session(provider.get_user("op_user")).token
    assert svc.validate_session(token)[0] is True

    provider._users["op_user"] = provider._users["op_user"].model_copy(update={"is_active": False})
    valid, _, err = svc.validate_session(token)
    assert valid is False and "inactive" in err.lower()

    provider._users.pop("op_user")
    assert svc.validate_session(token)[0] is False


def test_payload_sid_mismatch_rejected(data_dir, provider):
    svc = _service(provider)
    sid = "c" * 32
    payload = {"sid": "d" * 32, "sub": "op_user", "role": "ANALYST", "iat": int(time.time()), "exp": int(time.time()) + 600}
    b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    token = f"{sid}.{b64}.{svc._sign_token(sid, b64)}"
    assert svc.validate_session(token)[0] is False


def test_revoked_restored_token_stays_revoked_after_restart(data_dir, provider):
    svc = _service(provider)
    token = svc.create_session(provider.get_user("op_user")).token
    svc.logout(token)
    restarted = _service(provider)
    valid, _, err = restarted.validate_session(token)
    assert valid is False and "revoked" in err.lower()


# =============================================================================
# Azure Entra ID provider: fail closed
# =============================================================================

def test_entra_password_authentication_always_fails():
    p = AzureEntraIdAuthProvider(easy_auth_enabled=True)
    for username, password in (("admin", ""), ("platform-admin@corp.example", "anything"), ("x", "y")):
        ok, user, err = p.authenticate(username, password)
        assert ok is False and user is None and err


def test_entra_login_through_auth_service_fails(data_dir):
    svc = AuthService(provider=AzureEntraIdAuthProvider(easy_auth_enabled=True), secret_key=SECRET)
    res = svc.login("superadmin", "whatever")
    assert res.success is False and res.session is None


def test_entra_header_trust_requires_explicit_enablement():
    p = AzureEntraIdAuthProvider(admin_roles=["platform-admins"])
    ok, user, _ = p.authenticate_from_headers(
        {"X-MS-CLIENT-PRINCIPAL-NAME": "attacker@evil.example", "X-MS-CLIENT-PRINCIPAL-ROLES": "platform-admins"}
    )
    assert ok is False and user is None


def test_entra_role_comes_only_from_role_claims():
    p = AzureEntraIdAuthProvider(admin_roles=["platform-admins"], easy_auth_enabled=True)

    ok, user, _ = p.authenticate_from_headers({"X-MS-CLIENT-PRINCIPAL-NAME": "admin.superuser@corp.example"})
    assert ok and user.role == Role.ANALYST  # "admin" in the username grants nothing

    claims = {"claims": [{"typ": "roles", "val": "Platform-Admins"}, {"typ": "name", "val": "Jo"}]}
    encoded = base64.b64encode(json.dumps(claims).encode()).decode()
    ok, user, _ = p.authenticate_from_headers(
        {"x-ms-client-principal-name": "jo@corp.example", "x-ms-client-principal": encoded}
    )
    assert ok and user.role == Role.ADMIN

    ok, user, _ = p.authenticate_from_headers(
        {"X-MS-CLIENT-PRINCIPAL-NAME": "eve@corp.example", "X-MS-CLIENT-PRINCIPAL": "%%%not-base64%%%"}
    )
    assert ok and user.role == Role.ANALYST


def test_entra_get_user_never_fabricates_principals():
    p = AzureEntraIdAuthProvider(easy_auth_enabled=True)
    assert p.get_user("admin") is None
    assert p.get_user("") is None
    p.authenticate_from_headers({"X-MS-CLIENT-PRINCIPAL-NAME": "known@corp.example"})
    assert p.get_user("KNOWN@corp.example").username == "known@corp.example"
    assert [u.username for u in p.list_users()] == ["known@corp.example"]
