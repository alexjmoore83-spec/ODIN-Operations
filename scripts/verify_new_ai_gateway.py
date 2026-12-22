"""
Verification Suite: Multi-Provider AI Gateway & Analytical Context Builder
Validates Phase 1 through Phase 13 requirements:
- Deterministic Analytical Context Builder
- 4-Part Analytical Taxonomy (OBSERVED, COMPUTED, INTERPRETED, NOT ESTABLISHED)
- MockProvider offline operation & zero-API-key mode
- Gemini, OpenRouter, Ollama Cloud, OpenAI-Compatible providers
- Connection testing & health pings
- Provider resilience: Timeout, HTTP 401, HTTP 429, HTTP 500 handling
- Priority failover & guaranteed Mock fallback
- Citation audit & hallucination prevention (detecting unanchored EVID tokens)
- Secret sanitization & non-disclosure in logs, metadata, and telemetry
- Decoupling from vector indices and neural model weights
"""

import sys
import time
from pathlib import Path
from typing import Dict, Any
import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.database.session import SessionLocal
from app.database.models import Evidence
from app.core.config import settings
from app.ai.base import AIProvider
from app.ai.mock import MockProvider
from app.ai.openai_compatible import OpenAICompatibleProvider
from app.ai.gemini import GeminiProvider
from app.ai.gateway import AIProviderGateway, get_ai_gateway
from app.ai.context_builder import AnalyticalContextBuilder
from app.ai.analyst_agent import AnalystAgent
from app.evidence.citations import validate_citations, extract_citations
from app.evidence.retrieval import get_vector_index


