"""
WS-A regression tests: REST API authentication, investigation scoping, CORS, docs exposure,
error hygiene and request limits.

Uses an isolated AuthService (in-memory users) injected through FastAPI dependency overrides so
that failed-login / lockout tests never touch the shared Streamlit singleton or the "admin"
account used by other test modules.
"""

import base64
import json
import secrets
import time

import pytest
from starlette.testclient import TestClient

import app.api.routes as routes_module
from app.api.security import get_api_auth_service
from app.api_app import api_app, create_api_app, parse_cors_origins
from app.auth.models import Role, User
from app.auth.password import hash_password
from app.auth.provider import LocalConfigAuthProvider
from app.auth.service import AuthConfigurationError, AuthService
from app.core.config import settings
from app.database.models import Evidence
from app.database.session import SessionLocal

ADMIN_PW = "wsa-admin-passphrase-test-only-1!"
ANALYST_PW = "wsa-analyst-passphrase-test-only-2!"
DISABLED_PW = "wsa-disabled-passphrase-test-only-3!"
SECRET = "wsa-api-security-test-signing-key-0000000000000000"

LEAKY_MESSAGE = "sqlite:////very/secret/path/odin.db password=hunter2 Traceback"


@pytest.fixture(scope="module")
def password_hashes():
    return {
        "admin": hash_password(ADMIN_PW),
        "analyst": hash_password(ANALYST_PW),
        "disabled": hash_password(DISABLED_PW),
    }


