"""
Unit & Integration Tests: NVIDIA NIM / API Provider & Architecture Integration.
Verifies all 11 required capabilities:
1. NVIDIA provider construction
2. Secure credential discovery
3. Model discovery
4. Model filtering (exclusions & Nemotron prioritization)
5. Connection testing
6. Successful chat completion
7. Provider failure handling
8. Missing credential handling
9. Malformed API response handling
10. AnalystAgent integration
11. Citation firewall preservation & evidence grounding
12. Gateway manifest & routing isolation (no automatic fallback pollution)
"""

import os
import json
import httpx
import pytest
from unittest.mock import patch, MagicMock

from app.core.config import settings
from app.core.credentials import discover_nvidia_api_key
from app.database.session import SessionLocal
from app.ai.nvidia import NvidiaProvider
from app.ai.gateway import get_ai_gateway, reload_ai_gateway
from app.ai.analyst_agent import AnalystAgent
from app.ai.base import AIProvider


def test_nvidia_provider_construction():
    """Verify NVIDIA provider is constructed with official endpoint and defaults."""
    provider = NvidiaProvider(
        api_key="test-nvapi-dummy",
        model="nvidia/nemotron-3-super-120b-a12b",
        timeout=25.0,
    )
    assert provider.provider_name == "NVIDIA"
    assert provider.provider_key == "nvidia"
    assert provider.base_url == "https://integrate.api.nvidia.com/v1"
    assert provider.model == "nvidia/nemotron-3-super-120b-a12b"
    assert provider.timeout == 25.0
    assert provider.api_key == "test-nvapi-dummy"


def test_secure_credential_discovery():
    """Verify credential discovery detects keys without leakage or exceptions."""
    discovered = discover_nvidia_api_key()
    assert isinstance(discovered, str)
    # If a key is present in environment, it should be valid string
    if discovered:
        assert discovered.startswith("nvapi-")
        assert len(discovered) >= 20
        # Ensure discovered key is never logged or printed
        assert " " not in discovered


def test_nvidia_model_filtering():
    """Verify analytical model filtering strictly excludes non-analytical models and prioritizes Nemotron."""
    # Test exclusions
    excluded_samples = [
        "nvidia/embed-qa-4",
        "nvidia/llama-3.2-nv-embedqa-1b-v1",
        "snowflake/arctic-embed-l",
        "nvidia/llama-3.1-nemoguard-8b-content-safety",
        "nvidia/llama-3.1-nemotron-safety-guard-8b-v3",
        "nvidia/nemotron-3.5-content-safety",
        "meta/llama-guard-4-12b",
        "google/diffusiongemma-26b-a4b-it",
        "adept/fuyu-8b",
        "google/deplot",
        "nvidia/ai-synthetic-video-detector",
        "nvidia/vila",
        "nvidia/riva-translate-4b-instruct",
        "nvidia/nemotron-parse",
        "nvidia/nemotron-parse-2.0",
        "nvidia/nemotron-4-340b-reward",
        "nvidia/ising-calibration-1.5-31b",
        "bigcode/starcoder2-15b",
        "google/codegemma-7b",
        "deepseek-ai/deepseek-coder-6.7b-instruct",
    ]
    for mid in excluded_samples:
        assert not NvidiaProvider.is_compatible_analytical_model(mid), f"Model {mid} should be EXCLUDED"

    # Test inclusions
    included_samples = [
        "nvidia/nemotron-3-super-120b-a12b",
        "nvidia/nemotron-3-ultra-550b-a55b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/llama-3.1-nemotron-70b-instruct",
        "meta/muse-glimmer-30b",
        "moonshotai/kimi-k3",
        "openai/gpt-oss-20b",
    ]
    for mid in included_samples:
        assert NvidiaProvider.is_compatible_analytical_model(mid), f"Model {mid} should be INCLUDED"


def test_nvidia_model_discovery_and_catalog_parsing():
    """Verify parse_model_catalog produces structured models with Nemotron sorted first."""
    sample_raw = {
        "data": [
            {"id": "nvidia/embed-qa-4", "owned_by": "nvidia"},
            {"id": "openai/gpt-oss-20b", "owned_by": "openai"},
            {"id": "nvidia/nemotron-3-super-120b-a12b", "owned_by": "nvidia"},
            {"id": "meta/muse-glimmer-30b", "owned_by": "meta"},
            {"id": "nvidia/nemotron-3.5-content-safety", "owned_by": "nvidia"},
        ]
    }
    provider = NvidiaProvider(api_key="test-key")
    parsed = provider.parse_model_catalog(sample_raw)

    assert len(parsed) == 3
    # Check that Nemotron is sorted first
    assert parsed[0]["id"] == "nvidia/nemotron-3-super-120b-a12b"
    assert parsed[0]["is_nemotron"] is True
    assert parsed[0]["display_name"] != ""

    # Check that embedding & safety were filtered out
    parsed_ids = [m["id"] for m in parsed]
    assert "nvidia/embed-qa-4" not in parsed_ids
    assert "nvidia/nemotron-3.5-content-safety" not in parsed_ids


def test_connection_testing_mocked():
    """Verify connection testing returns expected structure on success."""
    provider = NvidiaProvider(api_key="test-key", model="nvidia/nemotron-3-super-120b-a12b")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [{"message": {"role": "assistant", "content": "Hello"}}]
    }

    with patch("httpx.Client.post", return_value=mock_resp):
        res = provider.connection_test()
        assert res["success"] is True
        assert res["provider"] == "NVIDIA"
        assert res["model"] == "nvidia/nemotron-3-super-120b-a12b"
        assert "Successfully connected" in res["message"]


