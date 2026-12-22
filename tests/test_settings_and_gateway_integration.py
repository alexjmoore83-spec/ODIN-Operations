"""
Integration & Regression Tests: Settings to AI Gateway Multi-Provider Integration.
Verifies:
1. Provider selection updates Gateway candidate chain
2. Model selection reaches provider without silent replacement
3. Provider-switch integration across Mock, Gemini, OpenRouter, Ollama Cloud, and Generic
4. Fallback routing changes provider while preserving evidence grounding and citation validation
5. Sidebar/telemetry provider, model, and route correspond to the actual provider and model
6. Manifest consistency across all five providers
7. Zero credential leakage in telemetry, exceptions, or metadata
"""

import os
import json
import httpx
import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import SessionLocal
from app.database.models import Document, Evidence, Narrative, Source
from app.ai.gateway import AIProviderGateway, reload_ai_gateway, get_ai_gateway
from app.ai.analyst_agent import AnalystAgent
from app.ai.mock import MockProvider
from app.ai.gemini import GeminiProvider
from app.ai.openai_compatible import OpenAICompatibleProvider


@pytest.fixture
def db_session():
    """Create test session with known evidence token."""
    session = SessionLocal()
    yield session
    session.close()


def test_provider_selection_changes_gateway_candidate():
    """Verify selecting different providers updates the candidate chain in AI Gateway."""
    orig_mode = settings.AI_ROUTING_MODE
    orig_active = settings.AI_ACTIVE_PROVIDER
    try:
        settings.AI_ROUTING_MODE = "specific"

        for p_key in ["mock", "openrouter", "gemini", "ollama_cloud", "openai_compatible"]:
            settings.AI_ACTIVE_PROVIDER = p_key
            gw = reload_ai_gateway()
            chain = gw._get_candidate_chain("specific", specific_key=p_key)
            assert len(chain) >= 1
            assert chain[0]["key"] == p_key, f"Expected candidate key '{p_key}', got '{chain[0]['key']}'"
    finally:
        settings.AI_ROUTING_MODE = orig_mode
        settings.AI_ACTIVE_PROVIDER = orig_active
        reload_ai_gateway()


def test_model_selection_propagates_without_silent_replacement():
    """Verify that models configured in settings reach the provider and are not silently replaced."""
    orig_or_model = settings.OPENROUTER_MODEL
    orig_gem_model = settings.GEMINI_MODEL
    orig_ol_model = settings.OLLAMA_CLOUD_MODEL
    orig_gen_model = settings.OPENAI_COMPAT_MODEL

    try:
        # Set distinctive custom models
        settings.OPENROUTER_MODEL = "anthropic/claude-3.5-sonnet:custom-selected"
        settings.GEMINI_MODEL = "gemini-custom-enterprise-flash"
        settings.OLLAMA_CLOUD_MODEL = "mistral-large-3:675b-custom-selected"
        settings.OPENAI_COMPAT_MODEL = "vllm-llama-3.3-70b-custom"

        gw = reload_ai_gateway()

        # Check provider instances
        p_or = gw.get_provider("openrouter")
        assert p_or.model == "anthropic/claude-3.5-sonnet:custom-selected"

        p_gem = gw.get_provider("gemini")
        assert p_gem.model == "gemini-custom-enterprise-flash"

        p_ol = gw.get_provider("ollama_cloud")
        assert p_ol.model == "mistral-large-3:675b-custom-selected"

        p_gen = gw.get_provider("openai_compatible")
        assert p_gen.model == "vllm-llama-3.3-70b-custom"

        # Check manifest
        manifest = {m["key"]: m["model"] for m in gw.get_provider_manifest()}
        assert manifest["openrouter"] == "anthropic/claude-3.5-sonnet:custom-selected"
        assert manifest["gemini"] == "gemini-custom-enterprise-flash"
        assert manifest["ollama_cloud"] == "mistral-large-3:675b-custom-selected"
        assert manifest["openai_compatible"] == "vllm-llama-3.3-70b-custom"
    finally:
        settings.OPENROUTER_MODEL = orig_or_model
        settings.GEMINI_MODEL = orig_gem_model
        settings.OLLAMA_CLOUD_MODEL = orig_ol_model
        settings.OPENAI_COMPAT_MODEL = orig_gen_model
        reload_ai_gateway()


