"""
Outbound-network safeguards beyond the collection kill switch (mission Phase E).

COLLECTION_KILL_SWITCH governs the collection layer only. Other code paths can send data to third
parties (translation providers, AI providers). This suite pins their policy WITHOUT any real network
traffic: every HTTP client is replaced by ``httpx.MockTransport`` or a recording fake, and a session-wide
guard makes any accidental real socket connection fail the test.

Covered:
  * offline startup: constructing the application's registries performs no network I/O;
  * mock mode makes no external calls;
  * a configured AI key alone does NOT route ingested documents to a live translation provider
    (TRANSLATION_EXTERNAL_ENABLED defaults to false; explicit opt-in required);
  * missing credentials never fall through to a live provider;
  * every live-provider HTTP client has an explicit, bounded timeout;
  * provider errors and log lines never contain the API key (including keys carried in URL query strings,
    which httpx logs at INFO);
  * the AST inventory of outbound HTTP call sites cannot grow unnoticed.
"""

from __future__ import annotations

import ast
import io
import logging
import socket
from pathlib import Path

import httpx
import pytest

from app.core.config import Settings, settings
from app.core.logging import SensitiveDataFilter, harden_third_party_loggers, redact_text

APP_DIR = Path(__file__).resolve().parents[1] / "app"
SENTINEL = "SENTINEL-SECRET-KEY-9f3a1c77"


@pytest.fixture(autouse=True)
def no_real_sockets(monkeypatch):
    """Any attempt to open a real connection in this module fails loudly."""
    def _blocked(*a, **k):
        raise AssertionError("a real network connection was attempted")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)


# --------------------------------------------------------------------------------------------------
# Policy defaults
# --------------------------------------------------------------------------------------------------

def test_external_translation_is_disabled_by_default():
    assert Settings.model_fields["TRANSLATION_EXTERNAL_ENABLED"].default is False
    assert Settings(_env_file=None).TRANSLATION_EXTERNAL_ENABLED is False


def test_env_example_does_not_enable_external_translation():
    text = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.strip().startswith("TRANSLATION_EXTERNAL_ENABLED"):
            assert line.strip().split("=", 1)[1].strip().lower() in ("false", "0", "")


def test_default_ai_provider_is_mock_and_offline():
    s = Settings(_env_file=None)
    assert s.AI_PROVIDER == "mock" and s.AI_ACTIVE_PROVIDER == "mock" and s.MOCK_ENABLED is True


# --------------------------------------------------------------------------------------------------
# Offline startup / mock mode
# --------------------------------------------------------------------------------------------------

def test_constructing_registries_performs_no_network_io():
    from app.ai.gateway import AIProviderGateway
    from app.collection.registry import CollectionProviderRegistry
    from app.translation.registry import TranslationRegistry

    AIProviderGateway()
    CollectionProviderRegistry()
    reg = TranslationRegistry()
    assert reg.get_active_provider().provider_name.lower().startswith("mock")


def test_mock_translation_makes_no_http_calls(monkeypatch):
    from app.translation.registry import TranslationRegistry

    def _fail(*a, **k):
        raise AssertionError("httpx.Client must not be constructed in mock mode")

    monkeypatch.setattr(httpx, "Client", _fail)
    res = TranslationRegistry().get_active_provider().translate("Bonjour le monde", "fr", "en")
    assert res.provider.lower().startswith("mock")


@pytest.mark.parametrize("key_field", ["GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_COMPAT_API_KEY"])
def test_configured_ai_key_alone_does_not_enable_live_translation(monkeypatch, key_field):
    from app.translation.registry import TranslationRegistry

    monkeypatch.setattr(settings, "TRANSLATION_EXTERNAL_ENABLED", False)
    monkeypatch.setattr(settings, "GEMINI_ENABLED", True)
    monkeypatch.setattr(settings, key_field, SENTINEL)
    active = TranslationRegistry().get_active_provider()
    assert active.provider_name.lower().startswith("mock"), f"{key_field} alone selected {active.provider_name}"


def test_explicit_opt_in_is_required_and_then_selects_the_live_provider(monkeypatch):
    from app.translation.registry import TranslationRegistry

    monkeypatch.setattr(settings, "GEMINI_ENABLED", True)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", SENTINEL)
    monkeypatch.setattr(settings, "TRANSLATION_EXTERNAL_ENABLED", True)
    assert "gemini" in TranslationRegistry().get_active_provider().provider_name.lower()


