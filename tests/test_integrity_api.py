"""
REST API tests for ``/api/integrity``.

These use the FastAPI app against the hermetic fixture database built by ``tests/conftest.py``.
They verify authentication, investigation-scope authorization, error mapping, and the epistemic labels
the API must preserve (automated suggestions are never returned as analyst decisions).
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.api_app import api_app
from tests.fixtures.test_credentials import TEST_ADMIN_PASSWORD, TEST_ADMIN_USERNAME

INV_A = 2  # 4-document synthetic case in the fixture database
INV_B = 3  # another synthetic case, used for scope-denial checks


@pytest.fixture
def client():
    return TestClient(api_app)


@pytest.fixture
def admin_headers(client):
    res = client.post("/api/auth/login", json={"username": TEST_ADMIN_USERNAME, "password": TEST_ADMIN_PASSWORD})
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    yield {"Authorization": f"Bearer {token}"}
    client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})


@pytest.fixture
def scoped_headers():
    """A real platform session for an analyst authorized for INV_A only."""
    from app.auth.models import Role, User
    from app.auth.streamlit_auth import get_auth_service

    service = get_auth_service()
    username = "integrity_api_scoped_analyst"
    user = User(
        username=username,
        role=Role.ANALYST,
        password_hash="x",
        is_active=True,
        authorized_investigation_ids=[INV_A],
    )
    service.provider._users[username] = user
    session = service.create_session(user)
    try:
        yield {"Authorization": f"Bearer {session.token}"}
    finally:
        service.provider._users.pop(username, None)


# ---------------------------------------------------------------------------
# Authentication and authorization
# ---------------------------------------------------------------------------


def test_integrity_routes_require_a_bearer_session(client):
    response = client.get(f"/api/integrity/investigations/{INV_A}/overview")
    assert response.status_code == 401
    assert "Bearer" in response.json()["detail"]


def test_invalid_token_is_rejected(client):
    response = client.get(
        f"/api/integrity/investigations/{INV_A}/overview",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert response.status_code == 401


def test_admin_can_read_overview_and_languages(client, admin_headers):
    overview = client.get(f"/api/integrity/investigations/{INV_A}/overview", headers=admin_headers)
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["investigation_id"] == INV_A
    assert body["documents_in_scope"] >= 4
    assert "methods" in body and "validation_status" in body
    assert "review_backlog" in body

    languages = client.get(f"/api/integrity/investigations/{INV_A}/languages", headers=admin_headers)
    assert languages.status_code == 200
    assert "languages" in languages.json()


def test_scoped_analyst_is_denied_another_investigation(client, scoped_headers):
    allowed = client.get(f"/api/integrity/investigations/{INV_A}/overview", headers=scoped_headers)
    assert allowed.status_code == 200, allowed.text

    denied = client.get(f"/api/integrity/investigations/{INV_B}/overview", headers=scoped_headers)
    assert denied.status_code == 403
    # The refusal does not reveal case contents.
    assert denied.json()["detail"] == "Access denied for the requested investigation."


def test_nonexistent_investigation_returns_404_for_admin(client, admin_headers):
    response = client.get("/api/integrity/investigations/999999/overview", headers=admin_headers)
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Analysis, claims and review labels
# ---------------------------------------------------------------------------


def test_analysis_returns_automated_unreviewed_claims_and_review_requires_rationale(client, admin_headers):
    analysis = client.post(
        f"/api/integrity/investigations/{INV_A}/analyze",
        json={"limit": 50, "only_unanalyzed": False, "include_frames": True, "cluster": True},
        headers=admin_headers,
    )
    assert analysis.status_code == 200, analysis.text
    result = analysis.json()
    assert result["documents_in_scope"] >= 4
    assert result["documents_failed"] == 0
    assert result["claims_created"] >= 1

    claims_response = client.get(f"/api/integrity/investigations/{INV_A}/claims", headers=admin_headers)
    assert claims_response.status_code == 200
    claims = claims_response.json()
    assert claims
    for claim in claims:
        assert claim["origin"] == "automated"
        assert claim["review_status"] == "unreviewed"
        assert claim["verification_status"] in ("requires_review", "not_verifiable", "unverified")

    claim = claims[0]
    detail = client.get(f"/api/integrity/claims/{claim['id']}?investigation_id={INV_A}", headers=admin_headers)
    assert detail.status_code == 200
    assert detail.json()["text"] == claim["text"]
    assert "suggested_assessment" in detail.json()
    assert "status_definitions" in detail.json()

    missing = client.post(
        f"/api/integrity/claims/{claim['id']}/review?investigation_id={INV_A}",
        json={"verification_status": "supported", "confidence": "moderate", "rationale": "   "},
        headers=admin_headers,
    )
    assert missing.status_code == 400
    assert "rationale" in missing.json()["detail"].lower()

    reviewed = client.post(
        f"/api/integrity/claims/{claim['id']}/review?investigation_id={INV_A}",
        json={"verification_status": "unverified", "confidence": "insufficient",
              "rationale": "No independent record has been examined yet."},
        headers=admin_headers,
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["origin"] == "analyst"
    assert reviewed.json()["review_status"] == "reviewed"
    assert reviewed.json()["reviewed_by"] == TEST_ADMIN_USERNAME

    revisions = client.get(f"/api/integrity/investigations/{INV_A}/revisions?object_type=claim",
                           headers=admin_headers)
    assert revisions.status_code == 200
    assert any(r["object_id"] == claim["id"] for r in revisions.json())

    # An unscoped analyst cannot review a claim in a case they cannot access.
    denied = client.get(f"/api/integrity/claims/{claim['id']}?investigation_id={INV_B}",
                        headers=admin_headers)
    assert denied.status_code == 404  # claim is not in that investigation


def test_analyze_rejects_documents_outside_the_case_scope(client, admin_headers):
    response = client.post(
        f"/api/integrity/investigations/{INV_A}/documents/999999/analyze",
        json={"include_frames": True},
        headers=admin_headers,
    )
    assert response.status_code == 400
    assert "scope" in response.json()["detail"].lower()


def test_analyze_validates_request_body(client, admin_headers):
    response = client.post(
        f"/api/integrity/investigations/{INV_A}/analyze",
        json={"limit": 0},
        headers=admin_headers,
    )
    assert response.status_code == 422


def test_audience_rejects_individual_subjects(client, admin_headers):
    response = client.post(
        f"/api/integrity/investigations/{INV_A}/audience",
        json={
            "kind": "intended_audience",
            "subject_type": "person",
            "statement": "This individual is the target audience.",
            "confidence": "low",
        },
        headers=admin_headers,
    )
    assert response.status_code == 400
    assert "aggregate only" in response.json()["detail"]


def test_audience_exposure_requires_a_defined_metric(client, admin_headers):
    response = client.post(
        f"/api/integrity/investigations/{INV_A}/audience",
        json={
            "kind": "measured_exposure",
            "subject_type": "investigation",
            "statement": "Widely seen.",
            "confidence": "low",
        },
        headers=admin_headers,
    )
    assert response.status_code == 400
    assert "metric" in response.json()["detail"]


def test_attribution_validation_is_enforced(client, admin_headers):
    bad_type = client.post(
        f"/api/integrity/investigations/{INV_A}/attribution",
        json={
            "subject": "Outlet X",
            "actor": "Actor Y",
            "relationship_type": "enemy",
            "statement": "Outlet X is an enemy.",
            "evidence": [],
        },
        headers=admin_headers,
    )
    assert bad_type.status_code == 400

    created = client.post(
        f"/api/integrity/investigations/{INV_A}/attribution",
        json={
            "subject": "Outlet X",
            "actor": "Actor Y",
            "relationship_type": "ownership",
            "statement": "Actor Y owns Outlet X.",
            "methodology": "Reviewed public records.",
            "evidence": [
                {
                    "category": "content",
                    "stance": "supports",
                    "description": "Content alignment.",
                    "external_reference": "https://example.test/analysis",
                    "independence_key": "analysis",
                }
            ],
        },
        headers=admin_headers,
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["confidence"] == "insufficient"
    assert body["status"] == "proposed"
    assert body["assessment"]["max_confidence"] == "insufficient"


def test_read_only_catalogues_are_available(client, admin_headers):
    taxonomy = client.get("/api/integrity/framing/taxonomy", headers=admin_headers)
    assert taxonomy.status_code == 200
    assert taxonomy.json()
    assert all(cat.get("id") and cat.get("label") for cat in taxonomy.json())

    relationships = client.get("/api/integrity/attribution/relationship-types", headers=admin_headers)
    assert relationships.status_code == 200
    payload = relationships.json()
    assert "state_control" in payload["types"]
    assert "ownership" in payload["types"]
    assert payload["warnings"]["technical"]


def test_observed_distribution_is_aggregate_only(client, admin_headers):
    response = client.get(f"/api/integrity/investigations/{INV_A}/audience/distribution", headers=admin_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["items"] >= 4
    assert body["platforms"]
    assert body["intended_audience_signals"]["status"] == "hypothesis_inputs_only"
    assert "not exposure" in " ".join(body["limitations"]).lower()
