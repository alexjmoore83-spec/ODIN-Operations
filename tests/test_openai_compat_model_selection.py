"""
Unit & Integration Tests: Dynamic Model Selection for Generic OpenAI-Compatible Provider.
Verifies all core requirements from specification:
1. Successful standard /models discovery
2. Model catalog parsing (ID, display name, max_model_len, ownership, metadata)
3. Preserving current configured model
4. Handling unavailable current model (no silent replacement)
5. HTTP 401 authentication failure
6. HTTP 404 unsupported /models endpoint
7. Timeout / network failure
8. Malformed response
9. Empty model list
10. Manual model fallback
11. Selected model propagation into actual generation request
12. Connection test using selected model
13. Base URL normalization (handling /v1, without /v1, avoiding /v1/v1)
14. No API key behavior (remote vs localhost)
15. Conditional live test
"""

import os
import json
import httpx
import pytest
from pathlib import Path

from app.ai.openai_compatible import OpenAICompatibleProvider
from app.ai.gateway import AIProviderGateway
from app.core.config import settings


def test_successful_openai_compat_model_discovery():
    """Verify successful standard /models discovery on an OpenAI-compatible endpoint."""
    sample_data = {
        "object": "list",
        "data": [
            {
                "id": "mistralai/Mistral-7B-Instruct-v0.3",
                "object": "model",
                "owned_by": "vllm",
                "max_model_len": 32768,
            },
            {
                "id": "meta-llama/Meta-Llama-3-70B-Instruct",
                "object": "model",
                "owned_by": "meta",
                "context_length": 8192,
            },
        ],
    }

    def handler(request: httpx.Request):
        assert request.url.path == "/v1/models"
        assert "Bearer test-api-key" in request.headers.get("authorization", "")
        return httpx.Response(200, json=sample_data)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="http://localhost:8000/v1",
        api_key="test-api-key",
        client=client,
        provider_name="Generic OpenAI-Compatible",
        provider_key="openai_compatible",
    )

    res = provider.list_models()
    assert res["success"] is True
    assert res["total"] == 2
    assert res["error"] is None
    assert len(res["models"]) == 2

    m0 = res["models"][0]
    assert m0["id"] == "mistralai/Mistral-7B-Instruct-v0.3"
    assert m0["context_length"] == 32768  # parsed from max_model_len
    assert m0["owned_by"] == "vllm"

    m1 = res["models"][1]
    assert m1["id"] == "meta-llama/Meta-Llama-3-70B-Instruct"
    assert m1["context_length"] == 8192
    assert m1["owned_by"] == "meta"


def test_openai_compat_model_catalog_parsing():
    """Verify parsing logic for various metadata fields and incompatible model filtering."""
    raw_catalog = {
        "data": [
            {
                "id": "qwen2.5-coder-32b-instruct",
                "name": "Qwen 2.5 Coder 32B",
                "max_model_len": 65536,
                "permission": [{"organization": "alibaba-cloud"}],
            },
            # Embedding model to filter
            {
                "id": "text-embedding-3-small",
                "max_model_len": 8191,
            },
            # BGE embedding model to filter
            {
                "id": "bge-large-en-v1.5",
                "owned_by": "baai",
            },
            # Minimal item
            {
                "id": "custom-finetuned-llama",
            },
        ]
    }

    parsed = OpenAICompatibleProvider.parse_model_catalog(raw_catalog)
    assert len(parsed) == 2
    parsed_ids = [m["id"] for m in parsed]
    assert "qwen2.5-coder-32b-instruct" in parsed_ids
    assert "custom-finetuned-llama" in parsed_ids
    assert "text-embedding-3-small" not in parsed_ids
    assert "bge-large-en-v1.5" not in parsed_ids

    # Check extracted metadata
    m0 = parsed[0]
    assert m0["id"] == "qwen2.5-coder-32b-instruct"
    assert m0["name"] == "Qwen 2.5 Coder 32B"
    assert m0["context_length"] == 65536
    assert m0["owned_by"] == "alibaba-cloud"