def test_missing_credentials_never_fall_through_to_a_live_provider(monkeypatch):
    from app.translation.registry import TranslationRegistry

    monkeypatch.setattr(settings, "TRANSLATION_EXTERNAL_ENABLED", True)  # opted in, but no keys
    for f in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_COMPAT_API_KEY"):
        monkeypatch.setattr(settings, f, "")
    assert TranslationRegistry().get_active_provider().provider_name.lower().startswith("mock")


def test_ingestion_translation_hook_cannot_reach_the_network_by_default(monkeypatch):
    """The ingest hook calls the translation service; with a key set but no opt-in it must stay offline."""
    from app.translation.registry import TranslationRegistry
    from app.translation.service import TranslationService

    monkeypatch.setattr(settings, "TRANSLATION_EXTERNAL_ENABLED", False)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", SENTINEL)

    def _fail(*a, **k):
        raise AssertionError("a live translation request was attempted without opt-in")

    monkeypatch.setattr(httpx, "Client", _fail)
    svc = TranslationService(registry=TranslationRegistry())
    assert svc.registry.get_active_provider().provider_name.lower().startswith("mock")


# --------------------------------------------------------------------------------------------------
# Timeouts
# --------------------------------------------------------------------------------------------------

def test_translation_providers_have_explicit_bounded_timeouts():
    from app.translation.registry import TranslationRegistry

    reg = TranslationRegistry()
    for key in ("gemini", "openrouter", "openai_compatible", "ollama"):
        t = reg.get_provider(key).timeout
        assert isinstance(t, (int, float)) and 0 < t <= 60, f"{key}: timeout {t!r} must be explicit and <= 60 s"


def test_all_outbound_httpx_clients_pass_an_explicit_timeout():
    """AST scan: every ``httpx.Client(...)`` / ``AsyncClient(...)`` in app/ must name ``timeout=``."""
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("Client", "AsyncClient") and ast.unparse(node.func.value) == "httpx":
                if "timeout" not in {k.arg for k in node.keywords}:
                    offenders.append(f"{path.relative_to(APP_DIR)}:{node.lineno}")
    assert not offenders, f"httpx clients without an explicit timeout: {offenders}"


def test_outbound_http_call_site_inventory_is_pinned():
    """
    Adding a new place that talks to the network must be a conscious decision: update this inventory
    (and the policy docs) in the same change. Collection-layer egress is covered by test_collection_safeguards.
    """
    allowed = {
        "ai/gemini.py", "ai/openai_compatible.py", "ai/nvidia.py",
        "translation/providers/gemini.py", "translation/providers/openai_compatible.py",
        "translation/providers/ollama.py",
    }
    found = set()
    for path in APP_DIR.rglob("*.py"):
        rel = path.relative_to(APP_DIR).as_posix()
        if rel.startswith("collection/"):
            continue
        src = path.read_text(encoding="utf-8")
        if any(tok in src for tok in ("httpx.Client", "httpx.AsyncClient", "httpx.get(", "httpx.post(",
                                       "requests.get(", "requests.post(", "urllib.request", "urlopen(", "aiohttp")):
            found.add(rel)
    assert found <= allowed, f"new outbound HTTP call site(s) outside the audited set: {sorted(found - allowed)}"


# --------------------------------------------------------------------------------------------------
# Secret handling
# --------------------------------------------------------------------------------------------------

def test_translation_error_messages_never_contain_the_api_key():
    from app.translation.providers.gemini import GeminiTranslationProvider

    def boom(request: httpx.Request):
        raise httpx.ConnectError(f"cannot connect to {request.url}")

    real_client = httpx.Client

    def patched(*a, **k):
        k["transport"] = httpx.MockTransport(boom)
        return real_client(*a, **k)

    prov = GeminiTranslationProvider(api_key=SENTINEL, model="gemini-test", base_url="https://example.invalid/v1beta", timeout=5.0)
    import unittest.mock as um

    with um.patch.object(httpx, "Client", patched):
        res = prov.translate("Bonjour", "fr", "en")
    assert SENTINEL not in (res.error_message or "")
    assert res.translated_text is None


def test_redact_text_masks_url_borne_keys_and_headers():
    out = redact_text(f"GET https://h/v1/models/x:generateContent?key={SENTINEL}&alt=json and Authorization: Bearer {SENTINEL}")
    assert SENTINEL not in out and "[REDACTED]" in out
    assert "alt=json" in out, "non-secret parameters must survive"


def test_log_filter_redacts_message_arguments_not_just_the_format_string():
    stream = io.StringIO()
    lg = logging.getLogger("egress.test.args")
    lg.handlers.clear()
    h = logging.StreamHandler(stream)
    h.addFilter(SensitiveDataFilter())
    lg.addHandler(h)
    lg.setLevel(logging.INFO)
    lg.propagate = False
    lg.info("HTTP Request: %s %s", "POST", f"https://x/y?key={SENTINEL}")
    assert SENTINEL not in stream.getvalue() and "[REDACTED]" in stream.getvalue()


