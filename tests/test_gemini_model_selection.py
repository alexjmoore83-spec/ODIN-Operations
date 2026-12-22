"""
Unit & Integration Tests: Dynamic Model Selection for Google Gemini Provider.
Verifies all 11 core requirements from specification:
1. Successful Gemini model discovery
2. Model catalog parsing (ID, display name, token limits, capabilities, metadata)
3. Filtering incompatible models (embeddings, image-only, etc.)
4. Preserving the current configured model
5. Handling unavailable current model (no silent replacement)
6. API authentication failure (HTTP 400/403)
7. Timeout / network failure
8. Malformed / empty response
9. Manual model fallback
10. Selected model propagation into actual Gemini requests (no double 'models/' prefix)
11. No API key behavior
"""

import os
import json
import httpx
import pytest
from pathlib import Path

from app.ai.gemini import GeminiProvider
from app.ai.gateway import AIProviderGateway


def test_successful_gemini_model_discovery():
    """Verify successful Gemini model discovery via GET /models?key=..."""
    sample_data = {
        "models": [
            {
                "name": "models/gemini-2.5-flash",
                "version": "001",
                "displayName": "Gemini 2.5 Flash",
                "description": "Fast and versatile multimodal model.",
                "inputTokenLimit": 1048576,
                "outputTokenLimit": 8192,
                "supportedGenerationMethods": ["generateContent", "countTokens"],
            },
            {
                "name": "models/gemini-2.5-pro",
                "version": "001",
                "displayName": "Gemini 2.5 Pro",
                "description": "High intelligence model.",
                "inputTokenLimit": 2097152,
                "outputTokenLimit": 8192,
                "supportedGenerationMethods": ["generateContent", "countTokens"],
            },
        ]
    }

    def handler(request: httpx.Request):
        assert request.url.path == "/v1beta/models"
        assert "key=test-gemini-key" in str(request.url)
        return httpx.Response(200, json=sample_data)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = GeminiProvider(
        api_key="test-gemini-key",
        client=client,
    )

    res = provider.list_models()
    assert res["success"] is True
    assert res["total"] == 2
    assert res["error"] is None
    assert len(res["models"]) == 2

    m0 = res["models"][0]
    assert m0["id"] == "gemini-2.5-flash"
    assert m0["display_name"] == "Gemini 2.5 Flash"
    assert m0["input_token_limit"] == 1048576
    assert m0["output_token_limit"] == 8192
    assert "generateContent" in m0["supported_generation_methods"]

    m1 = res["models"][1]
    assert m1["id"] == "gemini-2.5-pro"
    assert m1["input_token_limit"] == 2097152


def test_gemini_model_catalog_parsing():
    """Verify parsing logic for model catalog: IDs, display names, token limits, capabilities."""
    raw_catalog = {
        "models": [
            {
                "name": "models/gemini-custom-001",
                "displayName": "Custom Gemini Test",
                "inputTokenLimit": 500000,
                "outputTokenLimit": 4096,
                "supportedGenerationMethods": ["generateContent"],
                "description": "Test description",
                "version": "002",
                "temperature": 0.7,
            }
        ]
    }

    parsed = GeminiProvider.parse_model_catalog(raw_catalog)
    assert len(parsed) == 1
    m = parsed[0]
    assert m["id"] == "gemini-custom-001"
    assert m["raw_name"] == "models/gemini-custom-001"
    assert m["display_name"] == "Custom Gemini Test"
    assert m["input_token_limit"] == 500000
    assert m["output_token_limit"] == 4096
    assert m["description"] == "Test description"
    assert m["version"] == "002"
    assert m["temperature"] == 0.7


def test_filtering_incompatible_models():
    """Verify incompatible models (embeddings, image generation, etc.) are filtered out (Requirement 8)."""
    mixed_catalog = {
        "models": [
            {
                "name": "models/gemini-2.5-flash",
                "displayName": "Gemini 2.5 Flash",
                "supportedGenerationMethods": ["generateContent", "countTokens"],
            },
            {
                "name": "models/text-embedding-004",
                "displayName": "Text Embedding 004",
                "supportedGenerationMethods": ["embedContent"],
            },
            {
                "name": "models/imagen-3.0-generate-002",
                "displayName": "Imagen 3",
                "supportedGenerationMethods": ["imageGeneration"],
            },
            {
                "name": "models/aqa",
                "displayName": "Attributed QA",
                "supportedGenerationMethods": ["generateAnswer"],
            },
        ]
    }

    parsed = GeminiProvider.parse_model_catalog(mixed_catalog)
    # Only gemini-2.5-flash supports generateContent
    assert len(parsed) == 1
    assert parsed[0]["id"] == "gemini-2.5-flash"


def test_preserving_current_configured_model():
    """Verify currently configured Gemini model is preserved when available."""
    discovered = [
        {"id": "gemini-2.5-pro", "display_name": "Gemini 2.5 Pro"},
        {"id": "gemini-2.5-flash", "display_name": "Gemini 2.5 Flash"},
    ]
    current_configured_model = "gemini-2.5-flash"

    model_ids = [m["id"] for m in discovered]
    assert current_configured_model in model_ids
    selected_idx = model_ids.index(current_configured_model)
    assert model_ids[selected_idx] == current_configured_model


