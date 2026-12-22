"""
WS-C regression suite: collection integrity, provenance, provider hardening and case bundles.

Every test is hermetic: providers are mocks or have ``_http_get`` / ``safe_http_get`` patched;
no test performs network I/O, and all databases are in-memory SQLite.
"""

from __future__ import annotations

import json
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth.models import Role, User
from app.collection.base import CollectionProvider
from app.collection.deduplication import ingest_collected_item
from app.collection.metrics import reconcile_collection_run_metrics
from app.collection.models import CollectionItem
from app.collection.orchestrator import (
    CollectionKillSwitchEngagedError,
    CollectionOrchestrator,
    InvalidCollectionLimitError,
    SystemContext,
)
from app.collection.registry import CollectionProviderRegistry
from app.collection.security import (
    RedirectSecurityError,
    SSRFSecurityError,
    UnauthorizedCollectionError,
    XMLSecurityError,
    safe_http_get,
)
from app.core.security import compute_sha256
from app.database.models import (
    AnalyticFinding,
    Base,
    CollectionJob,
    CollectionRun,
    Document,
    DocumentAppearance,
    Evidence,
    EvidenceHypothesisEvaluation,
    Hypothesis,
    Investigation,
    Source,
    WatchlistRun,
)
from app.watchlists.service import WatchlistService

BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>
<rss><channel><item><title>&lol2;</title></item></channel></rss>"""


# ---------------------------------------------------------------------------
# Fixtures & helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def kill_switch():
    from app.core.config import settings

    original = getattr(settings, "COLLECTION_KILL_SWITCH", False)
    settings.COLLECTION_KILL_SWITCH = True
    try:
        yield
    finally:
        settings.COLLECTION_KILL_SWITCH = original


def make_user(username="analyst_x", role=Role.ANALYST, scoped=None, active=True) -> User:
    return User(
        username=username,
        role=role,
        password_hash="x",
        is_active=active,
        authorized_investigation_ids=scoped,
    )


def make_item(i: int, *, content=True, source="Wire", url=None, provider="mock", query="q") -> CollectionItem:
    return CollectionItem(
        source=source,
        source_type="news",
        platform="Mock",
        collection_provider=provider,
        collected_at=datetime.now(timezone.utc),
        item_url=url or f"https://wire.example.org/item/{i}",
        title=f"Headline {i}",
        content=f"Full body text number {i}." if content else None,
        snippet=None if content else f"Snippet {i}",
        query=query,
    )


class MockProvider(CollectionProvider):
    def __init__(self, key="mock", items=None):
        super().__init__(provider_key=key, provider_name=f"Mock {key}", unauthenticated_capable=True)
        self.items = list(items or [])
        self.calls = 0

    def discover(self, query, parameters=None):
        self.calls += 1
        return list(self.items)

    def normalize(self, raw_record, query=None):
        return raw_record

    def capabilities(self):
        return {}


def registry_with(*providers) -> CollectionProviderRegistry:
    reg = CollectionProviderRegistry()
    for p in providers:
        reg.register(p)
    return reg


def make_investigations(db, n=2):
    invs = [Investigation(title=f"Case {i}", research_question=f"Q{i}") for i in range(1, n + 1)]
    db.add_all(invs)
    db.commit()
    return invs


# ---------------------------------------------------------------------------
# 1. Watchlist execution: authorization, cap, kill switch, operator audit
# ---------------------------------------------------------------------------

def test_watchlist_unauthenticated_execution_fails_closed(db):
    prov = MockProvider(items=[make_item(1)])
    svc = WatchlistService(db, registry=registry_with(prov))
    wl = svc.create_watchlist(name="WL", queries=["q"], providers=["mock"], system_context=SystemContext("test-setup"))

    with pytest.raises(UnauthorizedCollectionError):
        svc.run_watchlist(wl.id)

    assert prov.calls == 0
    assert db.query(WatchlistRun).count() == 0
    assert db.query(Document).count() == 0


def test_watchlist_inactive_user_refused(db):
    prov = MockProvider(items=[make_item(1)])
    svc = WatchlistService(db, registry=registry_with(prov))
    wl = svc.create_watchlist(name="WL", queries=["q"], providers=["mock"], system_context=SystemContext("test-setup"))
    with pytest.raises(UnauthorizedCollectionError):
        svc.run_watchlist(wl.id, user=make_user(active=False))
    assert prov.calls == 0


def test_watchlist_requires_investigation_access(db):
    inv1, inv2 = make_investigations(db)
    prov = MockProvider(items=[make_item(1)])
    svc = WatchlistService(db, registry=registry_with(prov))
    wl = svc.create_watchlist(name="WL", queries=["q"], providers=["mock"], investigation_id=inv2.id, system_context=SystemContext("test-setup"))

    scoped = make_user(scoped=[inv1.id])
    with pytest.raises(UnauthorizedCollectionError, match="Investigation"):
        svc.run_watchlist(wl.id, user=scoped)
    assert prov.calls == 0

    allowed = make_user(username="analyst_ok", scoped=[inv2.id])
    run = svc.run_watchlist(wl.id, user=allowed)
    assert run.items_new == 1
    assert svc.get_run_audit(run)["initiated_by"] == "analyst_ok"


def test_watchlist_enforces_new_document_cap_across_whole_run(db):
    p1 = MockProvider("p1", [make_item(i, url=f"https://a.example.org/{i}") for i in range(8)])
    p2 = MockProvider("p2", [make_item(100 + i, url=f"https://b.example.org/{i}") for i in range(8)])
    svc = WatchlistService(db, registry=registry_with(p1, p2))
    wl = svc.create_watchlist(name="Cap", queries=["q1", "q2"], providers=["p1", "p2"], system_context=SystemContext("test-setup"))

    run = svc.run_watchlist(wl.id, system_context=SystemContext("pytest"))

    assert db.query(Document).count() == 10
    audit = svc.get_run_audit(run)
    assert audit["initiated_by"] == "SYSTEM (pytest)"
    assert audit["limit_reached"] is True
    assert audit["records_ingested_new"] == 10
    assert audit["max_new_documents"] == 10

    audit_run = db.query(CollectionRun).filter_by(run_id=run.run_id).one()
    metrics = reconcile_collection_run_metrics(audit_run)
    assert metrics["identity_holds"], metrics
    assert metrics["new_documents"] == 10
    assert metrics["unprocessed_due_to_limit"] > 0


def test_watchlist_cap_parameter_validated(db):
    svc = WatchlistService(db, registry=registry_with(MockProvider()))
    wl = svc.create_watchlist(name="WL", queries=["q"], providers=["mock"], system_context=SystemContext("test-setup"))
    with pytest.raises(InvalidCollectionLimitError):
        svc.run_watchlist(wl.id, system_context=SystemContext("pytest"), max_new_documents=11)
    run = svc.run_watchlist(wl.id, system_context=SystemContext("pytest"), max_new_documents=3)
    assert svc.get_run_audit(run)["max_new_documents"] == 3


def test_watchlist_respects_kill_switch(db, kill_switch):
    prov = MockProvider(items=[make_item(1)])
    svc = WatchlistService(db, registry=registry_with(prov))
    wl = svc.create_watchlist(name="WL", queries=["q"], providers=["mock"], system_context=SystemContext("test-setup"))
    with pytest.raises(CollectionKillSwitchEngagedError):
        svc.run_watchlist(wl.id, system_context=SystemContext("pytest"))
    assert prov.calls == 0
    assert db.query(WatchlistRun).count() == 0


def test_watchlist_filtered_items_are_accounted(db):
    items = [make_item(1, url="https://keep.example.org/1"), make_item(2, url="https://drop.example.net/2")]
    svc = WatchlistService(db, registry=registry_with(MockProvider(items=items)))
    wl = svc.create_watchlist(name="WL", queries=["q"], providers=["mock"], domains=["keep.example.org"], system_context=SystemContext("test-setup"))
    run = svc.run_watchlist(wl.id, system_context=SystemContext("pytest"))
    audit_run = db.query(CollectionRun).filter_by(run_id=run.run_id).one()
    metrics = reconcile_collection_run_metrics(audit_run)
    assert metrics["filtered_out"] == 1
    assert metrics["identity_holds"], metrics


def test_watchlist_scheduler_uses_system_context(db):
    from datetime import timedelta
    from app.watchlists.scheduler import WatchlistScheduler

    reg = registry_with(MockProvider(items=[make_item(1)]))
    svc = WatchlistService(db, registry=reg)
    wl = svc.create_watchlist(name="Sched", queries=["q"], providers=["mock"], schedule="hourly", enabled=True, system_context=SystemContext("test-setup"))
    wl.next_run_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.commit()

    sched = WatchlistScheduler(db)
    sched.service = svc
    runs = sched.process_due_watchlists()
    assert len(runs) == 1
    assert svc.get_run_audit(runs[0])["initiated_by"].startswith("SYSTEM (watchlist_scheduler_")


# ---------------------------------------------------------------------------
# 2. Orchestrator: investigation access, run_job attribution, durable audit
# ---------------------------------------------------------------------------

def test_orchestrator_refuses_scoped_analyst_outside_investigation(db):
    inv1, inv2 = make_investigations(db)
    prov = MockProvider(items=[make_item(1)])
    orch = CollectionOrchestrator(db, registry=registry_with(prov))
    with pytest.raises(UnauthorizedCollectionError, match="Investigation"):
        orch.execute_collection(["q"], ["mock"], investigation_id=inv2.id, user=make_user(scoped=[inv1.id]))
    assert prov.calls == 0
    assert db.query(CollectionRun).count() == 0

    run = orch.execute_collection(["q"], ["mock"], investigation_id=inv1.id, user=make_user(scoped=[inv1.id]))
    assert run.status == "SUCCESS"


def test_run_job_attributes_user_and_fails_closed(db):
    inv1, inv2 = make_investigations(db)
    job = CollectionJob(name="Job", investigation_id=inv2.id, queries_json='["q"]', providers_json='["mock"]')
    db.add(job)
    db.commit()
    prov = MockProvider(items=[make_item(1)])
    orch = CollectionOrchestrator(db, registry=registry_with(prov))

    with pytest.raises(UnauthorizedCollectionError):
        orch.run_job(job.id, user=make_user(scoped=[inv1.id]))
    db.refresh(job)
    assert job.status != "RUNNING"
    assert prov.calls == 0

    run = orch.run_job(job.id, user=make_user(username="ui_analyst", scoped=[inv2.id]))
    assert run.operator == "ui_analyst"

    run_sys = orch.run_job(job.id)
    assert run_sys.operator == f"SYSTEM (job_{job.id})"


def test_execute_collection_respects_kill_switch(db, kill_switch):
    prov = MockProvider(items=[make_item(1)])
    orch = CollectionOrchestrator(db, registry=registry_with(prov))
    with pytest.raises(CollectionKillSwitchEngagedError):
        orch.execute_collection(["q"], ["mock"], system_context=SystemContext("pytest"))
    assert prov.calls == 0
    assert db.query(CollectionRun).count() == 0


def test_collection_run_audit_survives_failed_ingestion_commit(db):
    prov = MockProvider(items=[make_item(i) for i in range(3)])
    orch = CollectionOrchestrator(db, registry=registry_with(prov))

    real_commit = db.commit
    calls = {"n": 0}

    def flaky_commit():
        calls["n"] += 1
        if calls["n"] == 2:  # 1 = RUNNING audit record, 2 = ingested content, 3 = final audit
            raise RuntimeError("simulated disk I/O error")
        return real_commit()

    with patch.object(db, "commit", side_effect=flaky_commit):
        run = orch.execute_collection(["q"], ["mock"], system_context=SystemContext("pytest"))

    persisted = db.query(CollectionRun).filter_by(run_id=run.run_id).one()
    assert persisted.status == "FAILED"
    meta = persisted.get_audit_metadata()
    assert meta["ingestion_commit_failed"] is True
    assert meta["initiated_by"] == "SYSTEM (pytest)"
    assert db.query(Document).count() == 0
    metrics = reconcile_collection_run_metrics(persisted)
    assert metrics["rolled_back"] == 3
    assert metrics["identity_holds"], metrics


def test_orchestrator_tracks_snippet_vs_full_text_new_documents(db):
    items = [make_item(1), make_item(2, content=False), make_item(3, content=False)]
    orch = CollectionOrchestrator(db, registry=registry_with(MockProvider(items=items)))
    run = orch.execute_collection(["q"], ["mock"], system_context=SystemContext("pytest"))
    m = reconcile_collection_run_metrics(run)
    assert m["snippet_split_available"] is True
    assert m["new_full_text_documents"] == 1
    assert m["new_snippet_only_documents"] == 2
    assert m["identity_holds"]


def test_orchestrator_metrics_identity_with_limit_and_rejections(db):
    items = [make_item(i) for i in range(12)]
    items.insert(3, CollectionItem(source="x", source_type="news", platform="Mock",
                                   collection_provider="mock", collected_at=datetime.now(timezone.utc)))
    orch = CollectionOrchestrator(db, registry=registry_with(MockProvider(items=items)))
    run = orch.execute_collection(["q"], ["mock"], system_context=SystemContext("pytest"))
    m = reconcile_collection_run_metrics(run)
    assert m["new_documents"] == 10
    assert m["rejected"] == 1
    assert m["discovered"] == 13
    assert m["identity_holds"], m


# ---------------------------------------------------------------------------
# 3. reconcile_collection_run_metrics (pure)
# ---------------------------------------------------------------------------

def test_reconcile_metrics_detects_discrepancy_and_legacy_runs():
    good = {
        "run_id": "RUN-1", "status": "SUCCESS", "items_discovered": 7, "items_new": 3,
        "items_duplicate": 2, "items_failed": 1,
        "audit_metadata": {"records_rejected": 1, "records_unprocessed_due_to_limit": 1,
                           "records_ingested_new_full_text": 2, "records_ingested_new_snippet_only": 1},
    }
    m = reconcile_collection_run_metrics(good)
    assert m["identity_holds"] and m["discrepancy"] == 0 and m["accounted"] == 7

    bad = dict(good, items_discovered=9)
    m_bad = reconcile_collection_run_metrics(bad)
    assert m_bad["identity_holds"] is False
    assert m_bad["discrepancy"] == 2
    assert any("Identity violated" in n for n in m_bad["notes"])

    legacy = {"run_id": "RUN-0", "items_discovered": 4, "items_new": 4, "items_duplicate": 0}
    m_leg = reconcile_collection_run_metrics(legacy)
    assert m_leg["legacy_run"] is True
    assert m_leg["snippet_split_available"] is False
    assert m_leg["new_snippet_only_documents"] is None


# ---------------------------------------------------------------------------
# 4. Reconciler: first-seen provenance is immutable
# ---------------------------------------------------------------------------

def test_first_seen_provenance_survives_recollection(db):
    inv1, inv2 = make_investigations(db)
    first = make_item(1, provider="google_news", query="baltic cable")
    first.raw_metadata = {"feed_url": "https://news.google.com/rss/search?q=baltic"}
    doc, app, is_new_doc, _ = ingest_collected_item(db, first, investigation_id=inv1.id, run_id="RUN-A")
    db.commit()
    assert is_new_doc
    orig_text, orig_hash, orig_title = doc.text, doc.content_hash, doc.title

    again = make_item(1, provider="gdelt", query="nord stream")
    again.title = "A different headline for the same body"
    again.raw_metadata = {"feed_url": "https://api.gdeltproject.org/feed"}
    doc2, app2, is_new_doc2, is_new_app2 = ingest_collected_item(db, again, investigation_id=inv2.id, run_id="RUN-B")
    db.commit()

    assert not is_new_doc2 and not is_new_app2
    assert app2.id == app.id and doc2.id == doc.id
    meta = app2.get_metadata()
    assert meta["run_id"] == "RUN-A"
    assert meta["collection_provider"] == "google_news"
    assert meta["query"] == "baltic cable"
    assert meta["feed_url"] == "https://news.google.com/rss/search?q=baltic"
    assert meta["run_ids"] == ["RUN-A", "RUN-B"]
    assert meta["investigation_id"] == inv1.id
    assert meta["investigation_ids"] == [inv1.id, inv2.id]
    last = meta["reconciliation_history"][-1]
    assert last["run_id"] == "RUN-B"
    assert last["provider"] == "gdelt"
    assert last["query"] == "nord stream"
    assert last["feed_url"] == "https://api.gdeltproject.org/feed"
    assert last["observed_at"]

    db.refresh(doc2)
    assert (doc2.text, doc2.content_hash, doc2.title) == (orig_text, orig_hash, orig_title)


def test_reconciliation_history_is_bounded(db):
    from app.ingestion.reconciler import MAX_RECONCILIATION_HISTORY

    ingest_collected_item(db, make_item(1), run_id="RUN-0")
    for i in range(1, MAX_RECONCILIATION_HISTORY + 15):
        _, app, _, _ = ingest_collected_item(db, make_item(1, query=f"q{i}"), run_id=f"RUN-{i}")
    meta = app.get_metadata()
    assert meta["run_id"] == "RUN-0"
    assert len(meta["reconciliation_history"]) == MAX_RECONCILIATION_HISTORY
    assert meta["reconciliation_history"][-1]["run_id"] == f"RUN-{MAX_RECONCILIATION_HISTORY + 14}"


# ---------------------------------------------------------------------------
# 5. Providers: XML safety, FRED feed policy, allowed_domains confinement
# ---------------------------------------------------------------------------

def test_google_news_rejects_entity_expansion_and_tolerates_malformed():
    from app.collection.providers.google_news import GoogleNewsProvider

    prov = GoogleNewsProvider()
    with pytest.raises(XMLSecurityError):
        prov.parse_rss_feed(BILLION_LAUGHS)
    assert prov.parse_rss_feed(b"<corrupted><unclosed_tag>") == []


def test_govinfo_and_fred_validate_xml_before_parsing():
    from app.collection.providers.fred import FREDProvider
    from app.collection.providers.govinfo import GovInfoProvider

    with pytest.raises(XMLSecurityError):
        GovInfoProvider().parse_feed(BILLION_LAUGHS)
    with pytest.raises(XMLSecurityError):
        FREDProvider().parse_feed(BILLION_LAUGHS)


def test_fred_refuses_arbitrary_feed_url():
    from app.collection.providers.fred import FREDProvider

    prov = FREDProvider()
    with patch.object(prov, "_http_get") as fetch:
        for bad in ("https://evil.example.com/rss.xml", "http://research.stlouisfed.org/rss/pageone.xml",
                    "https://research.stlouisfed.org.evil.com/x"):
            with pytest.raises(SSRFSecurityError):
                prov.discover("rates", parameters={"feed_url": bad})
        fetch.assert_not_called()

    with patch.object(prov, "_http_get", return_value=b"<rss><channel></channel></rss>") as fetch:
        assert prov.discover("rates", parameters={"feed_url": "https://research.stlouisfed.org/rss/other.xml"}) == []
        fetch.assert_called_once()


FIXED_HOST_PROVIDERS = [
    ("app.collection.providers.google_news", "GoogleNewsProvider", "q", None),
    ("app.collection.providers.gdelt", "GDELTProvider", "q", None),
    ("app.collection.providers.bluesky", "BlueskyProvider", "q", None),
    ("app.collection.providers.nasa", "NASAProvider", "q", None),
    ("app.collection.providers.noaa", "NOAAProvider", "q", None),
    ("app.collection.providers.sec", "SECEdgarProvider", "q", None),
    ("app.collection.providers.datagov", "DataGovProvider", "q", None),
    ("app.collection.providers.commoncrawl", "CommonCrawlProvider", "example.com", None),
    ("app.collection.providers.wayback", "WaybackProvider", "example.com", None),
    ("app.collection.providers.worldbank", "WorldBankProvider", "q", None),
    ("app.collection.providers.usgs", "USGSProvider", "q", None),
    ("app.collection.providers.govinfo", "GovInfoProvider", "q", None),
    ("app.collection.providers.fred", "FREDProvider", "q", None),
]


@pytest.mark.parametrize("module_name,class_name,query,params", FIXED_HOST_PROVIDERS)
def test_fixed_host_providers_confine_requests_to_their_domain(module_name, class_name, query, params):
    import importlib

    cls = getattr(importlib.import_module(module_name), class_name)
    prov = cls()
    assert prov.allowed_domains, f"{cls.__name__} must set allowed_domains"

    captured = {}

    def fake_safe_http_get(url, headers=None, timeout=None, allowed_domains=None, max_bytes=None, **kw):
        captured["url"] = url
        captured["allowed_domains"] = allowed_domains
        return b"<rss><channel></channel></rss>" if "xml" in url or "rss" in url else b"{}"

    with patch("app.collection.base.safe_http_get", side_effect=fake_safe_http_get), \
         patch("app.collection.base.global_rate_limiter.wait_if_needed", return_value=0.0):
        try:
            prov.discover(query, parameters=params)
        except Exception:
            pass  # parsing the stub body may fail; only the outbound request matters here

    assert "url" in captured, f"{cls.__name__} made no request"
    host = urllib.parse.urlsplit(captured["url"]).hostname
    assert captured["allowed_domains"] == prov.allowed_domains
    assert host in prov.allowed_domains


# ---------------------------------------------------------------------------
# 6. safe_http_get redirect hardening
# ---------------------------------------------------------------------------

def _redirect_conn(location):
    conn, resp = MagicMock(), MagicMock()
    resp.status = 302
    resp.getheader.side_effect = lambda h, default=None: location if h.lower() == "location" else default
    conn.getresponse.return_value = resp
    return conn


def _ok_conn(body=b"ok"):
    conn, resp = MagicMock(), MagicMock()
    resp.status = 200
    chunks = [body, b""]
    resp.read.side_effect = lambda n=None: chunks.pop(0) if chunks else b""
    resp.getheader.side_effect = lambda h, default=None: default
    conn.getresponse.return_value = resp
    return conn


def _fake_validate(url, resolve_dns=True, allowed_domains=None):
    return urllib.parse.urlsplit(url), ["93.184.216.34"]


def test_redirect_https_to_http_downgrade_refused():
    conns = [_redirect_conn("http://public.example.com/plain")]
    with patch("app.collection.security.validate_destination_url", side_effect=_fake_validate), \
         patch("app.collection.security._create_pinned_connection", side_effect=lambda **kw: conns.pop(0)):
        with pytest.raises(RedirectSecurityError, match="downgrade"):
            safe_http_get("https://public.example.com/start")


def test_cross_host_redirect_strips_non_safelisted_headers():
    first, second = _redirect_conn("https://other.example.net/next"), _ok_conn(b"payload")
    conns = [first, second]
    headers = {
        "User-Agent": "UA", "Accept": "*/*", "Authorization": "Bearer abc", "Cookie": "s=1",
        "X-Api-Key": "k", "X-Custom-Token": "t",
    }
    with patch("app.collection.security.validate_destination_url", side_effect=_fake_validate), \
         patch("app.collection.security._create_pinned_connection", side_effect=lambda **kw: conns.pop(0)):
        assert safe_http_get("https://public.example.com/start", headers=headers) == b"payload"

    sent_first = first.request.call_args.kwargs["headers"]
    sent_second = second.request.call_args.kwargs["headers"]
    assert "X-Api-Key" in sent_first
    lowered = {k.lower() for k in sent_second}
    assert {"authorization", "cookie", "x-api-key", "x-custom-token"}.isdisjoint(lowered)
    assert sent_second["User-Agent"] == "UA" and sent_second["Accept"] == "*/*"
    assert sent_second["Host"] == "other.example.net"


def test_same_host_redirect_keeps_headers():
    first, second = _redirect_conn("/moved"), _ok_conn()
    conns = [first, second]
    with patch("app.collection.security.validate_destination_url", side_effect=_fake_validate), \
         patch("app.collection.security._create_pinned_connection", side_effect=lambda **kw: conns.pop(0)):
        safe_http_get("https://public.example.com/start", headers={"X-Custom": "v"})
    assert second.request.call_args.kwargs["headers"]["X-Custom"] == "v"


# ---------------------------------------------------------------------------
# 7. Case bundles
# ---------------------------------------------------------------------------

from app.cases import (  # noqa: E402
    CaseBundleError,
    SecurityValidationError,
    TamperDetectedError,
    export_investigation_bundle,
    import_investigation_bundle,
)
from app.cases.bundle import DATA_FILES, canonical_json_dumps  # noqa: E402
from app.cases.exporter import find_secret_pattern  # noqa: E402
from app.cases.integrity import compute_deterministic_root_hash, compute_sha256_bytes  # noqa: E402

ADMIN = make_user(username="admin_x", role=Role.ADMIN)
TEXT1 = "Patrol vessel observed loitering near the subsea interconnector at 02:10Z."
TEXT2 = "Port authority confirmed scheduled maintenance on the interconnector."


def build_case(session, inv_title="Source Case", meta_inv_id=None):
    inv = Investigation(title=inv_title, research_question="What happened?")
    session.add(inv)
    session.flush()
    src = Source(name="Harbor Wire", platform="wire")
    session.add(src)
    session.flush()
    d1 = Document(source_id=src.id, title="T1", text=TEXT1, author="a", platform="wire", content_hash=compute_sha256(TEXT1))
    d2 = Document(source_id=src.id, title="T2", text=TEXT2, author="b", platform="wire", content_hash=compute_sha256(TEXT2))
    session.add_all([d1, d2])
    session.flush()
    raw = json.dumps({"investigation_id": meta_inv_id or inv.id, "investigation_ids": [meta_inv_id or inv.id], "run_id": "RUN-SRC"})
    session.add(DocumentAppearance(document_id=d1.id, source_id=src.id, platform="wire", author="a",
                                   url="https://wire.example.org/1", raw_metadata=raw))
    e1 = Evidence(evidence_id="EVID-000501", investigation_id=inv.id, document_id=d1.id, source_id=src.id, excerpt=TEXT1)
    e2 = Evidence(evidence_id="EVID-000502", investigation_id=inv.id, document_id=d2.id, source_id=src.id, excerpt=TEXT2)
    session.add_all([e1, e2])
    session.flush()
    h = Hypothesis(investigation_id=inv.id, title="H1", description="Maintenance")
    session.add(h)
    session.flush()
    session.add(EvidenceHypothesisEvaluation(hypothesis_id=h.id, evidence_id="EVID-000502", assessment="CONSISTENT",
                                             diagnostic_weight=1.0, analyst_validated=True))
    f = AnalyticFinding(investigation_id=inv.id, finding="Maintenance explains activity [EVID-000502].",
                        confidence="Moderate", methodology="ACH", analyst_validated=True)
    f.set_evidence_ids(["EVID-000501", "EVID-000502"])
    session.add(f)
    session.commit()
    return inv


def rewrite_bundle(src: Path, dest: Path, mutate) -> None:
    """Rewrite a bundle applying ``mutate(name, obj)`` and re-sign integrity/manifest consistently."""
    with zipfile.ZipFile(src) as zin:
        files = {n: zin.read(n) for n in zin.namelist()}
    for name in DATA_FILES:
        if name.endswith(".json"):
            obj = json.loads(files[name].decode("utf-8"))
            new_obj = mutate(name, obj)
            if new_obj is not None:
                files[name] = canonical_json_dumps(new_obj).encode("utf-8")
    hashes = {n: compute_sha256_bytes(files[n]) for n in DATA_FILES}
    root = compute_deterministic_root_hash(hashes)
    integrity = json.loads(files["integrity.json"])
    integrity.update({"files": hashes, "root_hash": root})
    files["integrity.json"] = canonical_json_dumps(integrity).encode("utf-8")
    manifest = json.loads(files["manifest.json"])
    fh = dict(hashes)
    fh["integrity.json"] = compute_sha256_bytes(files["integrity.json"])
    manifest.update({"file_hashes": fh, "root_hash": root})
    files["manifest.json"] = canonical_json_dumps(manifest).encode("utf-8")
    with zipfile.ZipFile(dest, "w") as zout:
        for n, b in files.items():
            zout.writestr(n, b)


@pytest.fixture
def src_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def test_export_and_import_fail_closed_without_user(src_db, db, tmp_path):
    inv = build_case(src_db)
    with pytest.raises(CaseBundleError, match="Permission denied"):
        export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case")
    with pytest.raises(CaseBundleError, match="Administrator privileges required"):
        export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case", user=make_user())
    bundle = export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case", user=ADMIN)
    with pytest.raises(CaseBundleError, match="Permission denied"):
        import_investigation_bundle(db, bundle)
    with pytest.raises(CaseBundleError, match="Permission denied"):
        import_investigation_bundle(db, bundle, system_context="yes")  # only literal True is accepted
    assert db.query(Investigation).count() == 0
    imported = import_investigation_bundle(db, bundle, user=ADMIN)
    assert imported.id is not None


def test_import_rejects_bundle_with_forged_document_hash(src_db, db, tmp_path):
    inv = build_case(src_db)
    bundle = export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case", system_context=True)
    forged = tmp_path / "forged.odin-case"

    def mutate(name, obj):
        if name == "documents.json":
            for d in obj:
                if d["text"] == TEXT1:
                    d["text"] = "Fabricated statement inserted after export."
            return obj
        return None

    rewrite_bundle(bundle, forged, mutate)
    with pytest.raises(TamperDetectedError, match="hash mismatch"):
        import_investigation_bundle(db, forged, system_context=True)
    assert db.query(Investigation).count() == 0
    assert db.query(Document).count() == 0


def test_imported_findings_and_evaluations_arrive_unvalidated(src_db, db, tmp_path):
    inv = build_case(src_db)
    bundle = export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case", system_context=True)
    stripped = tmp_path / "stripped.odin-case"

    def mutate(name, obj):
        if name == "evaluations.json":
            for e in obj:
                e.pop("analyst_validated", None)
            return obj
        return None

    rewrite_bundle(bundle, stripped, mutate)
    imported = import_investigation_bundle(db, stripped, system_context=True)
    f = db.query(AnalyticFinding).filter_by(investigation_id=imported.id).one()
    assert f.analyst_validated is False
    assert "Imported; originally validated in source bundle" in f.methodology
    assert "requires local re-validation" in f.methodology
    ev = db.query(EvidenceHypothesisEvaluation).one()
    assert ev.analyst_validated is False


def test_import_remints_evid_tokens_owned_by_another_case(src_db, db, tmp_path):
    inv = build_case(src_db)
    bundle = export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case", system_context=True)

    # Destination already has a different case that owns EVID-000502 (same content).
    local_case = Investigation(title="Local unrelated case", research_question="?")
    db.add(local_case)
    db.flush()
    d2 = Document(title="T2", text=TEXT2, author="b", platform="wire", content_hash=compute_sha256(TEXT2))
    db.add(d2)
    db.flush()
    db.add(Evidence(evidence_id="EVID-000502", investigation_id=local_case.id, document_id=d2.id, excerpt=TEXT2))
    db.commit()

    imported = import_investigation_bundle(db, bundle, system_context=True)

    local_ev = db.query(Evidence).filter_by(evidence_id="EVID-000502").one()
    assert local_ev.investigation_id == local_case.id  # never re-parented

    imported_ev = db.query(Evidence).filter_by(investigation_id=imported.id).all()
    tokens = {e.evidence_id for e in imported_ev}
    assert "EVID-000501" in tokens
    assert "EVID-000502" not in tokens
    new_token = next(t for t in tokens if t != "EVID-000501")

    f = db.query(AnalyticFinding).filter_by(investigation_id=imported.id).one()
    assert f.get_evidence_ids() == ["EVID-000501", new_token]
    assert new_token in f.finding and "EVID-000502" not in f.finding

    hyp_ids = [h.id for h in db.query(Hypothesis).filter_by(investigation_id=imported.id)]
    evals = db.query(EvidenceHypothesisEvaluation).filter(EvidenceHypothesisEvaluation.hypothesis_id.in_(hyp_ids)).all()
    assert [e.evidence_id for e in evals] == [new_token]


def test_import_rescopes_appearance_investigation_ids(src_db, db, tmp_path):
    inv = build_case(src_db, meta_inv_id=2)
    bundle = export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case", system_context=True)
    imported = import_investigation_bundle(db, bundle, system_context=True)
    app = db.query(DocumentAppearance).one()
    meta = app.get_metadata()
    assert meta["investigation_id"] == imported.id
    assert meta["investigation_ids"] == [imported.id]
    assert meta["source_bundle_investigation_ids"] == [2]
    assert meta["run_id"] == "RUN-SRC"


@pytest.mark.parametrize("secret", [
    "sk-or-v1-0123456789abcdef0123456789abcdef",
    "nvapi-AbCdEf0123456789XyZ_abcdef",
    "AIza" + "B" * 35,
    "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9abc123def456",
])
def test_secret_scanner_detects_provider_keys(secret):
    assert find_secret_pattern(f"analyst note: {secret}") is not None


def test_secret_scanner_ignores_ordinary_prose():
    assert find_secret_pattern("The bearer of this report assessed the risk-assessment-framework-for-operations.") is None


def test_export_refuses_secret_and_import_scans_too(src_db, db, tmp_path):
    inv = build_case(src_db)
    ev = src_db.query(Evidence).filter_by(evidence_id="EVID-000501").one()
    ev.analyst_notes = "pasted key nvapi-AbCdEf0123456789XyZ_abcdef"
    src_db.commit()
    with pytest.raises(CaseBundleError, match="secret"):
        export_investigation_bundle(src_db, inv.id, tmp_path / "s.odin-case", system_context=True)

    ev.analyst_notes = "clean"
    src_db.commit()
    bundle = export_investigation_bundle(src_db, inv.id, tmp_path / "c.odin-case", system_context=True)
    poisoned = tmp_path / "poisoned.odin-case"

    def mutate(name, obj):
        if name == "evidence.json":
            obj[0]["analyst_notes"] = "sk-or-v1-0123456789abcdef0123456789abcdef"
            return obj
        return None

    rewrite_bundle(bundle, poisoned, mutate)
    with pytest.raises(SecurityValidationError, match="secret"):
        import_investigation_bundle(db, poisoned, system_context=True)
    assert db.query(Investigation).count() == 0


@pytest.mark.parametrize("member", ["../evil.json", "..\\evil.json", "/etc/passwd", "C:\\evil.json", "sub/evil.json"])
def test_importer_blocks_zip_slip_members(src_db, db, tmp_path, member):
    inv = build_case(src_db)
    bundle = export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case", system_context=True)
    evil = tmp_path / "evil.odin-case"
    with zipfile.ZipFile(bundle) as zin, zipfile.ZipFile(evil, "w") as zout:
        for n in zin.namelist():
            zout.writestr(n, zin.read(n))
        info = zipfile.ZipInfo(member)
        zout.writestr(info, b"x")
    with pytest.raises(SecurityValidationError):
        import_investigation_bundle(db, evil, system_context=True)
    assert not (tmp_path.parent / "evil.json").exists()
    assert db.query(Investigation).count() == 0


def test_importer_blocks_symlink_and_duplicate_members(src_db, db, tmp_path):
    inv = build_case(src_db)
    bundle = export_investigation_bundle(src_db, inv.id, tmp_path / "a.odin-case", system_context=True)

    link = tmp_path / "link.odin-case"
    with zipfile.ZipFile(bundle) as zin, zipfile.ZipFile(link, "w") as zout:
        for n in zin.namelist():
            zout.writestr(n, zin.read(n))
        info = zipfile.ZipInfo("README_link")
        info.external_attr = 0o120777 << 16
        zout.writestr(info, b"/etc/passwd")
    with pytest.raises(SecurityValidationError, match="symlink"):
        import_investigation_bundle(db, link, system_context=True)

    dup = tmp_path / "dup.odin-case"
    with zipfile.ZipFile(bundle) as zin, zipfile.ZipFile(dup, "w") as zout:
        for n in zin.namelist():
            zout.writestr(n, zin.read(n))
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            zout.writestr("findings.json", b"[]")
    with pytest.raises(SecurityValidationError, match="duplicate"):
        import_investigation_bundle(db, dup, system_context=True)


# ---------------------------------------------------------------------------
# 8. Scripts (pure guard logic only; nothing here performs collection)
# ---------------------------------------------------------------------------

def test_collect_operational_feeds_requires_live_ack_and_respects_kill_switch(kill_switch):
    import scripts.collect_operational_feeds as cof

    with patch.object(cof, "collect_public_news") as collect:
        assert cof.main([]) == 2
        assert cof.main([cof.LIVE_FLAG]) == 3
        collect.assert_not_called()


def test_collect_operational_feeds_routes_through_orchestrator_with_cap(db):
    import scripts.collect_operational_feeds as cof

    prov = MockProvider("google_news", [make_item(i) for i in range(25)])
    with patch.object(cof, "collect_public_news", wraps=cof.collect_public_news):
        run = cof.collect_public_news("q", session=db, registry=registry_with(prov))
    assert run.items_new == 10
    assert run.operator == "SYSTEM (operational_feeds_script)"
    assert db.query(Document).count() == 10
    with pytest.raises(InvalidCollectionLimitError):
        cof.collect_public_news("q", session=db, registry=registry_with(prov), max_new_documents=25)
    assert cof.main([cof.LIVE_FLAG, "--max-new-documents", "25"]) == 2


def test_snippet_split_derived_from_first_seen_provenance_for_legacy_runs():
    """Legacy runs did not record the snippet/full-text split; derive it read-only from first-seen appearance provenance."""
    import json as _json
    from sqlalchemy import create_engine as _ce
    from sqlalchemy.orm import sessionmaker as _sm
    from app.database.models import Base as _B, CollectionRun as _CR, Document as _D, DocumentAppearance as _DA, Source as _S
    from app.collection.metrics import reconcile_collection_run_metrics as _rec

    eng = _ce("sqlite:///:memory:")
    _B.metadata.create_all(eng)
    s = _sm(bind=eng)()
    src = _S(name="Feed", platform="news_rss", source_type="public_web")
    s.add(src); s.flush()
    rid = "RUN-LEGACY-1"
    # Two docs created by the run (snippet-only), one pre-existing doc reconciled by it.
    for i, (first_run, snippet) in enumerate([(rid, True), (rid, True), ("RUN-OLDER", False)]):
        d = _D(source_id=src.id, text=f"t{i}", author="a", platform="news_rss", content_hash=f"{i:064d}")
        s.add(d); s.flush()
        meta = {"run_id": first_run, "run_ids": [first_run] + ([rid] if first_run != rid else []), "is_snippet_only": snippet}
        s.add(_DA(document_id=d.id, source_id=src.id, author="a", platform="news_rss", raw_metadata=_json.dumps(meta)))
    run = _CR(run_id=rid, status="PARTIAL_SUCCESS", items_discovered=3, items_new=2, items_duplicate=1)
    s.add(run); s.commit()

    without = _rec(run)
    assert without["snippet_split_available"] is False
    derived = _rec(run, session=s)
    assert derived["snippet_split_available"] is True
    assert derived["snippet_split_source"] == "derived"
    assert (derived["new_full_text_documents"], derived["new_snippet_only_documents"]) == (0, 2)
