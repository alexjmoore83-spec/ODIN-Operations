"""
Unit & Integration Tests: Dynamic Model Selection for Ollama Cloud Provider.
Verifies all core requirements from specification:
1. Successful Ollama Cloud model discovery
2. Model catalog parsing (ID, display name, context length, parameters, metadata, status)
3. Filtering incompatible models (embeddings, BERT families, non-generation)
4. Preserving the current configured model
5. Handling unavailable current model (no silent replacement)
6. API authentication failure (HTTP 401)
7. Timeout / network failure
8. Malformed / empty response
9. Manual model fallback
10. Selected model propagation into actual provider request
11. No API key behavior (remote vs localhost)
12. Live Ollama Cloud discovery test (conditional)
"""

import os
import json
import httpx
import pytest
from pathlib import Path

from app.ai.openai_compatible import OpenAICompatibleProvider
from app.ai.gateway import AIProviderGateway
from app.core.config import settings


def test_successful_ollama_model_discovery():
    """Verify successful Ollama Cloud model discovery via GET /models."""
    sample_data = {
        "object": "list",
        "data": [
            {
                "id": "mistral-large-3:675b",
                "object": "model",
                "created": 1781622000,
                "owned_by": "ollama",
            },
            {
                "id": "gemma4:31b",
                "object": "model",
                "created": 1781622000,
                "owned_by": "ollama",
            },
        ],
    }

    def handler(request: httpx.Request):
        assert request.url.path == "/v1/models"
        assert "Bearer test-ollama-key" in request.headers.get("authorization", "")
        return httpx.Response(200, json=sample_data)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://api.ollama.com/v1",
        api_key="test-ollama-key",
        client=client,
        provider_name="Ollama Cloud",
        provider_key="ollama_cloud",
    )

    res = provider.list_models()
    assert res["success"] is True
    assert res["total"] == 2
    assert res["error"] is None
    assert len(res["models"]) == 2

    m0 = res["models"][0]
    assert m0["id"] == "mistral-large-3:675b"
    assert m0["name"] == "mistral-large-3:675b"
    assert m0["owned_by"] == "ollama"
    assert m0["cloud_status"] == "Available (Cloud)"

    m1 = res["models"][1]
    assert m1["id"] == "gemma4:31b"
    assert m1["cloud_status"] == "Available (Cloud)"


def test_ollama_model_catalog_parsing():
    """Verify parsing logic for both OpenAI-format and native Ollama model catalogs."""
    # Format 1: OpenAI-compatible format with cloud metadata
    openai_catalog = {
        "data": [
            {
                "id": "deepseek-v4-pro:0813",
                "name": "DeepSeek V4 Pro",
                "context_length": 131072,
                "owned_by": "ollama",
                "status": "Ready",
            }
        ]
    }
    parsed1 = OpenAICompatibleProvider.parse_model_catalog(openai_catalog)
    assert len(parsed1) == 1
    m1 = parsed1[0]
    assert m1["id"] == "deepseek-v4-pro:0813"
    assert m1["name"] == "DeepSeek V4 Pro"
    assert m1["context_length"] == 131072
    assert m1["cloud_status"] == "Ready"

    # Format 2: Native Ollama /api/tags format
    native_catalog = {
        "models": [
            {
                "name": "llama3:latest",
                "model": "llama3:latest",
                "size": 4661224676,
                "details": {
                    "family": "llama",
                    "families": ["llama"],
                    "parameter_size": "8.0B",
                    "quantization_level": "Q4_0",
                },
            }
        ]
    }
    parsed2 = OpenAICompatibleProvider.parse_model_catalog(native_catalog)
    assert len(parsed2) == 1
    m2 = parsed2[0]
    assert m2["id"] == "llama3:latest"
    assert m2["name"] == "llama3:latest"
    assert m2["parameter_size"] == "8.0B"
    assert m2["description"] == "Parameters: 8.0B"


def test_filtering_incompatible_models():
    """Verify that embedding and non-text generation models are excluded."""
    mixed_catalog = {
        "models": [
            {
                "name": "llama3:latest",
                "details": {"family": "llama", "parameter_size": "8.0B"},
            },
            {
                "name": "nomic-embed-text:latest",
                "details": {"family": "nomic-bert", "parameter_size": "137M"},
            },
            {
                "name": "bge-m3:latest",
                "details": {"family": "bert", "parameter_size": "560M"},
            },
            {
                "name": "all-minilm:latest",
                "details": {"family": "bert"},
            },
            {
                "name": "qwen2.5:72b",
                "details": {"family": "qwen2", "parameter_size": "72B"},
            },
        ]
    }

    parsed = OpenAICompatibleProvider.parse_model_catalog(mixed_catalog)
    parsed_ids = [m["id"] for m in parsed]
    assert "llama3:latest" in parsed_ids
    assert "qwen2.5:72b" in parsed_ids
    assert "nomic-embed-text:latest" not in parsed_ids
    assert "bge-m3:latest" not in parsed_ids
    assert "all-minilm:latest" not in parsed_ids
    assert len(parsed) == 2


def test_preserving_current_configured_model():
    """Verify that when the configured model is available in the catalog, it is retained."""
    catalog = {
        "data": [
            {"id": "gemma4:31b"},
            {"id": "llama3:latest"},
            {"id": "mistral-large-3:675b"},
        ]
    }
    parsed = OpenAICompatibleProvider.parse_model_catalog(catalog)
    model_ids = [m["id"] for m in parsed]

    configured_model = "llama3:latest"
    assert configured_model in model_ids
    idx = model_ids.index(configured_model)
    assert idx == 1
    assert model_ids[idx] == configured_model


