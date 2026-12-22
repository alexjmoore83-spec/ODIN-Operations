"""
Collection safeguard regression suite (Phase E of the safe-stabilization mission).

Covers:
  * the kill switch is FAIL-CLOSED by default (code default is ``True``);
  * with the switch engaged, no provider is invoked and no network call is attempted through any entry
    point: orchestrator, ``run_job``, the job scheduler, the watchlist scheduler, the base HTTP helper of
    every registered provider, and the three live-collection scripts;
  * the REST API exposes no collection endpoints;
  * a static scan guards against NEW bypass paths: nothing outside the audited funnel may call
    ``provider.discover`` or the low-level HTTP helpers.

Every test is hermetic: providers are mocks, ``safe_http_get`` is patched to fail loudly, databases are
in-memory SQLite, and no environment file is read for the default check (``_env_file=None``).
"""

from __future__ import annotations

import ast
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.orchestrator import (
    CollectionKillSwitchEngagedError,
    CollectionOrchestrator,
    SystemContext,
)
from app.collection.registry import CollectionProviderRegistry, get_collection_registry
from app.core.config import Settings, settings
from app.database.models import Base, CollectionJob, CollectionRun, WatchlistRun
from app.watchlists.service import WatchlistService

APP_DIR = Path(__file__).resolve().parents[1] / "app"


# --------------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------------

class CountingProvider(CollectionProvider):
    def __init__(self, key="mock"):
        super().__init__(provider_key=key, provider_name=f"Counting {key}", unauthenticated_capable=True)
        self.calls = 0

    def discover(self, query, parameters=None):
        self.calls += 1
        return [
            CollectionItem(
                source="Wire", source_type="news", platform="Mock", collection_provider=self.provider_key,
                collected_at=datetime.now(timezone.utc), item_url="https://wire.example.org/1",
                title="Headline", content="Full body text number one.", query=query,
            )
        ]

    def normalize(self, raw_record, query=None):
        return raw_record

    def capabilities(self):
        return {}


def registry_with(*providers) -> CollectionProviderRegistry:
    reg = CollectionProviderRegistry()
    for p in providers:
        reg.register(p)
    return reg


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
def engaged(monkeypatch):
    monkeypatch.setattr(settings, "COLLECTION_KILL_SWITCH", True)


@pytest.fixture
def no_network(monkeypatch):
    """Any attempt to reach the network helper fails the test loudly."""
    def _boom(*a, **k):
        raise AssertionError("network helper was called while collection must be refused")

    monkeypatch.setattr("app.collection.base.safe_http_get", _boom)


# --------------------------------------------------------------------------------------------------
# 1. Fail-closed default
# --------------------------------------------------------------------------------------------------

def test_kill_switch_code_default_is_engaged():
    assert Settings.model_fields["COLLECTION_KILL_SWITCH"].default is True


def test_unset_environment_yields_engaged_kill_switch(monkeypatch):
    monkeypatch.delenv("COLLECTION_KILL_SWITCH", raising=False)
    assert Settings(_env_file=None).COLLECTION_KILL_SWITCH is True


@pytest.mark.parametrize("raw,expected", [("false", False), ("0", False), ("true", True), ("1", True)])
def test_environment_can_explicitly_release_or_engage(monkeypatch, raw, expected):
    monkeypatch.setenv("COLLECTION_KILL_SWITCH", raw)
    assert Settings(_env_file=None).COLLECTION_KILL_SWITCH is expected


def test_env_example_ships_the_switch_engaged():
    text = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("COLLECTION_KILL_SWITCH")]
    assert lines == ["COLLECTION_KILL_SWITCH=true"]


# --------------------------------------------------------------------------------------------------
# 2. Engaged switch blocks every service entry point (no provider call, no audit rows)
# --------------------------------------------------------------------------------------------------

def test_orchestrator_execute_collection_refused(db, engaged, no_network):
    prov = CountingProvider()
    orch = CollectionOrchestrator(db, registry=registry_with(prov))
    with pytest.raises(CollectionKillSwitchEngagedError):
        orch.execute_collection(["q"], ["mock"], system_context=SystemContext("pytest"))
    assert prov.calls == 0
    assert db.query(CollectionRun).count() == 0
    assert db.query(CollectionJob).count() == 0


def test_run_job_refused_and_job_not_left_running(db, engaged, no_network):
    job = CollectionJob(name="J", queries_json='["q"]', providers_json='["mock"]', status="IDLE")
    db.add(job)
    db.commit()
    prov = CountingProvider()
    orch = CollectionOrchestrator(db, registry=registry_with(prov))
    with pytest.raises(CollectionKillSwitchEngagedError):
        orch.run_job(job.id)
    db.refresh(job)
    assert job.status == "IDLE"
    assert prov.calls == 0
    assert db.query(CollectionRun).count() == 0


def test_job_scheduler_does_not_run_due_jobs_when_engaged(db, engaged, no_network):
    from app.collection.scheduler import CollectionScheduler

    prov = CountingProvider()
    job = CollectionJob(
        name="Due", queries_json='["q"]', providers_json='["mock"]', schedule="hourly", enabled=True,
        next_run_at=datetime.now(timezone.utc) - timedelta(minutes=5), status="IDLE",
    )
    db.add(job)
    db.commit()
    sched = CollectionScheduler(db)
    sched.orchestrator = CollectionOrchestrator(db, registry=registry_with(prov))
    assert sched.process_due_jobs(include_watchlists=False) == []
    assert prov.calls == 0
    db.refresh(job)
    assert job.status == "IDLE"


