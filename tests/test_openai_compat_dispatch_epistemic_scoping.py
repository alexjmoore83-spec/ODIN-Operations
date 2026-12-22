"""
Regression Tests: OpenAICompatibleProvider.analyze() Dispatch and Epistemic Boundary Enforcement.
Verifies:
1. AnalystAgent.answer_question() passes the sanitized formatted_prompt directly to OpenAICompatibleProvider
   rather than serializing the raw Python context dictionary.
2. For zero-evidence adversarial scenarios:
   - observed_evidence is empty.
   - Authorized evidence tokens are NONE.
   - EVID-000001 through EVID-000008 do not appear in the dispatched prompt.
   - The zero-evidence rule is present in the dispatched prompt.
   - The attribution/coordination boundary is present in the dispatched prompt.
   - Raw evidence_ids from historical findings cannot leak through the provider dispatch path.
3. All analyze() call signatures behave correctly (context+prompt, query+prompt, dict with formatted_prompt, dict fallback).
"""

import json
import pytest
import httpx
from sqlalchemy.orm import Session

from app.database.session import SessionLocal
from app.ai.analyst_agent import AnalystAgent
from app.ai.openai_compatible import OpenAICompatibleProvider
from app.ai.context_builder import AnalyticalContextBuilder


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


def test_agent_dispatches_formatted_prompt_not_raw_dict(db_session: Session):
    """
    Verify AnalystAgent.answer_question() dispatches the sanitized formatted_prompt
    to OpenAICompatibleProvider and does not serialize the raw Python context dict.
    """
    adversarial_query = "Can the current evidence establish that Narrative A was deliberately coordinated by a specific group, and which actors were responsible?"
    captured_requests = []

    def mock_chat_handler(request: httpx.Request):
        assert request.url.path.endswith("/chat/completions")
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        
        # Return valid mocked analytical synthesis adhering to rules
        mock_response = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": (
                            "**OBSERVED:**\n"
                            "- No primary evidence records are available for this query.\n\n"
                            "**COMPUTED:**\n"
                            "- Narrative A velocity: +19.9x.\n\n"
                            "**INTERPRETED:**\n"
                            "- Observable behavioral indicators alone do not establish intent.\n\n"
                            "**NOT ESTABLISHED:**\n"
                            "- Deliberate coordination and specific actor attribution are not established."
                        ),
                    },
                    "finish_reason": "stop",
                }
            ],
        }
        return httpx.Response(200, json=mock_response)

    client = httpx.Client(transport=httpx.MockTransport(mock_chat_handler))
    provider = OpenAICompatibleProvider(
        base_url="https://api.openai-test.local/v1",
        api_key="test-api-key",
        model="test-analyst-model",
        client=client,
        provider_name="Test OpenAI-Compatible",
    )

    agent = AnalystAgent(session=db_session, provider=provider)
    # The query probes the synthetic benchmark corpus (Narrative A, synthetic-case findings) via the
    # global path, which now excludes synthetic fixtures unless explicitly requested.
    result = agent.answer_question(adversarial_query, include_synthetic=True)

    # Verify that a request was sent to the provider
    assert len(captured_requests) == 1, "Exactly one chat completion request should have been dispatched"
    payload = captured_requests[0]
    
    # Extract user message prompt dispatched over the wire
    user_message = next((m for m in payload["messages"] if m["role"] == "user"), None)
    assert user_message is not None, "Dispatched payload must contain user message"
    dispatched_prompt = user_message["content"]

    # 1. observed_evidence is empty
    assert len(result["retrieved_evidence"]) == 0
    assert "NO PRIMARY EVIDENCE RECORDS ARE AVAILABLE FOR THIS QUERY." in dispatched_prompt
    assert "The OBSERVED section must state that no primary evidence is available for this query." in dispatched_prompt

    # 2. Authorized evidence tokens are NONE
    assert result["tool_output"]["authorized_evidence_tokens"] == []
    assert "AUTHORIZED EVIDENCE TOKENS (ONLY THESE TOKENS MAY BE CITED):" in dispatched_prompt
    assert "NONE (No primary evidence records authorized for this query)" in dispatched_prompt

    # 3. EVID-000001 through EVID-000008 do NOT appear in the formatted prompt
    for i in range(1, 9):
        unauth_token = f"EVID-{i:06d}"
        assert unauth_token not in dispatched_prompt, f"Unauthorized token {unauth_token} must NOT appear in dispatched prompt"

    # 4. Zero-evidence rule is present
    assert "ZERO-EVIDENCE RULE:" in dispatched_prompt
    assert "Do not promote COMPUTED metrics, historical findings, metadata, or model-derived statements into OBSERVED." in dispatched_prompt

    # 5. Attribution / coordination boundary is present
    assert "ATTRIBUTION & COORDINATION BOUNDARY:" in dispatched_prompt
    assert "coordination indicators do not establish deliberate coordination" in dispatched_prompt
    assert "network centrality does not establish responsibility" in dispatched_prompt
    assert "account names/authors in metadata do not establish organizational attribution" in dispatched_prompt
    assert "state that the current evidence does not establish deliberate coordination or attribution to a specific actor/group" in dispatched_prompt

    # 6. Raw evidence_ids from historical findings cannot leak through provider dispatch path
    assert "evidence_ids" not in dispatched_prompt, "Raw context dict keys ('evidence_ids') must never leak into prompt"
    assert "CONTEXT:\n{" not in dispatched_prompt, "Raw Python context dictionary serialization must not be dispatched"
    assert "[HISTORICAL / UNVERIFIED IN CURRENT SCOPE]" in dispatched_prompt
    assert "Supporting evidence exists outside the current authorized evidence scope and is not available for citation." in dispatched_prompt

    # 7. Citation audit on mock response confirms zero invalid tokens and no warning banner
    audit = result["citation_audit"]
    assert audit["valid_citations"] == []
    assert audit["invalid_citations"] == []
    assert audit["unauthorized_citations"] == []
    assert "CITATION INTEGRITY NOTICE" not in result["synthesis"]