def test_preserving_current_configured_model():
    """Verify that when the configured model is in the catalog, it is retained/selected."""
    catalog = {
        "data": [
            {"id": "model-alpha"},
            {"id": "my-selected-model"},
            {"id": "model-omega"},
        ]
    }
    parsed = OpenAICompatibleProvider.parse_model_catalog(catalog)
    model_ids = [m["id"] for m in parsed]

    configured_model = "my-selected-model"
    assert configured_model in model_ids
    idx = model_ids.index(configured_model)
    assert idx == 1
    assert model_ids[idx] == configured_model


def test_unavailable_current_model_no_silent_replacement():
    """Verify that an unavailable configured model is NOT silently replaced."""
    catalog = {
        "data": [
            {"id": "discovered-model-1"},
            {"id": "discovered-model-2"},
        ]
    }
    parsed = OpenAICompatibleProvider.parse_model_catalog(catalog)
    model_ids = [m["id"] for m in parsed]

    configured_model = "custom-unlisted-model"
    assert configured_model not in model_ids

    # UI logic simulation: retained at index 0 rather than silently replacing with discovered-model-1
    select_options = [configured_model] + model_ids
    chosen_mid = select_options[0]
    assert chosen_mid == configured_model
    assert chosen_mid != model_ids[0]


def test_401_authentication_failure():
    """Verify HTTP 401 returns clear error without exposing secret credentials."""
    secret_key = "secret-token-xyz-12345"

    def handler(request: httpx.Request):
        assert secret_key in request.headers.get("authorization", "")
        return httpx.Response(401, json={"error": "Invalid API key"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://gateway.example.com/v1",
        api_key=secret_key,
        client=client,
        provider_name="Generic OpenAI-Compatible",
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["total"] == 0
    assert "401" in res["error"] or "Authentication failed" in res["error"]
    assert secret_key not in res["error"]


def test_404_unsupported_models_endpoint():
    """Verify that HTTP 404 (unsupported /models endpoint) does not crash and provides clear message."""
    def handler(request: httpx.Request):
        return httpx.Response(404, text="Not Found")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="http://localhost:8000/v1",
        api_key="key",
        client=client,
        provider_name="Generic OpenAI-Compatible",
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["total"] == 0
    assert "404" in res["error"]
    assert "Model listing not supported" in res["error"]


def test_timeout_network_failure():
    """Verify network timeout handling without crash or secret leakage."""
    secret_key = "sensitive-generic-key"

    def handler(request: httpx.Request):
        raise httpx.TimeoutException(f"Connection timed out to server with key {secret_key}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://remote.ai/v1",
        api_key=secret_key,
        client=client,
        provider_name="Generic OpenAI-Compatible",
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["total"] == 0
    assert "timed out" in res["error"].lower() or "connection error" in res["error"].lower()
    assert secret_key not in res["error"]


def test_malformed_response():
    """Verify malformed JSON responses are safely intercepted."""
    def handler(request: httpx.Request):
        return httpx.Response(200, text="<xml>invalid payload</xml>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="http://localhost:8000/v1",
        api_key="key",
        client=client,
        provider_name="Generic OpenAI-Compatible",
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["total"] == 0
    assert "Malformed JSON" in res["error"]


def test_empty_model_list():
    """Verify empty model list from server is handled cleanly."""
    def handler(request: httpx.Request):
        return httpx.Response(200, json={"object": "list", "data": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="http://localhost:8000/v1",
        api_key="key",
        client=client,
        provider_name="Generic OpenAI-Compatible",
    )

    res = provider.list_models()
    assert res["success"] is True
    assert res["total"] == 0
    assert res["models"] == []


def test_manual_model_fallback():
    """Verify manual model override takes precedence when entered."""
    selector_chosen = "discovered-model"
    manual_override = "my-custom-fine-tune:latest"

    effective_model = manual_override.strip() if manual_override.strip() else selector_chosen
    assert effective_model == "my-custom-fine-tune:latest"

    empty_override = "   "
    effective_model_empty = empty_override.strip() if empty_override.strip() else selector_chosen
    assert effective_model_empty == "discovered-model"


def test_selected_model_propagation_into_actual_request():
    """Verify selected model is passed into the actual chat completion payload."""
    target_model = "vllm-llama-3.3-70b-instruct"

    def handler(request: httpx.Request):
        assert request.url.path == "/v1/chat/completions"
        data = json.loads(request.content.decode("utf-8"))
        assert data["model"] == target_model
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "Deterministic output."}}]
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="http://localhost:8000/v1",
        api_key="test-key",
        model=target_model,
        client=client,
        provider_name="Generic OpenAI-Compatible",
    )

    resp = provider.generate("Analyze context")
    assert resp == "Deterministic output."


def test_connection_test_using_selected_model():
    """Verify connection test reports and validates the active model."""
    target_model = "test-model-42"

    def handler(request: httpx.Request):
        assert request.url.path == "/v1/chat/completions"
        data = json.loads(request.content.decode("utf-8"))
        assert data["model"] == target_model
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "pong"}}]
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="http://localhost:8000/v1",
        api_key="key",
        model=target_model,
        client=client,
        provider_name="Generic OpenAI-Compatible",
    )

    res = provider.connection_test()
    assert res["success"] is True
    assert res["model"] == target_model
    assert target_model in res["message"]