def test_httpx_request_logging_cannot_leak_url_keys_even_at_info_level():
    """Regression: httpx logs the full URL at INFO; Gemini puts the API key in the query string."""
    harden_third_party_loggers()
    stream = io.StringIO()
    root = logging.getLogger()
    handler = logging.StreamHandler(stream)
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))) as c:
            c.post(f"https://example.invalid/v1beta/models/m:generateContent?key={SENTINEL}", json={})
        # Also simulate a host that raises httpx's level back to INFO.
        logging.getLogger("httpx").setLevel(logging.INFO)
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))) as c:
            c.post(f"https://example.invalid/v1beta/models/m:generateContent?key={SENTINEL}", json={})
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        harden_third_party_loggers()
    assert SENTINEL not in stream.getvalue()


# --------------------------------------------------------------------------------------------------
# Collection limits (batch cap) remain enforced when providers misbehave
# --------------------------------------------------------------------------------------------------

def test_batch_cap_is_enforced_even_if_a_provider_returns_far_more_items():
    from datetime import datetime, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.collection.base import CollectionProvider
    from app.collection.models import CollectionItem
    from app.collection.orchestrator import CollectionOrchestrator, SystemContext
    from app.collection.registry import CollectionProviderRegistry
    from app.database.models import Base, Document

    class Flood(CollectionProvider):
        def __init__(self):
            super().__init__(provider_key="flood", provider_name="Flood", unauthenticated_capable=True)

        def discover(self, query, parameters=None):
            return [
                CollectionItem(source=f"S{i}", source_type="news", platform="Mock", collection_provider="flood",
                               collected_at=datetime.now(timezone.utc), item_url=f"https://wire.example.org/{i}",
                               title=f"Headline {i}", content=f"Unique body text number {i} " * 3, query=query)
                for i in range(200)
            ]

        def normalize(self, raw_record, query=None):
            return raw_record

        def capabilities(self):
            return {}

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    reg = CollectionProviderRegistry()
    reg.register(Flood())
    prev = settings.COLLECTION_KILL_SWITCH
    settings.COLLECTION_KILL_SWITCH = False
    try:
        CollectionOrchestrator(s, registry=reg).execute_collection(["q"], ["flood"], system_context=SystemContext("pytest"))
    finally:
        settings.COLLECTION_KILL_SWITCH = prev
    assert s.query(Document).count() <= 10


def test_concurrent_runs_cannot_exceed_the_per_run_cap_collectively_per_run():
    """Each run is capped independently at 10 new documents; threads cannot raise a single run's cap."""
    import threading
    from datetime import datetime, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.collection.base import CollectionProvider
    from app.collection.models import CollectionItem
    from app.collection.orchestrator import CollectionOrchestrator, SystemContext, MAX_ALLOWED_NEW_DOCUMENTS
    from app.collection.registry import CollectionProviderRegistry
    from app.database.models import Base, CollectionRun

    class Flood(CollectionProvider):
        def __init__(self):
            super().__init__(provider_key="flood", provider_name="Flood", unauthenticated_capable=True)

        def discover(self, query, parameters=None):
            return [
                CollectionItem(source=f"S{i}", source_type="news", platform="Mock", collection_provider="flood",
                               collected_at=datetime.now(timezone.utc), item_url=f"https://wire.example.org/{query}/{i}",
                               title=f"H {query} {i}", content=f"Body {query} number {i} unique text " * 3, query=query)
                for i in range(50)
            ]

        def normalize(self, raw_record, query=None):
            return raw_record

        def capabilities(self):
            return {}

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    reg = CollectionProviderRegistry()
    reg.register(Flood())
    prev = settings.COLLECTION_KILL_SWITCH
    settings.COLLECTION_KILL_SWITCH = False
    lock = threading.Lock()
    results, errors = [], []

    def worker(q):
        try:
            with lock:  # SQLite in-memory + StaticPool is single-connection; serialise, but runs are distinct requests
                s = Session()
                run = CollectionOrchestrator(s, registry=reg).execute_collection([q], ["flood"], system_context=SystemContext("pytest"))
                results.append(run.items_new)
                s.close()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    try:
        threads = [threading.Thread(target=worker, args=(f"q{i}",)) for i in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    finally:
        settings.COLLECTION_KILL_SWITCH = prev
    assert not errors, errors
    assert results and all(n <= MAX_ALLOWED_NEW_DOCUMENTS for n in results), results