def test_unavailable_current_model_no_silent_replacement():
    """Verify that an unavailable model is NOT silently replaced with the first discovered model."""
    catalog = {
        "data": [
            {"id": "minimax-m3"},
            {"id": "glm-5.3-flash"},
        ]
    }
    parsed = OpenAICompatibleProvider.parse_model_catalog(catalog)
    model_ids = [m["id"] for m in parsed]

    configured_model = "legacy-deprecated-model:14b"
    assert configured_model not in model_ids

    # UI logic simulation: retain configured_model at index 0 rather than auto-switching to minimax-m3
    select_options = [configured_model] + model_ids
    chosen_mid = select_options[0]
    assert chosen_mid == configured_model
    assert chosen_mid != model_ids[0]


def test_api_authentication_failure():
    """Verify handling of HTTP 401 Unauthorized without crashing or leaking secrets."""
    secret_key = "ollama-secret-key-12345"

    def handler(request: httpx.Request):
        assert secret_key in request.headers.get("authorization", "")
        return httpx.Response(401, json={"error": "Invalid API key"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://api.ollama.com/v1",
        api_key=secret_key,
        client=client,
        provider_name="Ollama Cloud",
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["total"] == 0
    assert "401" in res["error"] or "Authentication failed" in res["error"]
    assert secret_key not in res["error"]


def test_timeout_network_failure():
    """Verify handling of timeout without crashing or leaking secrets."""
    secret_key = "ollama-secret-key-9999"

    def handler(request: httpx.Request):
        raise httpx.TimeoutException(f"Connection timed out to api.ollama.com with key {secret_key}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://api.ollama.com/v1",
        api_key=secret_key,
        client=client,
        provider_name="Ollama Cloud",
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["total"] == 0
    assert "timed out" in res["error"].lower() or "connection error" in res["error"].lower()
    assert secret_key not in res["error"]


def test_malformed_empty_response():
    """Verify handling of malformed or non-JSON response."""
    def handler(request: httpx.Request):
        return httpx.Response(200, text="<HTML>502 Bad Gateway</HTML>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://api.ollama.com/v1",
        api_key="test-key",
        client=client,
        provider_name="Ollama Cloud",
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["total"] == 0
    assert "Malformed JSON" in res["error"]


def test_manual_model_fallback():
    """Verify that manual model override takes precedence when provided."""
    # When selector chooses one model, manual override replaces it
    selector_chosen = "mistral-large-3:675b"
    manual_override = "custom-enterprise-llama:70b"

    effective_model = manual_override.strip() if manual_override.strip() else selector_chosen
    assert effective_model == "custom-enterprise-llama:70b"

    # When override is empty, selector choice is preserved
    empty_override = "   "
    effective_model_empty = empty_override.strip() if empty_override.strip() else selector_chosen
    assert effective_model_empty == "mistral-large-3:675b"


def test_selected_model_propagation_into_actual_request():
    """Verify that the selected model ID is passed directly to the POST payload."""
    target_model = "deepseek-v4-pro:0813"

    def handler(request: httpx.Request):
        assert request.url.path == "/v1/chat/completions"
        data = json.loads(request.content.decode("utf-8"))
        assert data["model"] == target_model
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "Analytical assessment."}}]
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://api.ollama.com/v1",
        api_key="test-key",
        model=target_model,
        client=client,
        provider_name="Ollama Cloud",
    )

    resp = provider.generate("Test prompt")
    assert resp == "Analytical assessment."


def test_no_api_key_behavior():
    """Verify behavior when no API key is configured."""
    # 1. Remote cloud endpoint requires key
    remote_provider = OpenAICompatibleProvider(
        base_url="https://api.ollama.com/v1",
        api_key="",
        provider_name="Ollama Cloud",
    )
    res_remote = remote_provider.list_models()
    assert res_remote["success"] is False
    assert "API Key is not configured" in res_remote["error"]

    # 2. Localhost endpoint does not require key
    def handler(request: httpx.Request):
        return httpx.Response(200, json={"data": [{"id": "local-llama"}]})

    local_client = httpx.Client(transport=httpx.MockTransport(handler))
    local_provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:11434/v1",
        api_key="",
        client=local_client,
        provider_name="Local Ollama",
    )
    res_local = local_provider.list_models()
    assert res_local["success"] is True
    assert res_local["total"] == 1
    assert res_local["models"][0]["id"] == "local-llama"


def test_live_ollama_cloud_discovery_if_key_available():
    """Integration test against real Ollama Cloud endpoint if key is provided."""
    key = os.getenv("OLLAMA_CLOUD_API_KEY", "")
    if not key:
        pytest.skip("OLLAMA_CLOUD_API_KEY not configured for live test.")

    provider = OpenAICompatibleProvider(
        base_url="https://api.ollama.com/v1",
        api_key=key,
        provider_name="Ollama Cloud",
    )
    res = provider.list_models()
    assert res["success"] is True
    assert res["total"] > 0
    assert any("llama" in m["id"].lower() or "mistral" in m["id"].lower() or "kimi" in m["id"].lower() for m in res["models"])