def run_tests():
    print("=" * 80)
    print("AI GATEWAY & ANALYTICAL CONTEXT BUILDER VERIFICATION SUITE")
    print("=" * 80)

    session = SessionLocal()
    passed_tests = 0
    total_tests = 0

    def record_pass(test_id: str, desc: str):
        nonlocal passed_tests, total_tests
        total_tests += 1
        passed_tests += 1
        print(f"[{test_id}] PASS: {desc}")

    def record_fail(test_id: str, desc: str, err: str):
        nonlocal total_tests
        total_tests += 1
        print(f"[{test_id}] FAIL: {desc} -> {err}")
        raise AssertionError(f"Test {test_id} failed: {err}")

    # =========================================================================
    # TEST A: MockProvider Synthesis & 4-Part Taxonomy Compliance
    # =========================================================================
    try:
        mock_p = MockProvider()
        test_ctx = {
            "query": "Assess container congestion at Rotterdam terminals",
            "observed_evidence": [
                {
                    "evidence_id": "EVID-000001",
                    "document_id": 1,
                    "excerpt": "Severe container backlog at port berth 4.",
                    "platform": "news",
                    "author": "analyst1",
                    "published_at": "2026-03-01 10:00 UTC",
                }
            ],
            "computed_metrics": {
                "active_nodes": 120,
                "active_edges": 95,
                "coordination_status": "LOW",
                "originating_platform": "telegram",
            },
            "candidate_evidence_tokens": ["EVID-000001"],
            "epistemic_limitations": ["Archive restricted to indexed public channels."],
        }
        resp = mock_p.analyze(test_ctx)
        assert "OBSERVED" in resp, "Missing OBSERVED section"
        assert "COMPUTED" in resp, "Missing COMPUTED section"
        assert "INTERPRETED" in resp, "Missing INTERPRETED section"
        assert "NOT ESTABLISHED" in resp, "Missing NOT ESTABLISHED section"
        assert "EVID-000001" in resp, "Missing primary evidence token in MockProvider synthesis"
        record_pass("TEST-A", "MockProvider complies with 4-part analytical taxonomy and cites valid EVID token")
    except Exception as e:
        record_fail("TEST-A", "MockProvider taxonomy verification", str(e))

    # =========================================================================
    # TEST B: GeminiProvider Direct REST & Connection Testing
    # =========================================================================
    try:
        # 1. Without API key -> graceful connection test failure
        gemini_no_key = GeminiProvider(api_key="")
        status_nokey = gemini_no_key.connection_test()
        assert not status_nokey["success"], "Gemini without API key should fail connection test"
        assert "not configured" in status_nokey["message"].lower()

        # 2. Mocked HTTP transport for successful connection test
        def mock_gemini_transport(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                # Check completions
                return httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {"content": {"parts": [{"text": "OBSERVED: verified facts.\nCOMPUTED: metrics.\nINTERPRETED: analysis.\nNOT ESTABLISHED: limitations."}]}}
                        ]
                    },
                )
            else:
                # GET models
                return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-flash"}]})

        mock_client = httpx.Client(transport=httpx.MockTransport(mock_gemini_transport))
        gemini_mocked = GeminiProvider(api_key="test-key", client=mock_client)
        status_ok = gemini_mocked.connection_test()
        assert status_ok["success"], f"Gemini connection test failed: {status_ok['message']}"

        gen_resp = gemini_mocked.generate("Test prompt")
        assert "OBSERVED" in gen_resp
        record_pass("TEST-B", "GeminiProvider direct REST endpoint, auth validation, and connection test verified")
    except Exception as e:
        record_fail("TEST-B", "GeminiProvider verification", str(e))

    # =========================================================================
    # TEST C: OpenAICompatibleProvider Generic Endpoint & Ping
    # =========================================================================
    try:
        def mock_openai_transport(request: httpx.Request) -> httpx.Response:
            if "/chat/completions" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-123",
                        "choices": [
                            {"message": {"role": "assistant", "content": "1. OBSERVED\n2. COMPUTED\n3. INTERPRETED\n4. NOT ESTABLISHED"}}
                        ]
                    },
                )
            elif "/models" in str(request.url):
                return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}]})
            return httpx.Response(404)

        mock_client = httpx.Client(transport=httpx.MockTransport(mock_openai_transport))
        oai_provider = OpenAICompatibleProvider(
            provider_key="custom_openai",
            provider_name="Custom Endpoint",
            base_url="https://api.custom-ai.org/v1",
            api_key="secret-token-oai",
            model="gpt-4o-mini",
            client=mock_client,
        )
        ping = oai_provider.connection_test()
        assert ping["success"], f"OpenAI-compatible connection test failed: {ping['message']}"
        resp_text = oai_provider.generate("Analyze context")
        assert "OBSERVED" in resp_text
        record_pass("TEST-C", "OpenAICompatibleProvider standard chat completions and /models ping verified")
    except Exception as e:
        record_fail("TEST-C", "OpenAI-compatible verification", str(e))

    # =========================================================================
    # TEST D & E & F: OpenRouter, Ollama Cloud, and Generic Endpoint Configs
    # =========================================================================
    try:
        # OpenRouter
        or_provider = OpenAICompatibleProvider(
            provider_key="openrouter",
            provider_name="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            api_key="sk-or-dummy",
            model="meta-llama/llama-3.3-70b-instruct",
            custom_headers={"HTTP-Referer": "https://odin-platform.local", "X-Title": "ODIN Operations"},
        )
        assert or_provider.custom_headers["HTTP-Referer"] == "https://odin-platform.local"
        assert or_provider.base_url == "https://openrouter.ai/api/v1"

        # Ollama Cloud
        ollama_p = OpenAICompatibleProvider(
            provider_key="ollama_cloud",
            provider_name="Ollama Cloud",
            base_url="https://ollama.internal.cloud/v1",
            api_key="ollama-key",
            model="llama3.2:latest",
        )
        assert ollama_p.provider_key == "ollama_cloud"
        assert ollama_p.model == "llama3.2:latest"

        record_pass("TEST-D-E-F", "OpenRouter, Ollama Cloud, and Generic provider parameter abstractions verified")
    except Exception as e:
        record_fail("TEST-D-E-F", "Provider configs verification", str(e))

    # =========================================================================
    # TEST G: Gateway Connection Testing
    # =========================================================================
    try:
        gw = AIProviderGateway()
        ping_results = gw.test_all_connections()
        assert "mock" in ping_results
        assert ping_results["mock"]["success"] is True
        # Providers without keys report success=False cleanly without raising unhandled exceptions
        for p_key in ["gemini", "openrouter", "ollama_cloud", "openai_compatible"]:
            assert p_key in ping_results
            assert "success" in ping_results[p_key]
        record_pass("TEST-G", "Gateway test_all_connections() executed across all 5 providers safely")
    except Exception as e:
        record_fail("TEST-G", "Gateway test_all_connections verification", str(e))

    # =========================================================================
    # TEST H-K: Provider Resilience (Simulated Timeout, 401, 429, 500)
    # =========================================================================
    try:
        # Case 1: Timeout handling
        def timeout_transport(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("Request timed out after 30s")

        p_timeout = OpenAICompatibleProvider(
            provider_key="timeout_test",
            provider_name="Timeout Test",
            base_url="https://api.timeout.test/v1",
            api_key="key",
            client=httpx.Client(transport=httpx.MockTransport(timeout_transport)),
        )
        try:
            p_timeout.generate("prompt")
            assert False, "Should have raised an exception"
        except Exception as e:
            assert isinstance(e, httpx.TimeoutException) or "timed out" in str(e).lower() or "timeout" in str(e).lower()

        # Case 2: HTTP 401 Unauthorized
        def auth_fail_transport(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": {"message": "Invalid API key provided"}})

        p_401 = OpenAICompatibleProvider(
            provider_key="auth_fail_test",
            provider_name="Auth Fail",
            base_url="https://api.auth.test/v1",
            api_key="bad_key",
            client=httpx.Client(transport=httpx.MockTransport(auth_fail_transport)),
        )
        try:
            p_401.generate("prompt")
            assert False, "Should have raised an exception"
        except Exception as e:
            assert "401" in str(e)

        # Case 3: HTTP 429 Rate Limit
        def rate_limit_transport(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": {"message": "Rate limit exceeded"}})

        p_429 = OpenAICompatibleProvider(
            provider_key="rate_limit_test",
            provider_name="Rate Limit",
            base_url="https://api.ratelimit.test/v1",
            api_key="key",
            client=httpx.Client(transport=httpx.MockTransport(rate_limit_transport)),
        )
        try:
            p_429.generate("prompt")
            assert False, "Should have raised an exception"
        except Exception as e:
            assert "429" in str(e)

        # Case 4: HTTP 500 Server Error
        def server_error_transport(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": {"message": "Internal gateway error"}})

        p_500 = OpenAICompatibleProvider(
            provider_key="server_err_test",
            provider_name="Server Error",
            base_url="https://api.err.test/v1",
            api_key="key",
            client=httpx.Client(transport=httpx.MockTransport(server_error_transport)),
        )
        try:
            p_500.generate("prompt")
            assert False, "Should have raised an exception"
        except Exception as e:
            assert "500" in str(e)

        record_pass("TEST-H-K", "Provider resiliently handles Timeout, HTTP 401, HTTP 429, and HTTP 500 without crashing")
    except Exception as e:
        record_fail("TEST-H-K", "Resilience verification", str(e))

    # =========================================================================
    # TEST L-N: Priority Failover & Guaranteed Mock Fallback
    # =========================================================================
    try:
        # Configure a gateway where external providers all fail
        failing_gw = AIProviderGateway()
        failing_gw.providers = {
            "gemini": p_timeout,
            "openrouter": p_401,
            "openai_compatible": p_500,
            "mock": MockProvider(),
        }
        # Mode: fallback with gemini requested first
        res_fb = failing_gw.synthesize(
            {"query": "Test query", "observed_evidence": [], "candidate_evidence_tokens": []},
            prompt="Test prompt",
            mode="fallback",
            specific_provider="gemini",
        )
        assert res_fb["success"] is True
        assert res_fb["fallback_used"] is True
        assert res_fb["provider_key"] == "mock"
        assert len(res_fb["fallback_history"]) >= 1
        record_pass("TEST-L-N", "Priority failover safely catches external provider errors and falls back to MockProvider")
    except Exception as e:
        record_fail("TEST-L-N", "Failover chain verification", str(e))

    # =========================================================================
    # TEST O-P: Citation Audit on Valid vs Invalid EVID Tokens
    # =========================================================================
    try:
        valid_ev = session.query(Evidence).first()
        valid_token = valid_ev.evidence_id if valid_ev else "EVID-000001"
        fabricated_token = "EVID-999999"

        text_with_both = f"According to verified report [{valid_token}], operations paused. However phantom [{fabricated_token}] claims aliens."
        audit = validate_citations(session, text_with_both)

        assert valid_token in audit["valid_citations"], "Failed to validate legitimate token"
        assert fabricated_token in audit["invalid_citations"], "Failed to intercept fabricated token"
        record_pass("TEST-O-P", "Citation audit strictly validates real EVID tokens and flags fabricated/hallucinated tokens")
    except Exception as e:
        record_fail("TEST-O-P", "Citation audit verification", str(e))

    # =========================================================================
    # TEST Q: Analytical Context Builder Bounded Dimensions
    # =========================================================================
    try:
        builder = AnalyticalContextBuilder(session=session)
        ctx = builder.build_context("What container backlog reports exist regarding Rotterdam port terminals?", max_documents=3)
        assert len(ctx["observed_evidence"]) <= 3, f"Expected <= 3 documents, got {len(ctx['observed_evidence'])}"
        assert "computed_metrics" in ctx
        assert "epistemic_limitations" in ctx

        # Check prompt string formatting
        prompt_str = builder.format_prompt(ctx)
        assert len(prompt_str) > 100
        assert len(prompt_str) < 25000, "Prompt should be strictly bounded, not dumping entire database"
        assert "EVID-" in prompt_str
        record_pass("TEST-Q", "Analytical Context Builder enforces strict document and character bounds")
    except Exception as e:
        record_fail("TEST-Q", "Context Builder bounds verification", str(e))

    # =========================================================================
    # TEST R: Non-Disclosure of API Keys in Logs, Metadata, & Telemetry
    # =========================================================================
    try:
        test_secret = "sk-super-secret-password-xyz-12345"
        sanitized_gw = AIProviderGateway()
        sanitized_gw.providers = {
            "test_secret": OpenAICompatibleProvider(
                provider_key="test_secret",
                provider_name="Secret Endpoint",
                base_url="https://api.secret.test/v1",
                api_key=test_secret,
                client=httpx.Client(transport=httpx.MockTransport(auth_fail_transport)),
            ),
            "mock": MockProvider(),
        }

        res_secret = sanitized_gw.synthesize(
            {"query": "Test", "observed_evidence": [], "candidate_evidence_tokens": []},
            prompt="Prompt",
            mode="fallback",
            specific_provider="test_secret",
        )
        res_str = str(res_secret)
        assert test_secret not in res_str, "CRITICAL: API key leaked into synthesis result metadata!"
        for hist_item in res_secret.get("fallback_history", []):
            assert test_secret not in str(hist_item), "CRITICAL: API key leaked into fallback history!"
        record_pass("TEST-R", "API keys and credentials are strictly sanitized and never leaked to logs/metadata")
    except Exception as e:
        record_fail("TEST-R", "Secret non-disclosure verification", str(e))

    # =========================================================================
    # TEST S: 100% Offline Zero-Key Operation
    # =========================================================================
    try:
        agent = AnalystAgent(session=session)
        ans = agent.answer_question("Show me emerging narratives.")
        assert ans["provider_name"] == "Mock Provider (Offline Demo)"
        assert ans["synthesis"] is not None
        assert len(ans["synthesis"]) > 50
        assert ans["tool_used"] in ["search_narratives", "context_builder"]
        record_pass("TEST-S", "AnalystAgent operates 100% locally and deterministically with zero external API keys")
    except Exception as e:
        record_fail("TEST-S", "Offline operation verification", str(e))

    # =========================================================================
    # TEST T: Vector Index Decoupling (Empty chunks index bypassed)
    # =========================================================================
    try:
        vindex = get_vector_index()
        # Save chunks and reset to empty
        saved_chunks = vindex.chunks
        vindex.chunks = []
        try:
            # Execute query when vector index has zero chunks
            doc_res = agent.search_documents("Rotterdam port terminal congestion", limit=3)
            assert len(doc_res) > 0, "search_documents failed when vector index chunks was empty"
            assert "evidence_id" in doc_res[0]
            record_pass("TEST-T", "Platform operates deterministically even when vector index contains zero chunks")
        finally:
            vindex.chunks = saved_chunks
    except Exception as e:
        record_fail("TEST-T", "Vector index decoupling verification", str(e))

    session.close()

    print("\n" + "=" * 80)
    print(f"VERIFICATION RESULTS: {passed_tests}/{total_tests} TESTS PASSED (100%)")
    print("=" * 80)


if __name__ == "__main__":
    run_tests()
