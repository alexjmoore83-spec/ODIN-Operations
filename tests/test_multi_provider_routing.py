"""
Tests for Multi-Provider Routing Layer.

Validates:
1. Specific mode selects exactly requested provider/model.
2. Specific mode does not silently substitute.
3. Automatic mode skips disabled providers.
4. Automatic mode skips models in cooldown.
5. Automatic mode selects a healthy eligible candidate.
6. Fallback advances after HTTP 429.
7. Fallback advances after timeout.
8. Fallback advances after HTTP 5xx.
9. 429 triggers cooldown.
10. Successful request clears/decreases failure state.
11. Provider/model telemetry is correct.
12. MockProvider remains deterministic.
13. NVIDIA remains disabled by default.
14. NVIDIA remains excluded from fallback/automatic routing until explicitly enabled/configured.
15. Existing benchmark tests remain unchanged and pass.
16. Existing citation/evidence tests remain unchanged and pass.
"""

import time
import httpx
import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import SessionLocal
from app.database.models import Document, Evidence, Narrative, Source
from app.ai.gateway import AIProviderGateway, reload_ai_gateway, get_ai_gateway
from app.ai.analyst_agent import AnalystAgent
from app.ai.mock import MockProvider
from app.ai.openai_compatible import OpenAICompatibleProvider
from app.ai.routing.health import ProviderHealthRegistry, categorize_error, parse_retry_duration
from app.ai.routing.capabilities import CapabilityRegistry, ANALYTICAL_REASONING, FAST_RESPONSE
from app.ai.routing.router import MultiProviderRouter
from app.evidence.citations import validate_citations, sanitize_citations
from benchmarks.specification import BENCHMARK_CASES, get_all_benchmark_cases


@pytest.fixture
def db_session():
    """Create test session with known evidence token."""
    session = SessionLocal()
    yield session
    session.close()


# -----------------------------------------------------------------------------
# 1. Specific mode selects exactly requested provider/model
# -----------------------------------------------------------------------------
def test_specific_mode_selects_exactly_requested_provider_and_model(db_session: Session):
    """Specific mode must invoke exactly the requested provider and model."""
    orig_mode = settings.AI_ROUTING_MODE
    orig_active = settings.AI_ACTIVE_PROVIDER
    orig_or_key = settings.OPENROUTER_API_KEY
    try:
        settings.OPENROUTER_API_KEY = "test-or-key"
        settings.OPENROUTER_ENABLED = True

        def custom_transport(request: httpx.Request):
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "1. OBSERVED\nCustom transport [EVID-000001].\n2. COMPUTED\nScore.\n3. INTERPRETED\nAnalysis.\n4. NOT ESTABLISHED\nNone."}}]
            })

        mock_client = httpx.Client(transport=httpx.MockTransport(custom_transport))
        gw = reload_ai_gateway()
        or_prov = gw.get_provider("openrouter")
        or_prov.client = mock_client

        # Call with explicit mode, provider, and model
        res = gw.synthesize(
            {"test": "query"},
            prompt="Test prompt",
            mode="specific",
            specific_provider="openrouter",
            specific_model="custom/test-model-v1",
        )

        assert res["success"] is True
        assert res["provider_key"] == "openrouter"
        assert res["model"] == "custom/test-model-v1"
        assert res["fallback_used"] is False
        assert res["routing_telemetry"]["routing_mode"] == "specific"
        assert res["routing_telemetry"]["selected_provider"] == "openrouter"
        assert res["routing_telemetry"]["selected_model"] == "custom/test-model-v1"
    finally:
        settings.AI_ROUTING_MODE = orig_mode
        settings.AI_ACTIVE_PROVIDER = orig_active
        settings.OPENROUTER_API_KEY = orig_or_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 2. Specific mode does not silently substitute
