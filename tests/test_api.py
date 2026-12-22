"""Tests for FastAPI endpoints."""

import pytest
from starlette.testclient import TestClient
from app.api_app import api_app
from tests.fixtures.test_credentials import TEST_ADMIN_PASSWORD, TEST_ADMIN_USERNAME


@pytest.fixture
def client():
    return TestClient(api_app)


@pytest.fixture
def admin_headers(client):
    res = client.post("/api/auth/login", json={"username": TEST_ADMIN_USERNAME, "password": TEST_ADMIN_PASSWORD})
    assert res.status_code == 200
    token = res.json()["access_token"]
    yield {"Authorization": f"Bearer {token}"}
    client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})


def test_api_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data == {"status": "healthy"}  # liveness exposes no internals


def test_api_root(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "platform" in response.json()
    assert "docs_url" not in response.json()  # docs disabled by default


def test_api_ready(client):
    response = client.get("/api/ready")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert data["database"] == "connected"
    assert data["schema_status"] == "valid"
    assert data["storage"] == "accessible"
    assert "auth" in data


def test_api_documents_requires_auth_and_works_with_token(client, admin_headers):
    assert client.get("/api/documents").status_code == 401
    response = client.get("/api/documents?limit=3", headers=admin_headers)
    assert response.status_code == 200
    assert len(response.json()) == 3