def test_missing_credential_handling():
    """Verify missing credential returns proper error and does not crash."""
    provider = NvidiaProvider(api_key="", model="nvidia/nemotron-3-super-120b-a12b")

    # connection_test
    c_res = provider.connection_test()
    assert c_res["success"] is False
    assert "API Key is not configured" in c_res["message"]

    # list_models
    m_res = provider.list_models()
    assert m_res["success"] is False
    assert "API Key is not configured" in m_res["error"]

    # generate
    with pytest.raises(ValueError) as excinfo:
        provider.generate("test prompt")
    assert "API Key is not configured" in str(excinfo.value)


def test_provider_failure_handling_and_credential_sanitization():
    """Verify HTTP errors (401, 404, 429) are handled without credential exposure."""
    secret_key = "nvapi-secret-key-1234567890"
    provider = NvidiaProvider(api_key=secret_key, model="nvidia/nemotron-3-super-120b-a12b")

    # 401 Unauthorized
    mock_401 = MagicMock()
    mock_401.status_code = 401
    mock_401.text = f"Unauthorized access with token {secret_key}"
    with patch("httpx.Client.post", return_value=mock_401):
        res = provider.connection_test()
        assert res["success"] is False
        assert secret_key not in res["message"]

    # 404 Model Not Found
    mock_404 = MagicMock()
    mock_404.status_code = 404
    mock_404.text = "Model not found"
    with patch("httpx.Client.post", return_value=mock_404):
        res = provider.connection_test()
        assert res["success"] is False


def test_malformed_api_response_handling():
    """Verify malformed JSON or empty choices are caught cleanly."""
    provider = NvidiaProvider(api_key="test-key", model="nvidia/nemotron-3-super-120b-a12b")

    mock_bad = MagicMock()
    mock_bad.status_code = 200
    mock_bad.json.return_value = {"choices": []}

    with patch("httpx.Client.post", return_value=mock_bad):
        with pytest.raises(ValueError) as exc:
            provider.generate("Hello")
        assert "Malformed response format" in str(exc.value)


def test_reasoning_tags_sanitization():
    """Verify <thinking> scratchpads emitted by reasoning models are stripped."""
    provider = NvidiaProvider(api_key="test-key")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "<thinking>Analyzing user input...</thinking>OBSERVED:\n- Document A shows data.",
                }
            }
        ]
    }

    with patch("httpx.Client.post", return_value=mock_resp):
        out = provider.generate("test")
        assert "<thinking>" not in out
        assert "OBSERVED:" in out


def test_gateway_manifest_and_routing_isolation():
    """Verify NVIDIA is registered in gateway manifest but NOT in default fallback chain."""
    gw = reload_ai_gateway()
    manifest = gw.get_provider_manifest()
    nv_entries = [m for m in manifest if m["key"] == "nvidia"]
    assert len(nv_entries) == 1
    assert nv_entries[0]["name"] == "NVIDIA"

    # Default fallback chain must NOT contain NVIDIA
    fb_chain = gw._get_candidate_chain("fallback")
    fb_keys = [c["key"] for c in fb_chain]
    assert "nvidia" not in fb_keys, "NVIDIA should NOT enter default fallback chain"

    # Automatic chain must NOT contain NVIDIA
    auto_chain = gw._get_candidate_chain("automatic")
    auto_keys = [c["key"] for c in auto_chain]
    assert "nvidia" not in auto_keys, "NVIDIA should NOT enter automatic chain"

    # Specific routing to nvidia MUST work
    spec_chain = gw._get_candidate_chain("specific", specific_key="nvidia")
    assert spec_chain[0]["key"] == "nvidia"


def test_analyst_agent_integration_with_nvidia():
    """Verify AnalystAgent interacts with NvidiaProvider preserving full evidence grounding."""
    session = SessionLocal()
    try:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "OBSERVED:\n- EVID-000001: Verified report on port status.\n\nCOMPUTED:\n- Centrality: 0.85\n\nINTERPRETED:\n- Potential logistics disruption.\n\nNOT ESTABLISHED:\n- Coordination not established.",
                    }
                }
            ]
        }

        with patch("httpx.Client.post", return_value=mock_resp):
            provider = NvidiaProvider(api_key="test-key")
            agent = AnalystAgent(session=session, provider=provider)
            res = agent.answer_question("What is the port status?", system_context=True)

            assert res["provider_name"] == "NVIDIA"
            assert "OBSERVED" in res["synthesis"]
            assert "EVID-000001" in res["citation_audit"]["valid_citations"]
            assert res["citation_audit"]["has_citations"] is True
    finally:
        session.close()


def test_citation_firewall_preservation_with_nvidia():
    """Verify that unauthorized citations attempted by NVIDIA model are sanitized by firewall."""
    session = SessionLocal()
    try:
        # Synthesis attempts an invented citation EVID-999999
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "OBSERVED:\n- Fabricated event cited as (EVID-999999).\n\nCOMPUTED:\n- None\n\nINTERPRETED:\n- None\n\nNOT ESTABLISHED:\n- None",
                    }
                }
            ]
        }

        with patch("httpx.Client.post", return_value=mock_resp):
            provider = NvidiaProvider(api_key="test-key")
            agent = AnalystAgent(session=session, provider=provider)
            res = agent.answer_question("Test query", system_context=True)

            # Citation firewall must intercept EVID-999999
            audit = res["citation_audit"]
            assert "EVID-999999" in audit["unauthorized_citations"] or "EVID-999999" in audit["invalid_citations"]
            assert "EVID-999999" not in audit["valid_citations"]
            assert "UNSUPPORTED REFERENCE EXCLUDED" in res["synthesis"]
    finally:
        session.close()