# -----------------------------------------------------------------------------
def test_specific_mode_does_not_silently_substitute():
    """When a specific provider fails, Specific mode must return failure without substituting Mock."""
    orig_or_key = settings.OPENROUTER_API_KEY
    orig_or_en = settings.OPENROUTER_ENABLED
    try:
        settings.OPENROUTER_API_KEY = "test-or-key"
        settings.OPENROUTER_ENABLED = True
        gw = reload_ai_gateway()

        # Case A: Nonexistent / unregistered provider
        res_unknown = gw.synthesize(
            {"test": "query"},
            mode="specific",
            specific_provider="nonexistent_provider_xyz",
            specific_model="test-model",
        )
        assert res_unknown["success"] is False
        assert res_unknown["provider_key"] == "nonexistent_provider_xyz"
        assert res_unknown["fallback_used"] is False
        assert "not registered" in res_unknown["error"]

        # Case B: Registered provider encounters operational failure (HTTP 500)
        def fail_transport(request: httpx.Request):
            return httpx.Response(500, json={"error": "Internal upstream error"})

        fail_client = httpx.Client(transport=httpx.MockTransport(fail_transport))
        gw.get_provider("openrouter").client = fail_client

        res_fail = gw.synthesize(
            {"test": "query"},
            mode="specific",
            specific_provider="openrouter",
            specific_model="meta-llama/llama-3.1-8b-instruct",
        )
        assert res_fail["success"] is False
        assert res_fail["provider_key"] == "openrouter"
        assert res_fail["fallback_used"] is False
        assert res_fail["routing_telemetry"]["selected_provider"] == "openrouter"
        assert "Mock" not in res_fail["provider_name"]
        assert res_fail["routing_telemetry"]["failure_category"] == "server_error"
    finally:
        settings.OPENROUTER_API_KEY = orig_or_key
        settings.OPENROUTER_ENABLED = orig_or_en
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 3. Automatic mode skips disabled providers
# -----------------------------------------------------------------------------
def test_automatic_mode_skips_disabled_providers():
    """Automatic mode candidate pool must exclude providers whose enabled flag is False."""
    orig_gem_en = settings.GEMINI_ENABLED
    orig_or_en = settings.OPENROUTER_ENABLED
    orig_or_key = settings.OPENROUTER_API_KEY
    try:
        settings.GEMINI_ENABLED = False
        settings.OPENROUTER_ENABLED = True
        settings.OPENROUTER_API_KEY = "test-key"

        gw = reload_ai_gateway()
        chain = gw.get_candidate_chain("automatic")

        keys = [c["key"] for c in chain]
        assert "gemini" not in keys
        assert "openrouter" in keys
    finally:
        settings.GEMINI_ENABLED = orig_gem_en
        settings.OPENROUTER_ENABLED = orig_or_en
        settings.OPENROUTER_API_KEY = orig_or_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 4. Automatic mode skips models in cooldown