def test_trigger_job_manually_refused(db, engaged, no_network):
    from app.collection.scheduler import CollectionScheduler

    job = CollectionJob(name="J", queries_json='["q"]', providers_json='["mock"]')
    db.add(job)
    db.commit()
    prov = CountingProvider()
    sched = CollectionScheduler(db)
    sched.orchestrator = CollectionOrchestrator(db, registry=registry_with(prov))
    with pytest.raises(CollectionKillSwitchEngagedError):
        sched.trigger_job_manually(job.id, system_context=SystemContext("pytest"))
    assert prov.calls == 0


def test_watchlist_run_and_both_schedulers_refused(db, engaged, no_network):
    from app.collection.scheduler import CollectionScheduler
    from app.watchlists.scheduler import WatchlistScheduler

    prov = CountingProvider()
    svc = WatchlistService(db, registry=registry_with(prov))
    wl = svc.create_watchlist(name="WL", queries=["q"], providers=["mock"], schedule="hourly", enabled=True, system_context=SystemContext("test-setup"))
    wl.next_run_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.commit()

    with pytest.raises(CollectionKillSwitchEngagedError):
        svc.run_watchlist(wl.id, system_context=SystemContext("pytest"))

    ws = WatchlistScheduler(db)
    ws.service = svc
    assert ws.process_due_watchlists() == []

    cs = CollectionScheduler(db)
    import app.watchlists.service as wl_service_module

    with patch.object(wl_service_module, "WatchlistService", lambda session, *a, **k: svc):
        assert cs.process_due_watchlists() == []

    assert prov.calls == 0
    assert db.query(WatchlistRun).count() == 0
    assert db.query(CollectionRun).count() == 0


def test_every_registered_provider_refuses_outbound_fetch_when_engaged(engaged, no_network):
    """The base HTTP helper is the single egress point; the switch must stop it for every provider."""
    registry = get_collection_registry()
    keys = registry.list_available_keys()
    assert keys, "expected at least one built-in provider"
    for key in keys:
        provider = registry.get_provider(key)
        with pytest.raises(ConnectionError, match="kill switch"):
            provider._http_get("https://example.org/feed")


# --------------------------------------------------------------------------------------------------
# 3. Scripts
# --------------------------------------------------------------------------------------------------

def test_collect_operational_feeds_refuses_when_engaged(engaged, no_network):
    import scripts.collect_operational_feeds as cof

    with pytest.raises(cof.CollectionRefused):
        cof.collect_public_news("anything")
    assert cof.main([cof.LIVE_FLAG]) == 3
    assert cof.main([]) == 2


def test_rest_api_has_no_collection_endpoints():
    from app.api.routes import router

    paths = {r.path for r in router.routes}
    assert paths, "router unexpectedly empty"
    assert not [p for p in paths if any(w in p.lower() for w in ("collect", "watchlist", "scheduler", "job", "run"))]
    methods_by_path = {r.path: set(r.methods) for r in router.routes}
    mutating = {p for p, m in methods_by_path.items() if m & {"POST", "PUT", "PATCH", "DELETE"}}
    assert mutating == {"/auth/login", "/auth/logout", "/ai/query", "/reports/analyst", "/reports/executive"}


def test_rest_api_modules_do_not_import_the_collection_funnel():
    for name in ("routes.py", "security.py"):
        src = (APP_DIR / "api" / name).read_text(encoding="utf-8")
        for needle in ("collection.orchestrator", "collection.scheduler", "watchlists.service", "CollectionOrchestrator"):
            assert needle not in src, f"app/api/{name} must not reach {needle}"
    api_app = (APP_DIR / "api_app.py").read_text(encoding="utf-8")
    assert "collection.orchestrator" not in api_app and "collection.scheduler" not in api_app


# --------------------------------------------------------------------------------------------------
# 5. Static guard against NEW bypass paths
# --------------------------------------------------------------------------------------------------

def _call_sites(attr_names: set[str]) -> dict[str, set[str]]:
    """Map attribute/function name -> set of repo-relative files that CALL it (``x.name(...)``/``name(...)``)."""
    found: dict[str, set[str]] = {n: set() for n in attr_names}
    for path in APP_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(APP_DIR).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
                if name in found:
                    found[name].add(rel)
    return found


def test_provider_discover_is_only_called_by_the_audited_funnel():
    sites = _call_sites({"discover"})["discover"]
    assert sites == {"collection/orchestrator.py", "watchlists/service.py"}, (
        "A new caller of provider.discover() bypasses the gate/kill switch/cap/audit funnel: "
        f"{sorted(sites)}"
    )


def test_low_level_http_helpers_are_only_called_inside_the_collection_layer():
    sites = _call_sites({"safe_http_get", "_http_get"})
    assert sites["safe_http_get"] == {"collection/base.py"}
    outside_providers = {s for s in sites["_http_get"] if not s.startswith("collection/providers/")}
    assert outside_providers == set(), sorted(outside_providers)


def test_translation_defaults_to_offline_mock_without_credentials():
    """Translation providers use httpx directly (not the collection layer); with no keys the mock is selected."""
    from app.translation.registry import TranslationRegistry

    reg = TranslationRegistry()
    assert reg.get_active_provider().__class__.__name__ == "MockTranslationProvider"
