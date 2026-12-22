"""
AI provider failure handling and grounding (mission Phase H). All providers are mocks; no network.

Pins that:
  * offline operation needs no credentials (mock is the default and answers without any HTTP client);
  * "specific" routing refuses silent substitution: a failing chosen provider yields an explicit failure,
    not a different provider's answer;
  * "automatic"/"fallback" routing discloses substitution (fallback_used + history) and any error text is
    stripped of configured secrets;
  * a provider exception surfaced in the UI cannot leak an API key (including a key in the request URL);
  * a failed request creates no finding and no evidence;
  * model output cannot launder fabricated or cross-case citations into a response.
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.ai.analyst_agent import AnalystAgent
from app.ai.base import AIProvider
from app.core.config import settings
from app.database.models import AnalyticFinding, Base, Evidence, Investigation
from app.ui.workspace_widgets import ai_failure_message, _redact_provider_error

SENTINEL = "SENTINEL-AI-KEY-5d2e8b10aa"


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    s.add(Investigation(id=1, title="Case", research_question="q", status="OPEN"))
    s.commit()
    try:
        yield s
    finally:
        s.close()


def test_mock_provider_answers_with_no_credentials_and_no_http(session, monkeypatch):
    def _fail(*a, **k):
        raise AssertionError("no HTTP client may be constructed in mock mode")

    monkeypatch.setattr(httpx, "Client", _fail)
    for f in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_CLOUD_API_KEY", "OPENAI_COMPAT_API_KEY", "NVIDIA_API_KEY"):
        monkeypatch.setattr(settings, f, "")
    monkeypatch.setattr(settings, "AI_ROUTING_MODE", "specific")
    monkeypatch.setattr(settings, "AI_ACTIVE_PROVIDER", "mock")
    res = AnalystAgent(session).answer_question("What narratives are active?", investigation_id=None)
    assert res.get("synthesis")
    assert "mock" in str(res.get("provider_name", res.get("provider", ""))).lower()


class _Boom(AIProvider):
    """A provider whose request fails with an error that embeds the secret (as httpx errors can)."""

    def generate(self, prompt, system_prompt=None, temperature=None, max_tokens=None):
        raise httpx.ConnectError(f"cannot reach https://example.invalid/v1beta/models/m:generateContent?key={SENTINEL}")

    def analyze(self, query_or_context, context_or_prompt=None):
        return self.generate("x")

    def connection_test(self):
        return {"success": False, "latency_ms": 0.0, "message": "down", "model": "boom-1"}


def _gateway_with_boom(monkeypatch):
    from app.ai.gateway import AIProviderGateway

    gw = AIProviderGateway()
    gw._providers["gemini"] = _Boom()
    monkeypatch.setattr(settings, "GEMINI_API_KEY", SENTINEL)
    monkeypatch.setattr(settings, "GEMINI_ENABLED", True)
    return gw


def test_specific_mode_failure_is_explicit_and_not_silently_substituted(monkeypatch):
    gw = _gateway_with_boom(monkeypatch)
    res = gw.synthesize({"q": "x"}, prompt="p", mode="specific", specific_provider="gemini")
    assert res["success"] is False
    assert res["fallback_used"] is False
    assert "mock" not in str(res.get("provider_key", "")).lower()
    assert SENTINEL not in str(res), "error text must be stripped of the configured key"


def test_automatic_mode_discloses_substitution_and_redacts_errors(monkeypatch):
    gw = _gateway_with_boom(monkeypatch)
    res = gw.synthesize({"q": "x"}, prompt="p", mode="automatic")
    assert res["fallback_used"] is True and res["fallback_history"], "substitution must be disclosed"
    assert SENTINEL not in str(res)
    assert any(h["provider_key"] == "gemini" for h in res["fallback_history"])


def test_ui_failure_message_never_contains_a_url_borne_key():
    err = f"ConnectError: cannot reach https://example.invalid/models/m:generateContent?key={SENTINEL}&alt=sse"
    msg = ai_failure_message("q", "global", err, None)
    assert SENTINEL not in msg["error"] and "[REDACTED]" in msg["error"]
    assert msg["success"] is False and msg["synthesis"] == "", "a failure must not carry an invented answer"


def test_ui_failure_message_redacts_a_configured_key_even_without_a_recognisable_pattern(monkeypatch):
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", SENTINEL)
    assert SENTINEL not in _redact_provider_error(f"upstream said: invalid credential {SENTINEL} for account")


def test_failed_specific_provider_returns_explicit_failure_without_secrets_and_creates_nothing(session, monkeypatch):
    monkeypatch.setattr(settings, "AI_ROUTING_MODE", "specific")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", SENTINEL)
    res = AnalystAgent(session, provider=_Boom()).answer_question("Summarize", investigation_id=None)
    assert res["success"] is False and res["fallback_used"] is False
    assert SENTINEL not in str(res), "the agent's own error path must not return a URL-borne key"
    assert str(res["synthesis"]).startswith("Error:"), "the failure must be explicit, not an invented answer"
    assert session.query(AnalyticFinding).count() == 0
    assert session.query(Evidence).count() == 0


def test_model_output_cannot_launder_fabricated_citations(session):
    """The citation firewall neutralizes a fabricated token that a provider invents."""
    from app.evidence.citations import audit_synthesis_citations

    audit = audit_synthesis_citations(session, "OBSERVED: a claim [EVID-424242].", authorized_tokens=[], investigation_id=1)
    assert "EVID-424242" not in audit["sanitized_text"]
    assert "EVID-424242" in audit["invalid_citations"]