@pytest.fixture
def auth_env(password_hashes, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    users = [
        User(username="wsa_admin", role=Role.ADMIN, password_hash=password_hashes["admin"]),
        User(
            username="wsa_analyst",
            role=Role.ANALYST,
            password_hash=password_hashes["analyst"],
            authorized_investigation_ids=[2],
        ),
        User(
            username="wsa_disabled",
            role=Role.ANALYST,
            password_hash=password_hashes["disabled"],
            is_active=False,
        ),
    ]
    provider = LocalConfigAuthProvider(users_override=users)
    svc = AuthService(
        provider=provider,
        secret_key=SECRET,
        session_lifetime_minutes=60,
        max_failed_attempts=3,
        lockout_minutes=2,
    )
    api_app.dependency_overrides[get_api_auth_service] = lambda: svc
    try:
        yield {"service": svc, "provider": provider, "users": {u.username: u for u in users}}
    finally:
        api_app.dependency_overrides.pop(get_api_auth_service, None)


@pytest.fixture
def client():
    return TestClient(api_app)


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_token(auth_env):
    return auth_env["service"].create_session(auth_env["users"]["wsa_admin"]).token


@pytest.fixture
def analyst_token(auth_env):
    return auth_env["service"].create_session(auth_env["users"]["wsa_analyst"]).token


def _forge_token(svc, username, role, exp, sid=None, payload_sid=None):
    sid = sid or secrets.token_hex(16)
    payload = {"sid": payload_sid or sid, "sub": username, "role": role, "iat": int(exp) - 600, "exp": int(exp)}
    b64 = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    return f"{sid}.{b64}.{svc._sign_token(sid, b64)}"


def _evidence_token(investigation_id):
    session = SessionLocal()
    try:
        ev = (
            session.query(Evidence)
            .filter(Evidence.investigation_id == investigation_id)
            .order_by(Evidence.id.asc())
            .first()
        )
        assert ev is not None, f"fixture DB must contain evidence for investigation {investigation_id}"
        return ev.evidence_id
    finally:
        session.close()


PROTECTED_ROUTES = [
    ("GET", "/api/documents", None),
    ("GET", "/api/narratives", None),
    ("GET", "/api/themes", None),
    ("GET", "/api/network", None),
    ("GET", "/api/coordination", None),
    ("GET", "/api/propagation", None),
    ("GET", "/api/evidence/EVID-000001", None),
    ("POST", "/api/ai/query", {"question": "What narratives are active?"}),
    ("POST", "/api/reports/analyst", {"investigation_id": 1}),
    ("POST", "/api/reports/executive", {"investigation_id": 1}),
    ("POST", "/api/auth/logout", None),
]


# =============================================================================
# Authentication
# =============================================================================

@pytest.mark.parametrize("method,path,body", PROTECTED_ROUTES)
def test_protected_routes_require_bearer_token(auth_env, client, method, path, body):
    res = client.request(method, path, json=body)
    assert res.status_code == 401, (path, res.text)
    assert res.headers.get("www-authenticate", "").lower() == "bearer"


@pytest.mark.parametrize("method,path,body", PROTECTED_ROUTES)
def test_protected_routes_reject_garbage_and_non_bearer_credentials(auth_env, client, method, path, body):
    for headers in (
        {"Authorization": "Bearer not.a.token"},
        {"Authorization": "Bearer " + "a" * 5000},
        {"Authorization": "Basic d3NhX2FkbWluOnB3"},
        {"Authorization": "Bearer"},
    ):
        res = client.request(method, path, json=body, headers=headers)
        assert res.status_code == 401, (path, headers, res.text)


def test_health_and_ready_are_public_and_minimal(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "healthy"}

    ready = client.get("/api/ready")
    assert ready.status_code == 200
    body = ready.text
    for needle in (str(settings.DATA_DIR), "sqlite", "DATABASE", "http://", "https://", "SECRET", "KEY"):
        assert needle not in body


def test_login_returns_token_contract_and_token_works(auth_env, client):
    res = client.post("/api/auth/login", json={"username": "wsa_admin", "password": ADMIN_PW})
    assert res.status_code == 200
    data = res.json()
    assert set(data) == {"access_token", "token_type", "expires_at", "expires_in", "username", "role"}
    assert data["token_type"] == "bearer"
    assert data["username"] == "wsa_admin"
    assert data["role"] == "ADMIN"
    assert 0 < data["expires_in"] <= 3600
    assert data["expires_at"].endswith("+00:00")
    assert res.headers.get("cache-control") == "no-store"

    ok = client.get("/api/documents?limit=1", headers=_bearer(data["access_token"]))
    assert ok.status_code == 200


def test_login_failures_are_uniform_and_do_not_enumerate_accounts(auth_env, client):
    wrong_pw = client.post("/api/auth/login", json={"username": "wsa_admin", "password": "nope-nope"})
    unknown = client.post("/api/auth/login", json={"username": "no_such_user", "password": "nope-nope"})
    disabled_correct_pw = client.post("/api/auth/login", json={"username": "wsa_disabled", "password": DISABLED_PW})
    for res in (wrong_pw, unknown, disabled_correct_pw):
        assert res.status_code == 401
        assert res.json() == {"detail": "Invalid username or password."}
        assert "access_token" not in res.text


def test_login_validation_limits(auth_env, client):
    assert client.post("/api/auth/login", json={"username": "", "password": "x"}).status_code == 422
    assert client.post("/api/auth/login", json={"username": "wsa_admin"}).status_code == 422
    assert client.post("/api/auth/login", json={"username": "u" * 129, "password": "x"}).status_code == 422


def test_login_lockout_returns_429_identically_for_known_and_unknown_users(auth_env, client):
    for username in ("wsa_analyst", "ghost_user"):
        statuses = [
            client.post("/api/auth/login", json={"username": username, "password": f"bad-{i}"}).status_code
            for i in range(3)
        ]
        assert statuses == [401, 401, 429]
        locked = client.post("/api/auth/login", json={"username": username, "password": ANALYST_PW})
        assert locked.status_code == 429
        assert int(locked.headers["retry-after"]) > 0
        assert locked.json() == {"detail": "Too many failed sign-in attempts. Try again later."}


def test_expired_token_rejected(auth_env, client):
    svc = auth_env["service"]
    expired = _forge_token(svc, "wsa_admin", "ADMIN", time.time() - 5)
    assert client.get("/api/documents", headers=_bearer(expired)).status_code == 401


def test_token_signed_with_other_key_rejected(auth_env, client):
    other = AuthService(provider=auth_env["provider"], secret_key="some-other-key-entirely-000000000000000")
    foreign = other.create_session(auth_env["users"]["wsa_admin"]).token
    assert client.get("/api/documents", headers=_bearer(foreign)).status_code == 401


def test_tampered_token_rejected(auth_env, client, admin_token):
    sid, payload, sig = admin_token.split(".")
    tampered = f"{sid}.{payload}.{'0' * len(sig)}"
    assert client.get("/api/documents", headers=_bearer(tampered)).status_code == 401


def test_logout_revokes_token(auth_env, client):
    token = client.post("/api/auth/login", json={"username": "wsa_admin", "password": ADMIN_PW}).json()["access_token"]
    assert client.get("/api/narratives", headers=_bearer(token)).status_code == 200
    out = client.post("/api/auth/logout", headers=_bearer(token))
    assert out.status_code == 200
    assert out.json() == {"status": "logged_out"}
    assert client.get("/api/narratives", headers=_bearer(token)).status_code == 401
    assert client.post("/api/auth/logout", headers=_bearer(token)).status_code == 401


def test_deactivated_user_token_rejected(auth_env, client, analyst_token):
    assert client.get("/api/narratives", headers=_bearer(analyst_token)).status_code == 200
    provider = auth_env["provider"]
    provider._users["wsa_analyst"] = provider._users["wsa_analyst"].model_copy(update={"is_active": False})
    assert client.get("/api/narratives", headers=_bearer(analyst_token)).status_code == 401


def test_removed_user_token_rejected(auth_env, client, analyst_token):
    auth_env["provider"]._users.pop("wsa_analyst")
    assert client.get("/api/narratives", headers=_bearer(analyst_token)).status_code == 401


# =============================================================================
# Investigation scoping
# =============================================================================

@pytest.mark.parametrize("path", ["/api/reports/analyst", "/api/reports/executive"])
def test_scoped_analyst_report_access(auth_env, client, analyst_token, admin_token, path):
    denied = client.post(path, json={"investigation_id": 3}, headers=_bearer(analyst_token))
    assert denied.status_code == 403
    assert denied.json() == {"detail": "Access denied for the requested investigation."}

    # Non-existent investigation: still 403 for the scoped analyst (no existence oracle).
    assert client.post(path, json={"investigation_id": 999999}, headers=_bearer(analyst_token)).status_code == 403

    allowed = client.post(path, json={"investigation_id": 2}, headers=_bearer(analyst_token))
    assert allowed.status_code == 200, allowed.text

    admin = client.post(path, json={"investigation_id": 3}, headers=_bearer(admin_token))
    assert admin.status_code == 200, admin.text

    missing = client.post(path, json={"investigation_id": 999999}, headers=_bearer(admin_token))
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Investigation not found."}


def test_report_request_validation(auth_env, client, admin_token):
    assert client.post("/api/reports/analyst", json={}, headers=_bearer(admin_token)).status_code == 422
    assert client.post("/api/reports/analyst", json={"investigation_id": 0}, headers=_bearer(admin_token)).status_code == 422


def test_scoped_analyst_evidence_access(auth_env, client, analyst_token, admin_token):
    ev_case3 = _evidence_token(3)
    ev_case2 = _evidence_token(2)

    denied = client.get(f"/api/evidence/{ev_case3}", headers=_bearer(analyst_token))
    assert denied.status_code == 404
    unknown = client.get("/api/evidence/EVID-999999", headers=_bearer(analyst_token))
    assert unknown.status_code == 404
    assert denied.json() == unknown.json() == {"detail": "Evidence not found."}

    ok = client.get(f"/api/evidence/{ev_case2}", headers=_bearer(analyst_token))
    assert ok.status_code == 200
    assert ok.json()["investigation_id"] == 2

    admin_ok = client.get(f"/api/evidence/{ev_case3}", headers=_bearer(admin_token))
    assert admin_ok.status_code == 200
    assert admin_ok.json()["investigation_id"] == 3


def test_unassigned_catalog_evidence_visible_to_active_users(auth_env, client, analyst_token):
    session = SessionLocal()
    token = "EVID-990001"
    try:
        template = session.query(Evidence).filter(Evidence.investigation_id == 2).first()
        session.add(
            Evidence(
                evidence_id=token,
                investigation_id=None,
                source_id=template.source_id,
                document_id=template.document_id,
                excerpt="WS-A temporary unassigned catalog evidence (test only).",
            )
        )
        session.commit()

        res = client.get(f"/api/evidence/{token}", headers=_bearer(analyst_token))
        assert res.status_code == 200
        assert res.json()["investigation_id"] is None
    finally:
        session.query(Evidence).filter(Evidence.evidence_id == token).delete()
        session.commit()
        session.close()


def test_evidence_id_length_bounded(auth_env, client, admin_token):
    assert client.get("/api/evidence/" + "E" * 64, headers=_bearer(admin_token)).status_code == 422


# =============================================================================
# AI query
# =============================================================================

class _FakeContextBuilder:
    def __init__(self):
        self.calls = []

    def build_context(self, query, investigation_id=None, user=None, **kwargs):
        self.calls.append({"query": query, "investigation_id": investigation_id, "user": user})
        return {}


class _FakeAgent:
    instances = []
    raise_with = None

    def __init__(self, session, *args, **kwargs):
        self.context_builder = _FakeContextBuilder()
        self.answer_calls = []
        _FakeAgent.instances.append(self)

    def answer_question(self, user_question, investigation_id=None, **kwargs):
        if _FakeAgent.raise_with is not None:
            raise _FakeAgent.raise_with
        self.answer_calls.append({"question": user_question, "investigation_id": investigation_id})
        self.context_builder.build_context(user_question, investigation_id=investigation_id)
        return {"tool_used": "search_documents", "synthesis": "ok", "retrieved_evidence": [1, 2]}


@pytest.fixture
def fake_agent(monkeypatch):
    _FakeAgent.instances = []
    _FakeAgent.raise_with = None
    monkeypatch.setattr(routes_module, "AnalystAgent", _FakeAgent)
    yield _FakeAgent
    _FakeAgent.raise_with = None


def test_ai_query_passes_investigation_id_and_user_scope(auth_env, client, analyst_token, fake_agent):
    res = client.post(
        "/api/ai/query", json={"question": "  Which claims propagate?  ", "investigation_id": 2},
        headers=_bearer(analyst_token),
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["investigation_id"] == 2
    assert data["question"] == "Which claims propagate?"
    assert data["retrieved_evidence_count"] == 2

    agent = fake_agent.instances[-1]
    assert agent.answer_calls == [{"question": "Which claims propagate?", "investigation_id": 2}]
    call = agent.context_builder.calls[-1]
    assert call["investigation_id"] == 2
    assert call["user"].username == "wsa_analyst"


def test_ai_query_denies_unauthorized_investigation(auth_env, client, analyst_token, admin_token, fake_agent):
    res = client.post(
        "/api/ai/query", json={"question": "Summarize", "investigation_id": 3}, headers=_bearer(analyst_token)
    )
    assert res.status_code == 403
    assert fake_agent.instances == []  # no (paid) AI call was made

    missing = client.post(
        "/api/ai/query", json={"question": "Summarize", "investigation_id": 999999}, headers=_bearer(admin_token)
    )
    assert missing.status_code == 404
    assert fake_agent.instances == []


def test_ai_query_unscoped_still_binds_user(auth_env, client, analyst_token, fake_agent):
    res = client.post("/api/ai/query", json={"question": "Global overview"}, headers=_bearer(analyst_token))
    assert res.status_code == 200
    call = fake_agent.instances[-1].context_builder.calls[-1]
    assert call["investigation_id"] is None
    assert call["user"].username == "wsa_analyst"


def test_ai_query_length_limit(auth_env, client, admin_token, fake_agent, monkeypatch):
    monkeypatch.setattr(settings, "API_MAX_QUERY_CHARS", 40)
    assert client.post("/api/ai/query", json={"question": "q" * 40}, headers=_bearer(admin_token)).status_code == 200
    too_long = client.post("/api/ai/query", json={"question": "q" * 41}, headers=_bearer(admin_token))
    assert too_long.status_code == 422
    assert client.post("/api/ai/query", json={"question": "   "}, headers=_bearer(admin_token)).status_code == 422
    assert client.post("/api/ai/query", json={"question": ""}, headers=_bearer(admin_token)).status_code == 422
    assert len(fake_agent.instances) == 1


def test_ai_query_default_length_limit_is_enforced(auth_env, client, admin_token, fake_agent):
    limit = int(settings.API_MAX_QUERY_CHARS)
    res = client.post("/api/ai/query", json={"question": "q" * (limit + 1)}, headers=_bearer(admin_token))
    assert res.status_code == 422
    assert fake_agent.instances == []


def test_ai_query_internal_error_is_generic(auth_env, client, admin_token, fake_agent):
    fake_agent.raise_with = RuntimeError(LEAKY_MESSAGE)
    res = client.post("/api/ai/query", json={"question": "Anything"}, headers=_bearer(admin_token))
    assert res.status_code == 500
    assert "hunter2" not in res.text and "/very/secret" not in res.text and "RuntimeError" not in res.text
    cid = res.headers.get("x-correlation-id")
    assert cid and cid in res.json()["detail"]


# =============================================================================
# Error hygiene, limits, CORS, docs
# =============================================================================

def test_report_internal_error_is_generic(auth_env, client, admin_token, monkeypatch):
    def _boom(db, investigation_id):
        raise ValueError(LEAKY_MESSAGE)

    monkeypatch.setattr(routes_module, "generate_analyst_report", _boom)
    res = client.post("/api/reports/analyst", json={"investigation_id": 1}, headers=_bearer(admin_token))
    assert res.status_code == 500
    assert "hunter2" not in res.text and "/very/secret" not in res.text and "ValueError" not in res.text
    assert res.headers.get("x-correlation-id")


def test_unhandled_exception_handler_is_generic(auth_env, admin_token, monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError(LEAKY_MESSAGE)

    monkeypatch.setattr(routes_module, "detect_coordination_patterns", _boom)
    client = TestClient(api_app, raise_server_exceptions=False)
    res = client.get("/api/coordination", headers=_bearer(admin_token))
    assert res.status_code == 500
    assert "hunter2" not in res.text and "/very/secret" not in res.text
    assert res.json()["detail"] == "Internal server error."
    assert res.json()["correlation_id"]


def test_documents_limit_is_capped(auth_env, client, admin_token, monkeypatch):
    monkeypatch.setattr(settings, "API_MAX_PAGE_SIZE", 7)
    res = client.get("/api/documents?limit=100000", headers=_bearer(admin_token))
    assert res.status_code == 200
    assert len(res.json()) == 7
    assert client.get("/api/documents?limit=0", headers=_bearer(admin_token)).status_code == 422
    assert client.get("/api/documents?limit=-5", headers=_bearer(admin_token)).status_code == 422


def test_documents_default_cap_is_api_max_page_size(auth_env, client, admin_token):
    res = client.get("/api/documents?limit=999999", headers=_bearer(admin_token))
    assert res.status_code == 200
    assert len(res.json()) == int(settings.API_MAX_PAGE_SIZE)


def test_request_body_size_limit(auth_env, client, admin_token, fake_agent):
    big = json.dumps({"question": "x" * (200 * 1024)})
    res = client.post(
        "/api/ai/query", content=big, headers={**_bearer(admin_token), "Content-Type": "application/json"}
    )
    assert res.status_code == 413
    assert fake_agent.instances == []

    def _chunks():
        yield b'{"question": "'
        for _ in range(10):
            yield b"x" * (16 * 1024)
        yield b'"}'

    streamed = client.post(
        "/api/ai/query", content=_chunks(), headers={**_bearer(admin_token), "Content-Type": "application/json"}
    )
    assert streamed.status_code == 413
    assert fake_agent.instances == []


def test_cors_allows_only_configured_origins(client):
    allowed = "http://localhost:8501"
    pre = client.options(
        "/api/documents",
        headers={"Origin": allowed, "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"},
    )
    assert pre.status_code == 200
    assert pre.headers.get("access-control-allow-origin") == allowed
    assert pre.headers.get("access-control-allow-credentials") is None
    assert "authorization" in pre.headers.get("access-control-allow-headers", "").lower()

    evil = "https://evil.example"
    pre_bad = client.options(
        "/api/documents",
        headers={"Origin": evil, "Access-Control-Request-Method": "GET"},
    )
    assert pre_bad.status_code == 400
    assert "access-control-allow-origin" not in pre_bad.headers

    simple_ok = client.get("/api/health", headers={"Origin": allowed})
    assert simple_ok.headers.get("access-control-allow-origin") == allowed
    simple_bad = client.get("/api/health", headers={"Origin": evil})
    assert "access-control-allow-origin" not in simple_bad.headers

    pre_delete = client.options(
        "/api/documents", headers={"Origin": allowed, "Access-Control-Request-Method": "DELETE"}
    )
    assert pre_delete.status_code == 400


def test_parse_cors_origins_drops_wildcards():
    assert parse_cors_origins("*") == []
    assert parse_cors_origins(" http://a.example/ , *, http://a.example,https://b.example ") == [
        "http://a.example",
        "https://b.example",
    ]


def test_docs_disabled_by_default(client):
    assert settings.API_DOCS_ENABLED is False
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_docs_enabled_only_when_configured(monkeypatch):
    monkeypatch.setattr(settings, "API_DOCS_ENABLED", True)
    docs_client = TestClient(create_api_app())
    assert docs_client.get("/openapi.json").status_code == 200
    assert docs_client.get("/docs").status_code == 200


def test_security_headers_present(client):
    res = client.get("/api/health")
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert res.headers.get("x-frame-options") == "DENY"


# =============================================================================
# Startup / configuration guards
# =============================================================================

def test_lifespan_startup_succeeds_in_test_env():
    with TestClient(create_api_app()) as c:
        assert c.get("/api/health").status_code == 200


def test_production_refuses_unauthenticated_api(monkeypatch):
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "API_REQUIRE_AUTH", False)
    with pytest.raises(AuthConfigurationError):
        with TestClient(create_api_app()):
            pass


def test_production_forces_auth_even_if_disabled_at_runtime(auth_env, monkeypatch):
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "API_REQUIRE_AUTH", False)
    res = TestClient(api_app).get("/api/narratives")
    assert res.status_code == 401


def test_dev_mode_without_auth_allows_requests_but_still_validates_sent_tokens(auth_env, monkeypatch):
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "API_REQUIRE_AUTH", False)
    c = TestClient(api_app)
    assert c.get("/api/documents?limit=1").status_code == 200
    assert c.get("/api/documents?limit=1", headers=_bearer("garbage.token.value")).status_code == 401
    # Logout always needs a real session.
    assert c.post("/api/auth/logout").status_code == 401