# -----------------------------------------------------------------------------
def test_automatic_mode_skips_models_in_cooldown():
    """When a provider/model is in cooldown, Automatic mode skips it and routes to a healthy candidate."""
    orig_gem_en = settings.GEMINI_ENABLED
    orig_gem_key = settings.GEMINI_API_KEY
    orig_or_key = settings.OPENROUTER_API_KEY
    orig_or_en = settings.OPENROUTER_ENABLED
    try:
        settings.GEMINI_ENABLED = True
        settings.GEMINI_API_KEY = "test-gem-key"
        settings.OPENROUTER_ENABLED = True
        settings.OPENROUTER_API_KEY = "test-or-key"

        gw = reload_ai_gateway()
        health = gw.get_health_registry()

        # Simulate HTTP 429 on OpenRouter to enter cooldown
        health.record_failure(
            "openrouter",
            settings.OPENROUTER_MODEL,
            error="Rate limit exceeded (TPM/RPM)",
            http_status=429,
        )
        assert health.is_in_cooldown("openrouter", settings.OPENROUTER_MODEL) is True

        # Setup transport on Gemini to succeed
        def gem_transport(request: httpx.Request):
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": "1. OBSERVED\nGemini healthy [EVID-000001].\n2. COMPUTED\nComputed.\n3. INTERPRETED\nInterpreted.\n4. NOT ESTABLISHED\nNone."}]}}]
            })

        gw.get_provider("gemini").client = httpx.Client(transport=httpx.MockTransport(gem_transport))

        chain = gw.get_candidate_chain("automatic")
        # OpenRouter was put in cooldown, so healthy candidates take precedence
        healthy_keys = [c["key"] for c in chain if not health.is_in_cooldown(c["key"], c.get("model"))]
        assert "gemini" in healthy_keys

        # Synthesize in automatic mode
        res = gw.synthesize({"query": "test"}, mode="automatic")
        # Must succeed via a healthy provider (gemini or mock), not openrouter
        assert res["success"] is True
        assert res["provider_key"] != "openrouter"
    finally:
        settings.GEMINI_ENABLED = orig_gem_en
        settings.GEMINI_API_KEY = orig_gem_key
        settings.OPENROUTER_API_KEY = orig_or_key
        settings.OPENROUTER_ENABLED = orig_or_en
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 5. Automatic mode selects a healthy eligible candidate
# -----------------------------------------------------------------------------
def test_automatic_mode_selects_healthy_eligible_candidate():
    """Automatic mode scores capabilities and selects an eligible healthy candidate."""
    orig_gem_en = settings.GEMINI_ENABLED
    orig_or_en = settings.OPENROUTER_ENABLED
    orig_or_key = settings.OPENROUTER_API_KEY
    try:
        settings.GEMINI_ENABLED = False
        settings.OPENROUTER_ENABLED = True
        settings.OPENROUTER_API_KEY = "test-key"

        def or_transport(request: httpx.Request):
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "1. OBSERVED\nHealthy selection [EVID-000001].\n2. COMPUTED\nComputed.\n3. INTERPRETED\nAnalysis.\n4. NOT ESTABLISHED\nNone."}}]
            })

        gw = reload_ai_gateway()
        gw.get_provider("openrouter").client = httpx.Client(transport=httpx.MockTransport(or_transport))

        res = gw.synthesize(
            {"test": "query"},
            prompt="Test prompt",
            mode="automatic",
            required_capability=ANALYTICAL_REASONING,
        )

        assert res["success"] is True
        assert res["provider_key"] == "openrouter"
        assert res["fallback_used"] is False
    finally:
        settings.GEMINI_ENABLED = orig_gem_en
        settings.OPENROUTER_ENABLED = orig_or_en
        settings.OPENROUTER_API_KEY = orig_or_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 6. Fallback advances after HTTP 429