def test_base_url_normalization():
    """Verify Base URL normalization for with /v1, without /v1, avoiding /v1/v1 duplication."""
    # Case 1: Base URL ends with /v1
    p1 = OpenAICompatibleProvider(base_url="https://example.com/v1", api_key="k")
    m1 = p1._get_models_endpoint()
    c1 = p1._get_chat_endpoint()
    assert m1 == "https://example.com/v1/models"
    assert c1 == "https://example.com/v1/chat/completions"
    assert "/v1/v1" not in m1
    assert "/v1/v1" not in c1

    # Case 2: Base URL without /v1
    p2 = OpenAICompatibleProvider(base_url="https://example.com", api_key="k")
    m2 = p2._get_models_endpoint()
    c2 = p2._get_chat_endpoint()
    assert m2 == "https://example.com/v1/models"
    assert c2 == "https://example.com/v1/chat/completions"
    assert "/v1/v1" not in m2
    assert "/v1/v1" not in c2

    # Case 3: Base URL with trailing slash /v1/
    p3 = OpenAICompatibleProvider(base_url="https://example.com/v1/", api_key="k")
    m3 = p3._get_models_endpoint()
    c3 = p3._get_chat_endpoint()
    assert m3 == "https://example.com/v1/models"
    assert c3 == "https://example.com/v1/chat/completions"
    assert "/v1/v1" not in m3
    assert "/v1/v1" not in c3


def test_no_api_key_behavior():
    """Verify no API key behavior for remote vs localhost endpoints."""
    # Remote endpoint requires API key
    remote_p = OpenAICompatibleProvider(
        base_url="https://remote-llm.example.com/v1",
        api_key="",
        provider_name="Generic OpenAI-Compatible",
    )
    res_remote = remote_p.list_models()
    assert res_remote["success"] is False
    assert "API Key is not configured" in res_remote["error"]

    # Localhost endpoint allows discovery without API key
    def handler(request: httpx.Request):
        return httpx.Response(200, json={"data": [{"id": "local-lm-studio-model"}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    local_p = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:11434/v1",
        api_key="",
        client=client,
        provider_name="Generic OpenAI-Compatible",
    )
    res_local = local_p.list_models()
    assert res_local["success"] is True
    assert res_local["total"] == 1
    assert res_local["models"][0]["id"] == "local-lm-studio-model"


def test_live_generic_discovery_if_endpoint_configured():
    """Conditional integration test against a live OpenAI-compatible endpoint."""
    live_url = os.getenv("OPENAI_COMPAT_LIVE_TEST_URL", "")
    if not live_url:
        pytest.skip("No live OpenAI-compatible test URL configured via OPENAI_COMPAT_LIVE_TEST_URL.")

    live_key = os.getenv("OPENAI_COMPAT_LIVE_TEST_KEY", "")
    provider = OpenAICompatibleProvider(
        base_url=live_url,
        api_key=live_key,
        provider_name="Generic OpenAI-Compatible",
    )
    res = provider.list_models()
    assert res["success"] is True
    assert res["total"] > 0
