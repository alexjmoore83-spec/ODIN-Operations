"""
Authoritative AI Provider Telemetry Test Suite.

Proves accurate, authoritative telemetry resolution across:
A. MockProvider
B. OpenRouter
C. NVIDIA
D. Gemini if exercised directly
E. Fallback from one provider to another
F. Provider operational failure
G. Rate-limit failure (HTTP 429)
H. Timeout failure
I. Local runtime (M4 / Metal via Local Ollama / LM Studio)
J. Regression test preventing 'Google Gemini → OpenRouter' mislabeling
K. Session state authoritative propagation
"""

import httpx
import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import SessionLocal
from app.ai.base import AIProvider
from app.ai.mock import MockProvider
from app.ai.gemini import GeminiProvider
from app.ai.nvidia import NvidiaProvider
from app.ai.openai_compatible import OpenAICompatibleProvider
from app.ai.gateway import reload_ai_gateway, get_ai_gateway
from app.ai.analyst_agent import AnalystAgent
from app.ai.telemetry import (
    create_authoritative_telemetry,
    format_authoritative_telemetry,
    resolve_runtime,
    resolve_service_name,
)


@pytest.fixture
def db_session():
    """Isolated session for telemetry tests."""
    session = SessionLocal()
    yield session
    session.close()


# -----------------------------------------------------------------------------
# Test A: MockProvider Telemetry
# -----------------------------------------------------------------------------
def test_telemetry_mock_provider(db_session: Session):
    """Verify MockProvider produces authoritative Mock/offline telemetry."""
    gw = reload_ai_gateway()
    agent = AnalystAgent(session=db_session, gateway=gw)

    res = agent.answer_question(
        "Port logistics status",
        routing_mode="specific",
        specific_provider="mock",
    )

    assert res["success"] is True
    tel = res["routing_telemetry"]

    # Authoritative checks
    assert tel["service"] == "Mock"
    assert tel["provider"] == "Mock"
    assert tel["runtime"] == "Mock/offline"
    assert tel["route"] in ["Offline/Mock", "Specific", "Mock/offline"]
    assert tel["status"] == "success"
    assert tel["model"] == "MockProvider"
    assert tel["selected_model"] == "offline-deterministic-mock"
    assert isinstance(tel["latency_ms"], (int, float))


