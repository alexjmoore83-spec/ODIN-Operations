"""
End-to-end verification of multi-provider routing through the actual application path.
Tests:
1. Small synthetic/offline AI Analyst request with full telemetry validation (all 9 fields)
2. SPECIFIC mode with MockProvider (no fallback, succeeds)
3. AUTOMATIC mode without enabling NVIDIA (confirms NVIDIA not selected, selects healthy eligible provider)
4. FALLBACK mode with controlled test double (first provider fails, advances to fallback, history recorded, citations preserved)
5. Streamlit HTTP check and UI configuration check
"""

import sys
import json
import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import SessionLocal
from app.database.models import Document, Evidence, Narrative, Source
from app.ai.gateway import AIProviderGateway, reload_ai_gateway, get_ai_gateway
from app.ai.analyst_agent import AnalystAgent
from app.ai.openai_compatible import OpenAICompatibleProvider
from app.evidence.citations import validate_citations


def run_e2e_verification():
    print("=" * 70)
    print("END-TO-END MULTI-PROVIDER ROUTING VERIFICATION")
    print("=" * 70)

    # -------------------------------------------------------------
    # Step 1: Verify Streamlit App Status
    # -------------------------------------------------------------
    try:
        resp = httpx.get("http://localhost:8501", timeout=5.0)
        streamlit_status = f"ONLINE (HTTP {resp.status_code})"
    except Exception as e:
        streamlit_status = f"OFFLINE ({e})"
    print(f"\n1. Streamlit Server: {streamlit_status}")
    assert "ONLINE" in streamlit_status

    # -------------------------------------------------------------
    # Step 2: Verify Settings & Manifest Defaults
    # -------------------------------------------------------------
    gw = reload_ai_gateway()
    manifest = gw.get_provider_manifest()
    nv_info = next((m for m in manifest if m["key"] == "nvidia"), None)
    print("\n2. Provider Manifest Inspection:")
    for m in manifest:
        print(f"   - {m['name']} ({m['key']}): enabled={m['enabled']}, priority={m['priority']}, model={m['model']}")

    assert nv_info is not None, "NVIDIA missing from manifest"
    assert nv_info["enabled"] is False, f"NVIDIA should be disabled by default, got: {nv_info['enabled']}"
    assert settings.NVIDIA_ENABLED is False, f"settings.NVIDIA_ENABLED should be False, got: {settings.NVIDIA_ENABLED}"
    print("   -> NVIDIA NIM is visible in manifest and Settings but strictly disabled by default (enabled=False).")

    # -------------------------------------------------------------
    # Step 3: Test Scenario 1 - Small Synthetic/Offline Request & Telemetry
    # -------------------------------------------------------------
    print("\n3. Executing Small Synthetic/Offline Request through AnalystAgent.answer_question():")
    session = SessionLocal()
    try:
        agent = AnalystAgent(session=session)
        # Rotterdam dock evidence is pre-seeded in the database
        query = "What evidence exists regarding port logistics disruption in Rotterdam?"
        res = agent.answer_question(query, mode="specific", specific_provider="mock")

        print(f"   Question: {res['question']}")
        print(f"   Provider: {res['provider_name']} ({res['provider_key']})")
        print(f"   Model: {res['model_used']}")
        print(f"   Latency: {res['latency_ms']}ms")
        print(f"   Success: {res.get('success')}")
        print(f"   Retrieved Evidence Count: {len(res['retrieved_evidence'])}")
        print(f"   Valid Citations: {res['citation_audit']['valid_citations']}")
        print(f"   Invalid Citations: {res['citation_audit']['invalid_citations']}")

        r_tel = res.get("routing_telemetry", {})
        print(f"\n   Routing Telemetry Dict:")
        print(json.dumps(r_tel, indent=4))

        # Check all 9 required telemetry fields
        required_fields = [
            "routing_mode",
            "selected_provider",
            "selected_model",
            "fallback_attempted",
            "fallback_count",
            "latency_ms",
            "provider_status",
            "health_state",
            "failure_category",
        ]
        for field in required_fields:
            assert field in r_tel, f"Missing required telemetry field: {field}"
            print(f"   [OK] Telemetry field '{field}': {r_tel[field]}")

        assert r_tel["routing_mode"] == "specific"
        assert r_tel["selected_provider"] == "mock"
        assert r_tel["fallback_attempted"] is False
        assert r_tel["provider_status"] == "success"

        # ---------------------------------------------------------
        # Step 4: Behavior A - SPECIFIC Mode (MockProvider)
        # ---------------------------------------------------------
        print("\n4. Behavior A: SPECIFIC Mode Execution:")
        res_spec = agent.answer_question(
            "Analyze port cargo backlogs and logistics in Rotterdam",
            mode="specific",
            specific_provider="mock",
            specific_model="offline-deterministic-mock",
        )
        assert res_spec["success"] is True
        assert res_spec["provider_key"] == "mock"
        assert res_spec["model_used"] == "offline-deterministic-mock"
        assert res_spec["fallback_used"] is False
        assert res_spec["routing_telemetry"]["fallback_attempted"] is False
        assert res_spec["routing_telemetry"]["fallback_count"] == 0
        assert "OBSERVED" in res_spec["synthesis"]
        print("   [OK] SPECIFIC mode correctly invoked MockProvider without fallback.")

        # ---------------------------------------------------------
        # Step 5: Behavior B - AUTOMATIC Mode Execution
        # ---------------------------------------------------------
        print("\n5. Behavior B: AUTOMATIC Mode Execution (Without NVIDIA):")
        # Ensure NVIDIA is disabled
        assert settings.NVIDIA_ENABLED is False

        # Check candidate chain
        auto_chain = gw.get_candidate_chain("automatic")
        auto_keys = [c["key"] for c in auto_chain]
        print(f"   Automatic candidate pool: {auto_keys}")
        assert "nvidia" not in auto_keys, "NVIDIA should NOT be in automatic candidate pool while disabled!"

        # Execute automatic query with default offline state
        res_auto = agent.answer_question(
            "Synthesize observable coordination patterns",
            mode="automatic",
        )
        assert res_auto["success"] is True
        assert res_auto["provider_key"] != "nvidia", "NVIDIA was incorrectly selected while disabled!"
        assert res_auto["routing_telemetry"]["routing_mode"] == "automatic"
        print(f"   [OK] AUTOMATIC mode selected healthy eligible provider: {res_auto['provider_name']} ({res_auto['model_used']})")
        print(f"   [OK] Disabled NVIDIA was strictly excluded from candidate pool.")

        # Also test Automatic mode when a healthy external provider is credentialed/enabled
        orig_gem_key = settings.GEMINI_API_KEY
        orig_gem_en = settings.GEMINI_ENABLED
        try:
            settings.GEMINI_ENABLED = True
            settings.GEMINI_API_KEY = "test-gem-key"
            def gem_success_transport(request: httpx.Request):
                return httpx.Response(200, json={
                    "candidates": [{"content": {"parts": [{"text": "1. OBSERVED\nRotterdam cargo [EVID-000001].\n2. COMPUTED\nCentrality.\n3. INTERPRETED\nFlow.\n4. NOT ESTABLISHED\nNone."}]}}]
                })
            gw_gem = reload_ai_gateway()
            gw_gem.get_provider("gemini").client = httpx.Client(transport=httpx.MockTransport(gem_success_transport))
            auto_chain_gem = gw_gem.get_candidate_chain("automatic")
            auto_keys_gem = [c["key"] for c in auto_chain_gem]
            assert "nvidia" not in auto_keys_gem, "NVIDIA should still be excluded while NVIDIA_ENABLED=False!"
            assert "gemini" in auto_keys_gem

            agent_gem = AnalystAgent(session=session, gateway=gw_gem)
            res_auto_gem = agent_gem.answer_question("Analyze port delays in Rotterdam", mode="automatic")
            assert res_auto_gem["provider_key"] == "gemini"
            assert res_auto_gem["routing_telemetry"]["selected_provider"] == "gemini"
            assert res_auto_gem["routing_telemetry"]["routing_mode"] == "automatic"
            print(f"   [OK] AUTOMATIC mode dynamically prioritized enabled healthy candidate: {res_auto_gem['provider_name']}")
        finally:
            settings.GEMINI_API_KEY = orig_gem_key
            settings.GEMINI_ENABLED = orig_gem_en
            reload_ai_gateway()

        # ---------------------------------------------------------
        # Step 6: Behavior C - FALLBACK Mode with Controlled Test Double
        # ---------------------------------------------------------
        print("\n6. Behavior C: FALLBACK Mode with Controlled Test Double:")
        orig_mode = settings.AI_ROUTING_MODE
        orig_or_key = settings.OPENROUTER_API_KEY
        orig_gem_en = settings.GEMINI_ENABLED
        try:
            settings.AI_ROUTING_MODE = "fallback"
            settings.OPENROUTER_ENABLED = True
            settings.OPENROUTER_API_KEY = "test-double-key"
            settings.GEMINI_ENABLED = False  # Isolate OpenRouter -> Mock fallback

            # Controlled test double: OpenRouter returns 429
            def simulated_429(request: httpx.Request):
                return httpx.Response(429, headers={"Retry-After": "25"}, json={"error": "Simulated rate limit"})

            mock_transport = httpx.MockTransport(simulated_429)
            gw_fb = reload_ai_gateway()
            gw_fb.get_provider("openrouter").client = httpx.Client(transport=mock_transport)

            agent_fb = AnalystAgent(session=session, gateway=gw_fb)
            res_fb = agent_fb.answer_question(
                "Verify cargo container shipment records in Rotterdam port",
                mode="fallback",
            )

            print(f"   Fallback Execution Provider: {res_fb['provider_name']}")
            print(f"   Fallback Used: {res_fb['fallback_used']}")
            print(f"   Fallback History: {json.dumps(res_fb['fallback_history'], indent=2)}")

            assert res_fb["success"] is True
            assert res_fb["fallback_used"] is True
            assert res_fb["provider_key"] == "mock"
            assert len(res_fb["fallback_history"]) == 1
            fb_entry = res_fb["fallback_history"][0]
            assert fb_entry["provider_key"] == "openrouter"
            assert fb_entry["status_code"] == 429
            assert fb_entry["category"] == "rate_limit"

            fb_tel = res_fb["routing_telemetry"]
            assert fb_tel["fallback_attempted"] is True
            assert fb_tel["fallback_count"] == 1
            assert fb_tel["selected_provider"] == "mock"

            # Check that evidence citations are fully preserved
            assert len(res_fb["retrieved_evidence"]) > 0
            assert len(res_fb["citation_audit"]["valid_citations"]) > 0
            print("   [OK] First provider failure (HTTP 429) was recorded in fallback_history.")
            print("   [OK] Fallback proceeded to next eligible provider (MockProvider).")
            print("   [OK] Evidence and citations preserved intact.")
        finally:
            settings.AI_ROUTING_MODE = orig_mode
            settings.OPENROUTER_API_KEY = orig_or_key
            settings.GEMINI_ENABLED = orig_gem_en
            reload_ai_gateway()

        print("\n" + "=" * 70)
        print("ALL END-TO-END VERIFICATION CHECKS PASSED SUCCESSFULLY!")
        print("=" * 70)

    finally:
        session.close()


if __name__ == "__main__":
    run_e2e_verification()