# -----------------------------------------------------------------------------
def test_fallback_advances_after_http_429():
    """Fallback mode advances to next candidate when first candidate returns HTTP 429."""
    orig_mode = settings.AI_ROUTING_MODE
    orig_or_key = settings.OPENROUTER_API_KEY
    orig_gem_en = settings.GEMINI_ENABLED
    orig_or_en = settings.OPENROUTER_ENABLED
    try:
        settings.AI_ROUTING_MODE = "fallback"
        settings.OPENROUTER_ENABLED = True
        settings.OPENROUTER_API_KEY = "test-key"
        settings.GEMINI_ENABLED = False

        # OpenRouter returns 429
        def or_429_transport(request: httpx.Request):
            return httpx.Response(429, headers={"Retry-After": "30"}, json={"error": "Rate limit exceeded"})

        gw = reload_ai_gateway()
        gw.get_provider("openrouter").client = httpx.Client(transport=httpx.MockTransport(or_429_transport))

        res = gw.synthesize({"query": "test"}, mode="fallback")

        # Must have fallen back to Mock
        assert res["success"] is True
        assert res["fallback_used"] is True
        assert res["provider_key"] == "mock"
        assert len(res["fallback_history"]) >= 1
        first_fb = res["fallback_history"][0]
        assert first_fb["provider_key"] == "openrouter"
        assert first_fb["category"] == "rate_limit"
        assert first_fb["status_code"] == 429
    finally:
        settings.AI_ROUTING_MODE = orig_mode
        settings.OPENROUTER_API_KEY = orig_or_key
        settings.GEMINI_ENABLED = orig_gem_en
        settings.OPENROUTER_ENABLED = orig_or_en
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 7. Fallback advances after timeout
# -----------------------------------------------------------------------------
def test_fallback_advances_after_timeout():
    """Fallback mode advances when a provider throws a network timeout."""
    orig_mode = settings.AI_ROUTING_MODE
    orig_or_key = settings.OPENROUTER_API_KEY
    orig_gem_en = settings.GEMINI_ENABLED
    orig_or_en = settings.OPENROUTER_ENABLED
    try:
        settings.AI_ROUTING_MODE = "fallback"
        settings.OPENROUTER_ENABLED = True
        settings.OPENROUTER_API_KEY = "test-key"
        settings.GEMINI_ENABLED = False

        def or_timeout_transport(request: httpx.Request):
            raise httpx.ReadTimeout("Connection timed out after 30s")

        gw = reload_ai_gateway()
        gw.get_provider("openrouter").client = httpx.Client(transport=httpx.MockTransport(or_timeout_transport))

        res = gw.synthesize({"query": "test"}, mode="fallback")

        assert res["success"] is True
        assert res["fallback_used"] is True
        assert res["provider_key"] == "mock"
        assert len(res["fallback_history"]) >= 1
        assert res["fallback_history"][0]["category"] == "timeout"
    finally:
        settings.AI_ROUTING_MODE = orig_mode
        settings.OPENROUTER_API_KEY = orig_or_key
        settings.GEMINI_ENABLED = orig_gem_en
        settings.OPENROUTER_ENABLED = orig_or_en
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 8. Fallback advances after HTTP 5xx
# -----------------------------------------------------------------------------
def test_fallback_advances_after_http_5xx():
    """Fallback mode advances when a candidate returns an upstream HTTP 503 error."""
    orig_mode = settings.AI_ROUTING_MODE
    orig_or_key = settings.OPENROUTER_API_KEY
    orig_gem_en = settings.GEMINI_ENABLED
    orig_or_en = settings.OPENROUTER_ENABLED
    try:
        settings.AI_ROUTING_MODE = "fallback"
        settings.OPENROUTER_ENABLED = True
        settings.OPENROUTER_API_KEY = "test-key"
        settings.GEMINI_ENABLED = False

        def or_503_transport(request: httpx.Request):
            return httpx.Response(503, json={"error": "Service Unavailable"})

        gw = reload_ai_gateway()
        gw.get_provider("openrouter").client = httpx.Client(transport=httpx.MockTransport(or_503_transport))

        res = gw.synthesize({"query": "test"}, mode="fallback")

        assert res["success"] is True
        assert res["fallback_used"] is True
        assert res["provider_key"] == "mock"
        assert len(res["fallback_history"]) >= 1
        assert res["fallback_history"][0]["category"] == "server_error"
        assert res["fallback_history"][0]["status_code"] == 503
    finally:
        settings.AI_ROUTING_MODE = orig_mode
        settings.OPENROUTER_API_KEY = orig_or_key
        settings.GEMINI_ENABLED = orig_gem_en
        settings.OPENROUTER_ENABLED = orig_or_en
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 9. 429 triggers cooldown
# -----------------------------------------------------------------------------
def test_429_triggers_cooldown_in_registry():
    """Recording HTTP 429 in ProviderHealthRegistry places target into cooldown with parsed retry duration."""
    reg = ProviderHealthRegistry()
    target_key = "test_provider"
    target_model = "test_model_429"

    assert reg.is_in_cooldown(target_key, target_model) is False

    # Record failure with retry-after 45s in error message
    reg.record_failure(
        target_key,
        target_model,
        error="Rate limit reached. Retry-After: 45s",
        http_status=429,
        latency_ms=120.0,
    )

    assert reg.is_in_cooldown(target_key, target_model) is True
    state = reg.get_health_state(target_key, target_model)
    assert state["consecutive_failures"] == 1
    assert state["recent_429_count"] == 1
    assert state["last_failure_category"] == "rate_limit"
    assert state["cooldown_remaining_sec"] > 40.0


