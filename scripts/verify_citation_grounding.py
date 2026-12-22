#!/usr/bin/env python3
"""
Verification Script: AI Evidence Grounding & Citation Enforcement
Verifies that:
1. Valid citations in authorized context & DB pass verification.
2. Invented citations are caught and marked as invalid/invented.
3. Mixture of valid and invalid citations are properly partitioned.
4. No citations scenario is cleanly handled.
5. Duplicate citations are deduplicated.
6. Tokens existing in DB but NOT in authorized context are rejected as unauthorized.
7. Model attempting unauthorized citation has output neutralized with citation integrity notice.
8. Context Builder provides explicit AUTHORIZED EVIDENCE TOKENS section.
9. 4-part taxonomy (OBSERVED, COMPUTED, INTERPRETED, NOT ESTABLISHED) is strictly preserved.
"""

import sys
import os
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database.session import SessionLocal
from app.database.models import Evidence, Document
from app.evidence.citations import (
    extract_citations,
    validate_citations,
    sanitize_citations,
)
from app.ai.context_builder import AnalyticalContextBuilder
from app.ai.prompts import ANALYST_SYSTEM_PROMPT
from app.ai.analyst_agent import AnalystAgent
from app.ai.mock import MockProvider


def run_tests():
    print("=" * 70)
    print("AI EVIDENCE GROUNDING & CITATION ENFORCEMENT VERIFICATION")
    print("=" * 70)

    session = SessionLocal()
    tests_passed = 0
    total_tests = 9

    try:
        # Fetch or verify existing DB tokens
        existing_evs = session.query(Evidence).all()
        if not existing_evs:
            print("❌ No evidence records found in database. Seed data first.")
            return False

        db_token_1 = existing_evs[0].evidence_id
        db_token_2 = existing_evs[1].evidence_id if len(existing_evs) > 1 else "EVID-000002"
        invented_token = "EVID-999999"

        print(f"[*] Verified DB token 1: {db_token_1}")
        print(f"[*] Verified DB token 2: {db_token_2}")
        print(f"[*] Planted invented token: {invented_token}\n")

        # -------------------------------------------------------------
        # Test 1: Valid citation in authorized context & DB
        # -------------------------------------------------------------
        print("[TEST 1] Valid citation in authorized context & database...")
        text_1 = f"OBSERVED: Confirmed infrastructure anomaly reported in [{db_token_1}]."
        res_1 = validate_citations(session, text_1, authorized_tokens=[db_token_1])
        assert res_1["has_citations"] is True, "Should detect citations"
        assert res_1["is_fully_sourced"] is True, "Should be fully sourced"
        assert res_1["valid_citations"] == [db_token_1], f"Expected [{db_token_1}] in valid"
        assert res_1["invalid_citations"] == [], "Invalid list should be empty"
        print("  ✓ PASS: Valid citation recognized and verified.")
        tests_passed += 1

        # -------------------------------------------------------------
        # Test 2: Invented citation (not in DB, not authorized)
        # -------------------------------------------------------------
        print("[TEST 2] Invented citation (token does not exist in DB)...")
        text_2 = f"OBSERVED: Fabricated report mentioned in [{invented_token}]."
        res_2 = validate_citations(session, text_2, authorized_tokens=[db_token_1])
        assert res_2["is_fully_sourced"] is False, "Should NOT be fully sourced"
        assert res_2["valid_citations"] == [], "Valid citations should be empty"
        assert invented_token in res_2["invalid_citations"], "Invented token must be in invalid"
        assert invented_token in res_2["invented_citations"], "Invented token must be in invented"

        sanitized_2, was_sanitized = sanitize_citations(text_2, res_2["invalid_citations"])
        assert was_sanitized is True, "Must report sanitization performed"
        assert invented_token not in sanitized_2, "Invented token must NOT be in sanitized text"
        assert "[UNSUPPORTED REFERENCE EXCLUDED]" in sanitized_2, "Must contain exclusion marker"
        assert "CITATION INTEGRITY NOTICE" in sanitized_2, "Must contain integrity notice banner"
        print("  ✓ PASS: Invented citation rejected, neutralized, and flagged with notice.")
        tests_passed += 1

        # -------------------------------------------------------------
        # Test 3: Mixture of valid and invalid citations
        # -------------------------------------------------------------
        print("[TEST 3] Mixture of valid and invalid citations...")
        text_3 = (
            f"OBSERVED: Valid fact from [{db_token_1}], but secondary unverified claim from [{invented_token}]."
        )
        res_3 = validate_citations(session, text_3, authorized_tokens=[db_token_1])
        assert res_3["is_fully_sourced"] is False, "Should be False due to invented token"
        assert res_3["valid_citations"] == [db_token_1], "Valid token must be preserved"
        assert res_3["invalid_citations"] == [invented_token], "Invalid token must be identified"

        sanitized_3, _ = sanitize_citations(text_3, res_3["invalid_citations"])
        assert f"[{db_token_1}]" in sanitized_3, "Valid citation must remain intact"
        assert invented_token not in sanitized_3, "Invented citation must be removed"
        assert "[UNSUPPORTED REFERENCE EXCLUDED]" in sanitized_3, "Marker must replace invented citation"
        print("  ✓ PASS: Mixture correctly partitioned; valid kept, invalid neutralized.")
        tests_passed += 1

        # -------------------------------------------------------------
        # Test 4: No citations
        # -------------------------------------------------------------
        print("[TEST 4] No citations present in response...")
        text_4 = "OBSERVED: General overview without any explicit evidence tokens."
        res_4 = validate_citations(session, text_4, authorized_tokens=[db_token_1])
        assert res_4["has_citations"] is False, "has_citations should be False"
        assert res_4["is_fully_sourced"] is False, "is_fully_sourced should be False"
        assert res_4["valid_citations"] == []
        assert res_4["invalid_citations"] == []
        print("  ✓ PASS: Zero-citation text cleanly handled.")
        tests_passed += 1

        # -------------------------------------------------------------
        # Test 5: Duplicate citations deduplication
        # -------------------------------------------------------------
        print("[TEST 5] Duplicate citations handling...")
        text_5 = f"OBSERVED: Fact A [{db_token_1}] followed by Fact B [{db_token_1}] again."
        extracted_5 = extract_citations(text_5)
        assert len(extracted_5) == 1, f"Expected 1 unique token extracted, got {len(extracted_5)}"
        res_5 = validate_citations(session, text_5, authorized_tokens=[db_token_1])
        assert res_5["valid_citations"] == [db_token_1]
        assert len(res_5["valid_citations"]) == 1
        print("  ✓ PASS: Duplicate citations deduplicated successfully.")
        tests_passed += 1

        # -------------------------------------------------------------
        # Test 6: Token in DB but NOT in authorized context (Anti-arbitrary DB citation)
        # -------------------------------------------------------------
        print("[TEST 6] Token exists in DB but NOT authorized for current inquiry...")
        text_6 = f"OBSERVED: Citing an unrelated DB document [{db_token_2}]."
        # We explicitly authorize ONLY db_token_1 for this query:
        res_6 = validate_citations(session, text_6, authorized_tokens=[db_token_1])
        assert res_6["is_fully_sourced"] is False, "Must not be fully sourced"
        assert res_6["valid_citations"] == [], "Must not be valid"
        assert db_token_2 in res_6["invalid_citations"], "Must be marked invalid"
        assert db_token_2 in res_6["unauthorized_citations"], "Must be in unauthorized_citations"
        assert res_6["invented_citations"] == [], "Must not be in invented (exists in DB)"

        sanitized_6, _ = sanitize_citations(text_6, res_6["invalid_citations"])
        assert db_token_2 not in sanitized_6, "Unauthorized DB token must be excluded"
        assert "[UNSUPPORTED REFERENCE EXCLUDED]" in sanitized_6
        print("  ✓ PASS: DB-resident but unauthorized token strictly rejected and excluded.")
        tests_passed += 1

        # -------------------------------------------------------------
        # Test 7: Full Agent workflow sanitization on unauthorized citation
        # -------------------------------------------------------------
        print("[TEST 7] Full AnalystAgent workflow neutralizing unauthorized citation...")
        # Create a mock provider that intentionally outputs an unauthorized token
        class RogueProvider(MockProvider):
            def analyze(self, query_or_context, context_or_prompt=None):
                return (
                    "### 1. OBSERVED\n"
                    f"Rogue statement citing unauthorized token [{invented_token}].\n\n"
                    "### 2. COMPUTED\nVelocity is 1.2x.\n\n"
                    "### 3. INTERPRETED\nPossible coordinated narrative.\n\n"
                    "### 4. NOT ESTABLISHED\nAttribution is not established."
                )

        rogue_agent = AnalystAgent(session=session, provider=RogueProvider())
        agent_res = rogue_agent.answer_question("Check narrative status")
        assert invented_token not in agent_res["synthesis"], "Invented token must NOT appear in synthesis"
        assert "[UNSUPPORTED REFERENCE EXCLUDED]" in agent_res["synthesis"], "Marker must be present"
        assert "CITATION INTEGRITY NOTICE" in agent_res["synthesis"], "Notice banner must be present"
        assert len(agent_res["citation_audit"]["invalid_citations"]) >= 1, "Audit must record invalid"
        print("  ✓ PASS: Agent automatically sanitized rogue output and prepended notice.")
        tests_passed += 1

        # -------------------------------------------------------------
        # Test 8: Context Builder AUTHORIZED EVIDENCE TOKENS & instructions
        # -------------------------------------------------------------
        print("[TEST 8] Context Builder prompt structure & instructions...")
        builder = AnalyticalContextBuilder(session=session)
        ctx = builder.build_context("port bottleneck claims")
        prompt = builder.format_prompt(ctx)

        assert "AUTHORIZED EVIDENCE TOKENS" in prompt, "Prompt must contain AUTHORIZED EVIDENCE TOKENS header"
        assert "CITE ONLY AUTHORIZED TOKENS" in prompt, "Prompt must instruct CITE ONLY AUTHORIZED TOKENS"
        assert "NEVER INVENT CITATIONS" in prompt, "Prompt must instruct NEVER INVENT CITATIONS"
        assert "NO INFERENCE OF CITATIONS" in prompt, "Prompt must instruct NO INFERENCE OF CITATIONS"
        assert "NOT ESTABLISHED REQUIREMENT" in prompt, "Prompt must instruct NOT ESTABLISHED REQUIREMENT"
        assert "authorized_evidence_tokens" in ctx, "Context dict must have authorized_evidence_tokens"
        print("  ✓ PASS: Context builder generates strict authorized tokens header & rules.")
        tests_passed += 1

        # -------------------------------------------------------------
        # Test 9: 4-part taxonomy exact preservation
        # -------------------------------------------------------------
        print("[TEST 9] Exact 4-part taxonomy preservation across prompts & builders...")
        for required_heading in ["OBSERVED", "COMPUTED", "INTERPRETED", "NOT ESTABLISHED"]:
            assert required_heading in ANALYST_SYSTEM_PROMPT, f"{required_heading} missing in system prompt"
            assert required_heading in prompt, f"{required_heading} missing in formatted prompt"
        print("  ✓ PASS: 4-part analytical taxonomy strictly preserved across all layers.")
        tests_passed += 1

        print("\n" + "=" * 70)
        print(f"CITATION GROUNDING AUDIT RESULTS: {tests_passed}/{total_tests} TESTS PASSED (100%)")
        print("=" * 70)
        return True

    finally:
        session.close()


if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