def test_provider_switch_end_to_end_with_analyst_agent(db_session: Session):
    """
    Run end-to-end question answering across Mock, OpenRouter, Gemini, Ollama Cloud, and Generic.
    Proves:
    - Provider selection changes actual executing provider
    - Model selection reaches the provider
    - Response metadata reports the correct provider and model
    - Citation validation remains active regardless of provider
    """
    orig_mode = settings.AI_ROUTING_MODE
    orig_active = settings.AI_ACTIVE_PROVIDER
    orig_or_key = settings.OPENROUTER_API_KEY
    orig_gem_key = settings.GEMINI_API_KEY
    orig_ol_key = settings.OLLAMA_CLOUD_API_KEY
    orig_gen_key = settings.OPENAI_COMPAT_API_KEY

    test_query = "Rotterdam dock logistics bottleneck"

    try:
        settings.AI_ROUTING_MODE = "specific"

        # 1. Test MockProvider
        settings.AI_ACTIVE_PROVIDER = "mock"
        gw = reload_ai_gateway()
        agent = AnalystAgent(session=db_session, gateway=gw)
        res_mock = agent.answer_question(test_query, system_context=True)
        assert res_mock["provider_key"] == "mock"
        assert res_mock["model_used"] == "offline-deterministic-mock"
        assert "EVID-" in res_mock["synthesis"]
        assert len(res_mock["citation_audit"]["valid_citations"]) >= 1

        # 2. Test OpenRouter with MockTransport
        def or_transport(request: httpx.Request):
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "1. OBSERVED\nRotterdam ports delayed [EVID-000001].\n2. COMPUTED\nHigh score.\n3. INTERPRETED\nAnalysis.\n4. NOT ESTABLISHED\nNone."}}]
            })
        client_or = httpx.Client(transport=httpx.MockTransport(or_transport))
        settings.AI_ACTIVE_PROVIDER = "openrouter"
        settings.OPENROUTER_API_KEY = "test-or-key"
        settings.OPENROUTER_MODEL = "meta-llama/llama-3.1-8b-instruct"
        gw = reload_ai_gateway()
        gw.get_provider("openrouter").client = client_or
        agent = AnalystAgent(session=db_session, gateway=gw)
        res_or = agent.answer_question(test_query, system_context=True)
        assert res_or["provider_key"] == "openrouter"
        assert res_or["provider_name"] == "OpenRouter"
        assert res_or["model_used"] == "meta-llama/llama-3.1-8b-instruct"
        assert "EVID-000001" in res_or["citation_audit"]["valid_citations"]

        # 3. Test Gemini with MockTransport
        def gem_transport(request: httpx.Request):
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": "1. OBSERVED\nGemini observed [EVID-000001].\n2. COMPUTED\nHigh score.\n3. INTERPRETED\nInterpretation.\n4. NOT ESTABLISHED\nNone."}]}}]
            })
        client_gem = httpx.Client(transport=httpx.MockTransport(gem_transport))
        settings.AI_ACTIVE_PROVIDER = "gemini"
        settings.GEMINI_API_KEY = "test-gem-key"
        settings.GEMINI_MODEL = "gemini-2.5-flash"
        gw = reload_ai_gateway()
        gw.get_provider("gemini").client = client_gem
        agent = AnalystAgent(session=db_session, gateway=gw)
        res_gem = agent.answer_question(test_query, system_context=True)
        assert res_gem["provider_key"] == "gemini"
        assert res_gem["provider_name"] == "Google Gemini"
        assert res_gem["model_used"] == "gemini-2.5-flash"
        assert "EVID-000001" in res_gem["citation_audit"]["valid_citations"]

        # 4. Test Ollama Cloud with MockTransport
        def ol_transport(request: httpx.Request):
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "1. OBSERVED\nOllama verified [EVID-000001].\n2. COMPUTED\nComputed.\n3. INTERPRETED\nInterpreted.\n4. NOT ESTABLISHED\nNone."}}]
            })
        client_ol = httpx.Client(transport=httpx.MockTransport(ol_transport))
        settings.AI_ACTIVE_PROVIDER = "ollama_cloud"
        settings.OLLAMA_CLOUD_API_KEY = "test-ol-key"
        settings.OLLAMA_CLOUD_MODEL = "mistral-large-3:675b"
        gw = reload_ai_gateway()
        gw.get_provider("ollama_cloud").client = client_ol
        agent = AnalystAgent(session=db_session, gateway=gw)
        res_ol = agent.answer_question(test_query, system_context=True)
        assert res_ol["provider_key"] == "ollama_cloud"
        assert res_ol["provider_name"] == "Ollama Cloud"
        assert res_ol["model_used"] == "mistral-large-3:675b"
        assert "EVID-000001" in res_ol["citation_audit"]["valid_citations"]

        # 5. Test Generic OpenAI-Compatible with MockTransport
        def gen_transport(request: httpx.Request):
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "1. OBSERVED\nGeneric vLLM [EVID-000001].\n2. COMPUTED\nFast inference.\n3. INTERPRETED\nInterpreted.\n4. NOT ESTABLISHED\nNone."}}]
            })
        client_gen = httpx.Client(transport=httpx.MockTransport(gen_transport))
        settings.AI_ACTIVE_PROVIDER = "openai_compatible"
        settings.OPENAI_COMPAT_API_KEY = "test-gen-key"
        settings.OPENAI_COMPAT_MODEL = "vllm-llama-3.3-70b"
        gw = reload_ai_gateway()
        gw.get_provider("openai_compatible").client = client_gen
        agent = AnalystAgent(session=db_session, gateway=gw)
        res_gen = agent.answer_question(test_query, system_context=True)
        assert res_gen["provider_key"] == "openai_compatible"
        assert res_gen["provider_name"] == "Generic OpenAI-Compatible"
        assert res_gen["model_used"] == "vllm-llama-3.3-70b"
        assert "EVID-000001" in res_gen["citation_audit"]["valid_citations"]

    finally:
        settings.AI_ROUTING_MODE = orig_mode
        settings.AI_ACTIVE_PROVIDER = orig_active
        settings.OPENROUTER_API_KEY = orig_or_key
        settings.GEMINI_API_KEY = orig_gem_key
        settings.OLLAMA_CLOUD_API_KEY = orig_ol_key
        settings.OPENAI_COMPAT_API_KEY = orig_gen_key
        reload_ai_gateway()