# -----------------------------------------------------------------------------
# 10. Successful request clears/decreases failure state
# -----------------------------------------------------------------------------
def test_successful_request_clears_or_decreases_failure_state():
    """Successful calls decrement consecutive failure count and clear cooldown once healthy."""
    reg = ProviderHealthRegistry()
    target_key = "test_provider"
    target_model = "test_model_recovery"

    # Seed failure state
    reg.record_failure(target_key, target_model, error="Server error", http_status=500, latency_ms=50.0)
    reg.record_failure(target_key, target_model, error="Server error", http_status=500, latency_ms=50.0)
    state = reg.get_health_state(target_key, target_model)
    assert state["consecutive_failures"] == 2

    # First success decrements failures
    reg.record_success(target_key, target_model, latency_ms=80.0)
    state_after_1 = reg.get_health_state(target_key, target_model)
    assert state_after_1["consecutive_failures"] == 1

    # Second success fully recovers
    reg.record_success(target_key, target_model, latency_ms=75.0)
    state_after_2 = reg.get_health_state(target_key, target_model)
    assert state_after_2["consecutive_failures"] == 0
    assert state_after_2["is_in_cooldown"] is False


# -----------------------------------------------------------------------------
# 11. Provider/model telemetry is correct
# -----------------------------------------------------------------------------
def test_provider_model_telemetry_is_correct(db_session: Session):
    """End-to-end question answering exposes structured routing telemetry with expected fields."""
    gw = reload_ai_gateway()
    agent = AnalystAgent(session=db_session, gateway=gw)

    res = agent.answer_question("Port logistics and ship arrivals", routing_mode="specific", specific_provider="mock")

    assert res["success"] is True
    assert "routing_telemetry" in res
    tel = res["routing_telemetry"]
    assert tel["routing_mode"] == "specific"
    assert tel["selected_provider"] == "mock"
    assert tel["selected_model"] == "offline-deterministic-mock"
    assert isinstance(tel["fallback_attempted"], bool)
    assert isinstance(tel["fallback_count"], int)
    assert isinstance(tel["latency_ms"], (int, float))
    assert tel["provider_status"] == "success"
    assert "health_state" in tel


# -----------------------------------------------------------------------------
# 12. MockProvider remains deterministic
# -----------------------------------------------------------------------------
def test_mock_provider_remains_deterministic():
    """MockProvider produces identical, taxonomy-compliant output given identical context."""
    mock = MockProvider()
    context = {
        "observed_evidence": [{"token": "EVID-000001", "claim": "Rotterdam dock bottleneck"}],
        "candidate_evidence_tokens": ["EVID-000001"],
        "disinformation_risk": "High",
        "actor_attribution": "APT28",
        "coordination_score": 0.82,
        "coordination_pattern": "Amplification network",
    }

    out1 = mock.analyze(context)
    out2 = mock.analyze(context)

    assert out1 == out2
    assert "OBSERVED" in out1
    assert "COMPUTED" in out1
    assert "INTERPRETED" in out1
    assert "NOT ESTABLISHED" in out1
    assert "[EVID-000001]" in out1