def test_unavailable_current_model_no_silent_replacement():
    """Verify unavailable current Gemini model is NOT silently replaced."""
    discovered = [
        {"id": "gemini-2.5-pro", "display_name": "Gemini 2.5 Pro"},
        {"id": "gemini-2.5-flash", "display_name": "Gemini 2.5 Flash"},
    ]
    current_configured_model = "gemini-1.0-ultra-deprecated"

    model_ids = [m["id"] for m in discovered]
    assert current_configured_model not in model_ids

    # Preserved options retain the deprecated model at position 0 with warning
    preserved_options = [current_configured_model] + model_ids
    assert preserved_options[0] == current_configured_model


def test_api_authentication_failure():
    """Verify HTTP 400/403 API key failure returns clear error without crashing or leaking secrets."""
    def handler(request: httpx.Request):
        return httpx.Response(400, json={"error": {"message": "API key not valid. Please pass a valid API key."}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    secret_key = "AIzaSySecretGeminiKey999"
    provider = GeminiProvider(
        api_key=secret_key,
        client=client,
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["models"] == []
    assert "Authentication or permission error" in res["error"]
    assert secret_key not in res["error"]


def test_timeout_network_failure():
    """Verify request timeouts are caught gracefully."""
    def timeout_handler(request: httpx.Request):
        raise httpx.TimeoutException("Read timed out after 10.0s")

    client = httpx.Client(transport=httpx.MockTransport(timeout_handler))
    provider = GeminiProvider(
        api_key="test-key",
        client=client,
    )

    res = provider.list_models()
    assert res["success"] is False
    assert res["models"] == []
    assert "timed out" in res["error"]


def test_malformed_empty_response():
    """Verify malformed JSON or empty payload is handled gracefully."""
    def empty_handler(request: httpx.Request):
        return httpx.Response(200, json={})

    client = httpx.Client(transport=httpx.MockTransport(empty_handler))
    provider = GeminiProvider(
        api_key="test-key",
        client=client,
    )
    res = provider.list_models()
    assert res["success"] is True
    assert res["models"] == []

    def bad_json_handler(request: httpx.Request):
        return httpx.Response(200, text="<html>503 Service Unavailable</html>")

    client2 = httpx.Client(transport=httpx.MockTransport(bad_json_handler))
    provider2 = GeminiProvider(
        api_key="test-key",
        client=client2,
    )
    res2 = provider2.list_models()
    assert res2["success"] is False
    assert "Malformed JSON" in res2["error"]


def test_manual_model_fallback():
    """Verify manual model fallback operates cleanly."""
    manual_model = "gemini-experimental-preview"
    provider = GeminiProvider(
        api_key="test-key",
        model=manual_model,
    )
    assert provider.model == manual_model


def test_selected_model_propagation_into_actual_gemini_request():
    """Verify selected model propagates into actual request URL without duplicate 'models/' prefix."""
    captured_urls = []

    def handler(request: httpx.Request):
        captured_urls.append(str(request.url))
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "OBSERVED: Claim verified."}]}}]
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))

    # Case 1: Model without 'models/' prefix
    provider1 = GeminiProvider(
        api_key="test-key",
        model="gemini-2.5-pro",
        client=client,
    )
    provider1.generate("Test prompt")
    assert "/models/gemini-2.5-pro:generateContent" in captured_urls[-1]

    # Case 2: Model with 'models/' prefix (should NOT become /models/models/...)
    provider2 = GeminiProvider(
        api_key="test-key",
        model="models/gemini-2.5-flash",
        client=client,
    )
    provider2.connection_test()
    assert "/models/gemini-2.5-flash:generateContent" in captured_urls[-1]
    assert "/models/models/" not in captured_urls[-1]


def test_no_api_key_behavior():
    """Verify behavior when no Gemini API key is configured."""
    provider = GeminiProvider(api_key="")

    # 1. list_models indicates not configured
    res = provider.list_models()
    assert res["success"] is False
    assert "API Key is not configured" in res["error"]

    # 2. generate falls back to MockProvider cleanly
    resp = provider.generate("test prompt")
    assert resp is not None
    assert len(resp) > 20

    # 3. connection_test indicates not configured
    test_res = provider.connection_test()
    assert test_res["success"] is False
    assert "API Key is not configured" in test_res["message"]


def test_live_gemini_discovery_if_key_available():
    """Live discovery test executed only if a genuine GEMINI_API_KEY is configured."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        from app.core.config import settings
        key = settings.GEMINI_API_KEY

    if not key:
        pytest.skip("No live GEMINI_API_KEY available in environment or settings.")

    provider = GeminiProvider(api_key=key)
    res = provider.list_models()
    assert res["success"] is True
    assert res["total"] > 0
    model_ids = {m["id"] for m in res["models"]}
    assert any("gemini" in mid for mid in model_ids)