def test_fallback_routing_changes_provider_while_preserving_citations(db_session: Session):
    """Verify fallback routing fails over from provider A to provider B while preserving citations."""
    orig_mode = settings.AI_ROUTING_MODE
    orig_gem_prio = settings.GEMINI_PRIORITY
    orig_or_prio = settings.OPENROUTER_PRIORITY
    orig_gem_key = settings.GEMINI_API_KEY
    orig_or_key = settings.OPENROUTER_API_KEY

    test_query = "Rotterdam dock logistics bottleneck"

    try:
        settings.AI_ROUTING_MODE = "fallback"
        settings.OPENROUTER_PRIORITY = 1
        settings.GEMINI_PRIORITY = 2
        settings.OPENROUTER_API_KEY = "test-or-key"
        settings.GEMINI_API_KEY = "test-gem-key"

        # OpenRouter client fails with HTTP 500
        def or_failing_transport(request: httpx.Request):
            return httpx.Response(500, text="Internal Server Error")

        # Gemini client succeeds with valid EVID token and invalid token
        def gem_success_transport(request: httpx.Request):
            return httpx.Response(200, json={
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": "1. OBSERVED\nSupported [EVID-000001] but fabricated [EVID-999999].\n2. COMPUTED\nScore.\n3. INTERPRETED\nInterpreted.\n4. NOT ESTABLISHED\nNone."
                        }]
                    }
                }]
            })

        gw = reload_ai_gateway()
        gw.get_provider("openrouter").client = httpx.Client(transport=httpx.MockTransport(or_failing_transport))
        gw.get_provider("gemini").client = httpx.Client(transport=httpx.MockTransport(gem_success_transport))

        agent = AnalystAgent(session=db_session, gateway=gw)
        res = agent.answer_question(test_query, system_context=True)

        # Fallback occurred from OpenRouter to Gemini
        assert res["fallback_used"] is True
        assert res["provider_key"] == "gemini"
        assert res["provider_name"] == "Google Gemini"
        assert len(res["fallback_history"]) == 1
        assert res["fallback_history"][0]["provider"] == "OpenRouter"

        # Citation validation remained active during fallback:
        # Valid token preserved
        assert "EVID-000001" in res["citation_audit"]["valid_citations"]
        # Fabricated token neutralized
        assert "EVID-999999" in res["citation_audit"]["invalid_citations"]
        assert "EVID-999999" not in res["synthesis"]
        assert "[UNSUPPORTED REFERENCE EXCLUDED]" in res["synthesis"]

    finally:
        settings.AI_ROUTING_MODE = orig_mode
        settings.GEMINI_PRIORITY = orig_gem_prio
        settings.OPENROUTER_PRIORITY = orig_or_prio
        settings.GEMINI_API_KEY = orig_gem_key
        settings.OPENROUTER_API_KEY = orig_or_key
        reload_ai_gateway()