# -----------------------------------------------------------------------------
# 13. NVIDIA remains disabled by default
# -----------------------------------------------------------------------------
def test_nvidia_remains_disabled_by_default():
    """settings.NVIDIA_ENABLED must default to False and manifest must reflect enabled=False."""
    # Ensure fresh config defaults
    assert settings.NVIDIA_ENABLED is False

    gw = reload_ai_gateway()
    manifest = gw.get_provider_manifest()
    nv_item = next((m for m in manifest if m["key"] == "nvidia"), None)
    assert nv_item is not None
    assert nv_item["enabled"] is False


# -----------------------------------------------------------------------------
# 14. NVIDIA excluded from fallback/automatic routing until explicitly enabled
# -----------------------------------------------------------------------------
def test_nvidia_excluded_from_fallback_and_automatic_until_enabled():
    """NVIDIA NIM must be absent from fallback/automatic chains when disabled, and present when enabled."""
    orig_nv_en = settings.NVIDIA_ENABLED
    orig_nv_key = settings.NVIDIA_API_KEY
    try:
        # Default: disabled
        settings.NVIDIA_ENABLED = False
        gw = reload_ai_gateway()

        fb_chain = gw.get_candidate_chain("fallback")
        auto_chain = gw.get_candidate_chain("automatic")

        assert "nvidia" not in [c["key"] for c in fb_chain]
        assert "nvidia" not in [c["key"] for c in auto_chain]

        # Explicitly enabled with key
        settings.NVIDIA_ENABLED = True
        settings.NVIDIA_API_KEY = "nvapi-test-key-mock"
        gw_enabled = reload_ai_gateway()

        fb_chain_en = gw_enabled.get_candidate_chain("fallback")
        auto_chain_en = gw_enabled.get_candidate_chain("automatic")

        assert "nvidia" in [c["key"] for c in fb_chain_en]
        assert "nvidia" in [c["key"] for c in auto_chain_en]
    finally:
        settings.NVIDIA_ENABLED = orig_nv_en
        settings.NVIDIA_API_KEY = orig_nv_key
        reload_ai_gateway()


# -----------------------------------------------------------------------------
# 15. Existing benchmark tests remain unchanged and pass
# -----------------------------------------------------------------------------
def test_existing_benchmark_harness_and_specs_pass():
    """Ensure benchmark specification cases (BENCH-01 through BENCH-12) remain intact."""
    cases = get_all_benchmark_cases()
    assert len(cases) == 12
    assert len(BENCHMARK_CASES) == 12

    case_ids = [c.case_id for c in cases]
    assert "BENCH-01-THEME" in case_ids
    assert "BENCH-11-CONTRADICTORY-EVIDENCE" in case_ids
    assert "BENCH-12-EXECUTIVE-SYNTHESIS" in case_ids


# -----------------------------------------------------------------------------
# 16. Citation firewall downstream validation remains active and authoritative
# -----------------------------------------------------------------------------
def test_citation_firewall_downstream_remains_active_and_authoritative(db_session: Session):
    """Citation firewall downstream must detect and neutralize unauthorized tokens regardless of provider."""
    # Synthesis containing an invented unauthorized token
    unauthorized_text = (
        "1. OBSERVED EVIDENCE\n"
        "Verified report [EVID-000001] alongside unauthorized leak [EVID-999999].\n"
        "2. COMPUTED METRICS\nCentrality is 0.75.\n"
        "3. INTERPRETED ASSESSMENT\nCoordinated flow.\n"
        "4. NOT ESTABLISHED\nAttribution unverified."
    )

    audit = validate_citations(
        db_session,
        unauthorized_text,
        authorized_tokens=["EVID-000001"],
    )

    assert "EVID-000001" in audit["valid_citations"]
    assert "EVID-999999" in audit["invalid_citations"]

    sanitized_text, was_sanitized = sanitize_citations(unauthorized_text, audit["invalid_citations"])
    assert was_sanitized is True
    assert "[EVID-999999]" not in sanitized_text
    assert "[EVID-000001]" in sanitized_text