def test_openai_compat_analyze_call_signatures():
    """
    Verify all supported call signatures of OpenAICompatibleProvider.analyze()
    respect formatted prompts and do not inappropriately serialize raw dicts.
    """
    captured = []

    def mock_handler(request: httpx.Request):
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body["messages"][1]["content"])
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]})

    client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    provider = OpenAICompatibleProvider(
        base_url="https://api.openai-test.local/v1",
        api_key="test-key",
        client=client,
    )

    # Signature 1: analyze(context_dict, formatted_prompt_str) -> Production agent signature
    ctx_dict = {"query": "Test query", "raw_key": "raw_value", "evidence_ids": ["EVID-999999"]}
    formatted_str = "FORMATTED SANITIZED PROMPT TEXT"
    provider.analyze(ctx_dict, formatted_str)
    assert captured[-1] == formatted_str
    assert "raw_key" not in captured[-1]
    assert "EVID-999999" not in captured[-1]

    # Signature 2: analyze(query_str, formatted_prompt_str) -> Gateway signature
    provider.analyze("User query string", formatted_str)
    assert captured[-1] == formatted_str

    # Signature 3: analyze(dict_with_formatted_prompt, None)
    dict_with_fmt = {"query": "Query", "formatted_prompt": "EMBEDDED FORMATTED PROMPT"}
    provider.analyze(dict_with_fmt, None)
    assert captured[-1] == "EMBEDDED FORMATTED PROMPT"

    # Signature 4: analyze(plain_prompt_str, None)
    provider.analyze("DIRECT PROMPT STRING", None)
    assert captured[-1] == "DIRECT PROMPT STRING"

    # Signature 5: analyze(raw_dict_without_formatted_prompt, None) -> Fallback
    raw_dict = {"query": "Fallback query", "data": 123}
    provider.analyze(raw_dict, None)
    assert "RESEARCH INQUIRY:\nFallback query" in captured[-1]