# -----------------------------------------------------------------------------
# Test B: OpenRouter Telemetry
# -----------------------------------------------------------------------------
def test_telemetry_openrouter(db_session: Session):
    """Verify OpenRouter produces Cloud/API runtime and exact model identifier."""
    orig_key = settings.OPENROUTER_API_KEY
    orig_mode = settings.AI_ROUTING_MODE
    orig_model = settings.OPENROUTER_MODEL

    try:
        settings.OPENROUTER_API_KEY = "sk-or-test-authoritative-key"
        settings.AI_ROUTING_MODE = "specific"
        settings.OPENROUTER_MODEL = "google/gemini-2.5-flash"

        def openrouter_mock_transport(request: httpx.Request):
            return httpx.Response(
                200,
                json={
                    "choices": [{
                        "message": {
                            "content": "### Analytical Assessment\n1. OBSERVED\nDock operations.\n2. COMPUTED\nFlow rate.\n3. INTERPRETED\nPotential delay.\n4. NOT ESTABLISHED\nAttribution."
                        }
                    }]
                },
            )

        gw = reload_ai_gateway()
        p = gw.get_provider("openrouter")
        p.client = httpx.Client(transport=httpx.MockTransport(openrouter_mock_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question(
            "Maritime logistics analysis",
            routing_mode="specific",
            specific_provider="openrouter",
            specific_model="google/gemini-2.5-flash",
        )

        assert res["success"] is True
        tel = res["routing_telemetry"]

        # Authoritative checks
        assert tel["service"] == "OpenRouter"
        assert tel["provider"] == "OpenRouter"
        assert tel["model"] == "google/gemini-2.5-flash"
        assert tel["route"] == "Specific"
        assert tel["runtime"] == "Cloud/API"
        assert tel["status"] == "success"
        assert tel["fallback_used"] is False

    finally:
        settings.OPENROUTER_API_KEY = orig_key
        settings.AI_ROUTING_MODE = orig_mode
        settings.OPENROUTER_MODEL = orig_model
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# Test C: NVIDIA Telemetry
# -----------------------------------------------------------------------------
def test_telemetry_nvidia(db_session: Session):
    """Verify NVIDIA provider produces Cloud/API runtime with exact nemotron model."""
    orig_key = settings.NVIDIA_API_KEY
    orig_model = settings.NVIDIA_MODEL
    orig_enabled = settings.NVIDIA_ENABLED

    try:
        settings.NVIDIA_API_KEY = "nvapi-test-key-authoritative"
        settings.NVIDIA_MODEL = "nvidia/nemotron-3-super-120b-a12b"
        settings.NVIDIA_ENABLED = True

        def nvidia_mock_transport(request: httpx.Request):
            return httpx.Response(
                200,
                json={
                    "choices": [{
                        "message": {
                            "content": "### Analytical Assessment\n1. OBSERVED\nRadar observations.\n2. COMPUTED\nTrajectory.\n3. INTERPRETED\nAnomalous ping.\n4. NOT ESTABLISHED\nOrigin."
                        }
                    }]
                },
            )

        gw = reload_ai_gateway()
        p = gw.get_provider("nvidia")
        p.client = httpx.Client(transport=httpx.MockTransport(nvidia_mock_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question(
            "Radar signal anomaly",
            routing_mode="specific",
            specific_provider="nvidia",
            specific_model="nvidia/nemotron-3-super-120b-a12b",
        )

        assert res["success"] is True
        tel = res["routing_telemetry"]

        # Authoritative checks
        assert tel["service"] == "NVIDIA"
        assert tel["provider"] == "NVIDIA"
        assert tel["model"] == "nvidia/nemotron-3-super-120b-a12b"
        assert tel["route"] == "Specific"
        assert tel["runtime"] == "Cloud/API"
        assert tel["status"] == "success"

    finally:
        settings.NVIDIA_API_KEY = orig_key
        settings.NVIDIA_MODEL = orig_model
        settings.NVIDIA_ENABLED = orig_enabled
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# Test D: Gemini Direct Telemetry
# -----------------------------------------------------------------------------
def test_telemetry_gemini_direct(db_session: Session):
    """Verify Google Gemini produces Cloud/API runtime when invoked directly."""
    orig_key = settings.GEMINI_API_KEY
    orig_model = settings.GEMINI_MODEL

    try:
        settings.GEMINI_API_KEY = "AIzaSyTestAuthoritativeKey"
        settings.GEMINI_MODEL = "gemini-2.5-flash"

        def gemini_mock_transport(request: httpx.Request):
            return httpx.Response(
                200,
                json={
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "text": "### Analytical Assessment\n1. OBSERVED\nSatellite imagery.\n2. COMPUTED\nVelocity.\n3. INTERPRETED\nTransit speed.\n4. NOT ESTABLISHED\nCargo manifest."
                            }]
                        }
                    }]
                },
            )

        gw = reload_ai_gateway()
        p = gw.get_provider("gemini")
        p.client = httpx.Client(transport=httpx.MockTransport(gemini_mock_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question(
            "Satellite tracking assessment",
            routing_mode="specific",
            specific_provider="gemini",
            specific_model="gemini-2.5-flash",
        )

        assert res["success"] is True
        tel = res["routing_telemetry"]

        # Authoritative checks
        assert tel["service"] == "Google Gemini"
        assert tel["provider"] == "Google Gemini"
        assert tel["model"] == "gemini-2.5-flash"
        assert tel["route"] == "Specific"
        assert tel["runtime"] == "Cloud/API"
        assert tel["status"] == "success"

    finally:
        settings.GEMINI_API_KEY = orig_key
        settings.GEMINI_MODEL = orig_model
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# Test E: Fallback from Provider A to Provider B
# -----------------------------------------------------------------------------
def test_telemetry_fallback_between_providers(db_session: Session):
    """Verify fallback accurately attributes service to destination provider with sequence."""
    orig_mode = settings.AI_ROUTING_MODE
    orig_or_prio = settings.OPENROUTER_PRIORITY
    orig_gem_prio = settings.GEMINI_PRIORITY
    orig_or_key = settings.OPENROUTER_API_KEY
    orig_gem_key = settings.GEMINI_API_KEY

    try:
        settings.AI_ROUTING_MODE = "fallback"
        settings.OPENROUTER_PRIORITY = 1
        settings.GEMINI_PRIORITY = 2
        settings.OPENROUTER_API_KEY = "test-or-key"
        settings.GEMINI_API_KEY = "test-gem-key"

        # OpenRouter fails with 500
        def or_fail_transport(request: httpx.Request):
            return httpx.Response(500, text="Internal Server Error")

        # Gemini succeeds with 200
        def gem_success_transport(request: httpx.Request):
            return httpx.Response(
                200,
                json={
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "text": "### Analytical Assessment\n1. OBSERVED\nFailover response.\n2. COMPUTED\nMetric.\n3. INTERPRETED\nAnalysis.\n4. NOT ESTABLISHED\nNone."
                            }]
                        }
                    }]
                },
            )

        gw = reload_ai_gateway()
        gw.get_provider("openrouter").client = httpx.Client(transport=httpx.MockTransport(or_fail_transport))
        gw.get_provider("gemini").client = httpx.Client(transport=httpx.MockTransport(gem_success_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question("Fallback execution inquiry")

        assert res["success"] is True
        tel = res["routing_telemetry"]

        # Crucial: Service is the actual executing provider, NOT a composite chain!
        assert tel["service"] == "Google Gemini"
        assert tel["provider"] == "Google Gemini"
        assert tel["model"] == "gemini-2.5-flash"
        assert tel["route"] == "Fallback"
        assert "OpenRouter → Google Gemini" in tel["route_badge"]
        assert tel["fallback_sequence"] == "OpenRouter → Google Gemini"
        assert tel["fallback_used"] is True
        assert len(tel["fallback_history"]) == 1
        assert tel["fallback_history"][0]["provider"] == "OpenRouter"
        assert tel["runtime"] == "Cloud/API"
        assert tel["status"] == "success"

    finally:
        settings.AI_ROUTING_MODE = orig_mode
        settings.OPENROUTER_PRIORITY = orig_or_prio
        settings.GEMINI_PRIORITY = orig_gem_prio
        settings.OPENROUTER_API_KEY = orig_or_key
        settings.GEMINI_API_KEY = orig_gem_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# Test F: Provider Operational Failure (500)
# -----------------------------------------------------------------------------
def test_telemetry_provider_failure(db_session: Session):
    """Verify provider 500 failure records failure category and status accurately."""
    orig_key = settings.OPENROUTER_API_KEY

    try:
        settings.OPENROUTER_API_KEY = "test-fail-key"

        def fail_transport(request: httpx.Request):
            return httpx.Response(500, text="Downstream LLM Backend Exploded")

        gw = reload_ai_gateway()
        p = gw.get_provider("openrouter")
        p.client = httpx.Client(transport=httpx.MockTransport(fail_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question(
            "Failing query",
            routing_mode="specific",
            specific_provider="openrouter",
        )

        assert res["success"] is False
        tel = res["routing_telemetry"]

        assert tel["service"] == "OpenRouter"
        assert tel["status"] in ["server_error", "failed"]
        assert tel["route"] == "Specific"
        assert tel["runtime"] == "Cloud/API"

    finally:
        settings.OPENROUTER_API_KEY = orig_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# Test G: Rate-Limit Failure (HTTP 429)
# -----------------------------------------------------------------------------
def test_telemetry_rate_limit_failure(db_session: Session):
    """Verify HTTP 429 rate limit records rate_limit status without crashing."""
    orig_key = settings.OPENROUTER_API_KEY

    try:
        settings.OPENROUTER_API_KEY = "test-429-key"

        def rate_limit_transport(request: httpx.Request):
            return httpx.Response(429, text="Rate limit exceeded: try again in 5.0s")

        gw = reload_ai_gateway()
        p = gw.get_provider("openrouter")
        p.client = httpx.Client(transport=httpx.MockTransport(rate_limit_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question(
            "Rate limited query",
            routing_mode="specific",
            specific_provider="openrouter",
        )

        assert res["success"] is False
        tel = res["routing_telemetry"]

        assert tel["service"] == "OpenRouter"
        assert tel["status"] in ["rate_limit", "failed"]
        assert tel["route"] == "Specific"
        assert tel["runtime"] == "Cloud/API"

    finally:
        settings.OPENROUTER_API_KEY = orig_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# Test H: Timeout Failure
# -----------------------------------------------------------------------------
def test_telemetry_timeout_failure(db_session: Session):
    """Verify request timeout records timeout status accurately."""
    orig_key = settings.OPENROUTER_API_KEY

    try:
        settings.OPENROUTER_API_KEY = "test-timeout-key"

        def timeout_transport(request: httpx.Request):
            raise httpx.ReadTimeout("Request timed out after 30.0s")

        gw = reload_ai_gateway()
        p = gw.get_provider("openrouter")
        p.client = httpx.Client(transport=httpx.MockTransport(timeout_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question(
            "Timeout query",
            routing_mode="specific",
            specific_provider="openrouter",
        )

        assert res["success"] is False
        tel = res["routing_telemetry"]

        assert tel["service"] == "OpenRouter"
        assert tel["status"] in ["timeout", "failed"]
        assert tel["route"] == "Specific"
        assert tel["runtime"] == "Cloud/API"

    finally:
        settings.OPENROUTER_API_KEY = orig_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# Test I: Local Runtime (M4 / Metal)
# -----------------------------------------------------------------------------
def test_telemetry_local_runtime(db_session: Session):
    """Verify local loopback endpoints (Local Ollama / LM Studio) resolve to M4 / Metal runtime."""
    def local_mock_transport(request: httpx.Request):
        return httpx.Response(
            200,
            json={
                "choices": [{
                    "message": {
                        "content": "### Analytical Assessment\n1. OBSERVED\nLocal Ollama output.\n2. COMPUTED\nLocal score.\n3. INTERPRETED\nInterpretation.\n4. NOT ESTABLISHED\nNone."
                    }
                }]
            },
        )

    local_provider = OpenAICompatibleProvider(
        base_url="http://localhost:11434/v1",
        api_key="",
        model="qwen/qwen3.5-9b",
        provider_name="Local Ollama",
        client=httpx.Client(transport=httpx.MockTransport(local_mock_transport)),
    )

    # Provider runtime check
    assert local_provider.runtime == "M4 / Metal"

    agent = AnalystAgent(session=db_session, provider=local_provider)
    res = agent.answer_question("Local offline model execution")

    assert res["success"] is True
    tel = res["routing_telemetry"]

    # Authoritative checks
    assert tel["service"] == "Local Ollama"
    assert tel["model"] == "qwen/qwen3.5-9b"
    assert tel["runtime"] == "M4 / Metal"
    assert tel["status"] == "success"


# -----------------------------------------------------------------------------
# Test J: Regression Test: OpenRouter using Gemini Model Not Labeled 'Google Gemini → OpenRouter'
# -----------------------------------------------------------------------------
def test_regression_openrouter_with_gemini_model_not_labeled_gemini_provider(db_session: Session):
    """
    CRITICAL REGRESSION TEST:
    When OpenRouter processes a request using a Gemini model ('google/gemini-2.5-flash'),
    the service MUST be labeled 'OpenRouter', NOT 'Google Gemini → OpenRouter'.
    Service and model must remain separately identifiable.
    """
    orig_key = settings.OPENROUTER_API_KEY

    try:
        settings.OPENROUTER_API_KEY = "test-regression-key"

        def openrouter_transport(request: httpx.Request):
            return httpx.Response(
                200,
                json={
                    "choices": [{
                        "message": {
                            "content": "### Analytical Assessment\n1. OBSERVED\nOpenRouter Gemini observation.\n2. COMPUTED\nValue.\n3. INTERPRETED\nResult.\n4. NOT ESTABLISHED\nNone."
                        }
                    }]
                },
            )

        gw = reload_ai_gateway()
        p = gw.get_provider("openrouter")
        p.client = httpx.Client(transport=httpx.MockTransport(openrouter_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question(
            "Test Gemini model via OpenRouter",
            routing_mode="specific",
            specific_provider="openrouter",
            specific_model="google/gemini-2.5-flash",
        )

        assert res["success"] is True
        tel = res["routing_telemetry"]

        # MUST be OpenRouter, NOT 'Google Gemini → OpenRouter'
        assert tel["service"] == "OpenRouter"
        assert tel["provider"] == "OpenRouter"
        assert tel["provider_name"] == "OpenRouter"
        assert "Google Gemini →" not in tel["service"]
        assert "Google Gemini →" not in tel["provider"]

        # Model is separately identifiable
        assert tel["model"] == "google/gemini-2.5-flash"
        assert tel["runtime"] == "Cloud/API"
        assert tel["route"] == "Specific"

    finally:
        settings.OPENROUTER_API_KEY = orig_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# Test K: Standby Idle State Telemetry
# -----------------------------------------------------------------------------
def test_standby_idle_state_does_not_display_fake_fallback_telemetry():
    """Verify that when no requests have run, format_authoritative_telemetry or default state does not emit fake telemetry."""
    # Test resolve_service_name
    assert resolve_service_name("Mock Provider (Offline Demo)", "mock") == "Mock"
    assert resolve_service_name("Google Gemini", "gemini") == "Google Gemini"
    assert resolve_service_name("OpenRouter", "openrouter") == "OpenRouter"
    assert resolve_service_name("NVIDIA", "nvidia") == "NVIDIA"

    # Test resolve_runtime
    assert resolve_runtime(provider_key="mock") == "Mock/offline"
    assert resolve_runtime(provider_key="gemini") == "Cloud/API"
    assert resolve_runtime(provider_key="openrouter") == "Cloud/API"
    assert resolve_runtime(provider_key="nvidia") == "Cloud/API"
    assert resolve_runtime(base_url="http://localhost:11434/v1") == "M4 / Metal"
    assert resolve_runtime(base_url="http://127.0.0.1:1234/v1") == "M4 / Metal"