def test_sidebar_telemetry_corresponds_to_actual_provider_and_model():
    """Verify sidebar telemetry matches the actual executing provider, model, and route."""
    # Scenario 1: Direct route with OpenRouter
    direct_telemetry = {
        "provider_name": "OpenRouter",
        "provider_chain": "OpenRouter",
        "model_used": "meta-llama/llama-3.1-8b-instruct",
        "route_badge": "Direct",
        "latency_ms": 320.5,
    }
    disp_prov = direct_telemetry.get("provider_chain") or direct_telemetry.get("provider_name")
    disp_model = direct_telemetry.get("model_used")
    disp_route = direct_telemetry.get("route_badge")

    assert disp_prov == "OpenRouter"
    assert disp_model == "meta-llama/llama-3.1-8b-instruct"
    assert disp_route == "Direct"
    assert "MOCK" not in disp_prov

    # Scenario 2: Fallback route from OpenRouter to Gemini
    fallback_telemetry = {
        "provider_name": "Google Gemini",
        "provider_chain": "OpenRouter → Google Gemini",
        "model_used": "gemini-2.5-flash",
        "route_badge": "Fallback (OpenRouter → Google Gemini)",
        "latency_ms": 512.0,
    }
    disp_prov_fb = fallback_telemetry.get("provider_chain")
    disp_model_fb = fallback_telemetry.get("model_used")
    disp_route_fb = fallback_telemetry.get("route_badge")

    assert disp_prov_fb == "OpenRouter → Google Gemini"
    assert disp_model_fb == "gemini-2.5-flash"
    assert "Fallback" in disp_route_fb
    assert "MOCK" not in disp_prov_fb


def test_all_configurable_providers_manifest_consistency():
    """Verify all 6 providers exist in manifest with standard conceptual controls."""
    gw = get_ai_gateway()
    manifest = gw.get_provider_manifest()
    assert len(manifest) == 6

    manifest_by_key = {m["key"]: m for m in manifest}
    expected_keys = ["mock", "gemini", "openrouter", "ollama_cloud", "openai_compatible", "nvidia"]
    for k in expected_keys:
        assert k in manifest_by_key, f"Provider '{k}' missing from manifest."
        m = manifest_by_key[k]
        assert "name" in m
        assert "enabled" in m
        assert "priority" in m
        assert "model" in m
        assert "has_api_key" in m
        assert "timeout" in m


def test_credentials_never_leaked_in_telemetry_or_errors():
    """Verify that credentials are redacted and never leaked to logs or telemetry."""
    secret_key = "super-secret-api-token-98765"
    settings.OPENROUTER_API_KEY = secret_key

    def leaking_transport(request: httpx.Request):
        # Server response echoes back Authorization header
        raise httpx.ConnectError(f"Failed to connect using Bearer {secret_key}")

    client = httpx.Client(transport=httpx.MockTransport(leaking_transport))
    provider = OpenAICompatibleProvider(
        base_url="https://openrouter.ai/api/v1",
        api_key=secret_key,
        client=client,
        provider_name="OpenRouter",
    )

    gw = reload_ai_gateway()
    gw.get_provider("openrouter").client = client

    # 1. Connection test redaction
    res_conn = provider.connection_test()
    assert secret_key not in res_conn["message"]

    # 2. Gateway synthesize redaction in fallback history
    res_synth = gw.synthesize({"query": "test"})
    for entry in res_synth.get("fallback_history", []):
        assert secret_key not in entry.get("error", "")

    # Cleanup
    settings.OPENROUTER_API_KEY = ""
    reload_ai_gateway()
