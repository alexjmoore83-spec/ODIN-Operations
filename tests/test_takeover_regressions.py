"""
Regression tests for defects fixed during the 2026-10-10 engineering takeover.

Each test encodes a defect that existed in the working tree before the fix:

* Response size cap applied only after urllib3 had already buffered/decompressed the body.
* HTTP 429 backoff and 401/403 classification lost when the transport changed.
* Collection kill switch absent.
* Seeder wiped every analytical table (including publicly collected data) without consent.
* Citation validation accepted evidence attached to a *different* investigation.
* Manual findings could be self-validated and could cite other investigations' evidence.
* Investigation access was filtered only in the sidebar (no service-level helper).
* Relative SQLite URLs resolved against the current working directory.
* NVIDIA key discovery read another application's credential store by default.
"""

from __future__ import annotations

import gzip
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth.models import Role, User
from app.database.models import AnalyticFinding, Base, Document, Evidence, Investigation, Source


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mem_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    src = Source(name="Fixture Source", platform="fixture", source_type="public_web")
    session.add(src)
    session.flush()
    inv_a = Investigation(title="Case A", research_question="A?")
    inv_b = Investigation(title="Case B", research_question="B?")
    session.add_all([inv_a, inv_b])
    session.flush()
    docs = []
    for i in range(3):
        d = Document(
            source_id=src.id,
            title=f"Doc {i}",
            text=f"Fixture text {i}",
            author="a",
            platform="fixture",
            content_hash=f"{i:064d}",
        )
        session.add(d)
        docs.append(d)
    session.flush()
    session.add_all([
        Evidence(evidence_id="EVID-000101", investigation_id=inv_a.id, document_id=docs[0].id, excerpt="A1"),
        Evidence(evidence_id="EVID-000102", investigation_id=inv_b.id, document_id=docs[1].id, excerpt="B1"),
        Evidence(evidence_id="EVID-000103", investigation_id=None, document_id=docs[2].id, excerpt="catalog"),
    ])
    session.commit()
    yield session, inv_a, inv_b
    session.close()


def _user(role=Role.ANALYST, active=True, scope=None, name="u"):
    return User(username=name, role=role, password_hash="x", is_active=active, authorized_investigation_ids=scope)


# ---------------------------------------------------------------------------
# Collection transport safety
# ---------------------------------------------------------------------------

def _mock_conn(status=200, body_chunks=(b"",), encoding=""):
    conn = MagicMock()
    resp = MagicMock()
    resp.status = status
    resp.read.side_effect = list(body_chunks) + [b""] * 5
    resp.getheader.side_effect = lambda h, default=None: encoding if h.lower() == "content-encoding" else default
    conn.getresponse.return_value = resp
    return conn


def _patch_destination():
    import urllib.parse

    return patch(
        "app.collection.security.validate_destination_url",
        side_effect=lambda url, **kw: (urllib.parse.urlsplit(url), ["93.184.216.34"]),
    )


def test_safe_http_get_streams_and_never_preloads_body():
    from app.collection.security import safe_http_get

    conn = _mock_conn(body_chunks=(b"<rss>ok</rss>",))
    with _patch_destination(), patch("app.collection.security._create_pinned_connection", return_value=conn):
        data = safe_http_get("https://example.com/feed")
    assert data == b"<rss>ok</rss>"
    _, kwargs = conn.request.call_args
    assert kwargs.get("preload_content") is False
    assert kwargs.get("decode_content") is False


def test_safe_http_get_aborts_stream_once_cap_exceeded():
    from app.collection.security import OversizedResponseError, safe_http_get

    chunks = [b"x" * 600] * 10  # 6000 bytes total, cap 1000
    conn = _mock_conn(body_chunks=chunks)
    with _patch_destination(), patch("app.collection.security._create_pinned_connection", return_value=conn):
        with pytest.raises(OversizedResponseError):
            safe_http_get("https://example.com/big", max_bytes=1000)
    # Stopped after crossing the cap instead of draining all ten chunks.
    assert conn.getresponse.return_value.read.call_count <= 3


def test_safe_http_get_rejects_gzip_decompression_bomb():
    from app.collection.security import OversizedResponseError, safe_http_get

    bomb = gzip.compress(b"\0" * 2_000_000)  # tiny on the wire, 2 MB decompressed
    conn = _mock_conn(body_chunks=(bomb,), encoding="gzip")
    with _patch_destination(), patch("app.collection.security._create_pinned_connection", return_value=conn):
        with pytest.raises(OversizedResponseError):
            safe_http_get("https://example.com/bomb", max_bytes=100_000)


def test_safe_http_get_decodes_small_gzip_within_cap():
    from app.collection.security import safe_http_get

    payload = b"<rss><item>t</item></rss>"
    conn = _mock_conn(body_chunks=(gzip.compress(payload),), encoding="gzip")
    with _patch_destination(), patch("app.collection.security._create_pinned_connection", return_value=conn):
        assert safe_http_get("https://example.com/feed", max_bytes=10_000) == payload


def test_http_status_error_preserves_status_code():
    from app.collection.security import HTTPStatusError, safe_http_get

    conn = _mock_conn(status=429)
    with _patch_destination(), patch("app.collection.security._create_pinned_connection", return_value=conn):
        with pytest.raises(HTTPStatusError) as exc:
            safe_http_get("https://example.com/limited")
    assert exc.value.status == 429


def test_provider_http_429_triggers_rate_limit_backoff():
    from app.collection.policies import global_rate_limiter
    from app.collection.providers.google_news import GoogleNewsProvider
    from app.collection.security import HTTPStatusError

    provider = GoogleNewsProvider()
    with patch("app.collection.base.safe_http_get", side_effect=HTTPStatusError(429, "HTTP 429")), \
         patch.object(global_rate_limiter, "wait_if_needed", return_value=0.0), \
         patch.object(global_rate_limiter, "record_rate_limit") as backoff:
        with pytest.raises(HTTPStatusError):
            provider._http_get("https://news.google.com/rss/search?q=x")
    backoff.assert_called_once_with(provider.provider_key)


def test_collection_kill_switch_blocks_outbound_fetch():
    from app.core.config import settings
    from app.collection.providers.google_news import GoogleNewsProvider

    provider = GoogleNewsProvider()
    original = settings.COLLECTION_KILL_SWITCH
    settings.COLLECTION_KILL_SWITCH = True
    try:
        with patch("app.collection.base.safe_http_get") as fetch:
            with pytest.raises(ConnectionError, match="kill switch"):
                provider._http_get("https://news.google.com/rss/search?q=x")
            fetch.assert_not_called()
    finally:
        settings.COLLECTION_KILL_SWITCH = original


# ---------------------------------------------------------------------------
# Data preservation
# ---------------------------------------------------------------------------

def test_seeder_refuses_to_wipe_populated_database_without_reset(tmp_path, monkeypatch):
    import scripts.seed_demo_data as seed

    engine = create_engine(f"sqlite:///{tmp_path / 'seed.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    s = Session()
    s.add(Investigation(title="Real public-source case", research_question="?"))
    src = Source(name="Reuters", platform="news_rss", source_type="public_web")
    s.add(src)
    s.flush()
    s.add(Document(source_id=src.id, text="real", author="x", platform="news_rss", content_hash="f" * 64))
    s.commit()
    s.close()

    monkeypatch.setattr(seed, "SessionLocal", Session)
    monkeypatch.setattr(seed, "init_db", lambda *a, **k: None)

    with pytest.raises(seed.SeedRefusedError, match="--reset"):
        seed.generate_synthetic_dataset(600)
    with pytest.raises(seed.SeedRefusedError, match="non-synthetic"):
        seed.generate_synthetic_dataset(600, allow_reset=True)

    s = Session()
    assert s.query(Document).count() == 1
    assert s.query(Investigation).count() == 1
    s.close()


def test_relative_sqlite_url_anchored_at_project_root():
    from app.core.config import Settings, BASE_DIR

    s = Settings(DATABASE_URL="sqlite:///./data/example.db")
    assert s.resolved_database_url == f"sqlite:///{(BASE_DIR / 'data' / 'example.db').resolve()}"
    assert Settings(DATABASE_URL="sqlite:///:memory:").resolved_database_url == "sqlite:///:memory:"
    pg = "postgresql://u@h/db"
    assert Settings(DATABASE_URL=pg).resolved_database_url == pg


def test_credentials_are_never_harvested_from_other_applications(monkeypatch, tmp_path):
    """Only the environment is consulted. A foreign credential store is ignored even if the old opt-in flag is set."""
    from pathlib import Path

    from app.core import credentials

    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NV_API_KEY", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    store = tmp_path / ".openclaw"
    store.mkdir()
    (store / "openclaw.json").write_text('{"models": {"providers": {"nvidia": {"apiKey": "nvapi-fixture"}}}}')
    for flag in ("false", "true"):
        monkeypatch.setenv("ODIN_ALLOW_EXTERNAL_CREDENTIAL_DISCOVERY", flag)
        assert credentials.discover_nvidia_api_key() == ""
    monkeypatch.setenv("NVIDIA_API_KEY", "  nvapi-from-environment  ")
    assert credentials.discover_nvidia_api_key() == "nvapi-from-environment"
    src = Path(credentials.__file__).read_text()
    assert "sqlite3" not in src and "openclaw" not in src.lower() and "Path.home" not in src


# ---------------------------------------------------------------------------
# Citation firewall & investigation scoping
# ---------------------------------------------------------------------------

def test_validate_citations_rejects_cross_investigation_evidence(mem_session):
    from app.evidence.citations import validate_citations

    session, inv_a, inv_b = mem_session
    res = validate_citations(session, "Claim [EVID-000101] and [EVID-000102] and [EVID-000103].", investigation_id=inv_a.id)
    assert res["valid_citations"] == ["EVID-000101", "EVID-000103"]
    assert res["cross_investigation_citations"] == ["EVID-000102"]
    assert res["is_fully_sourced"] is False


def test_citation_regex_accepts_seven_digit_tokens():
    from app.evidence.citations import extract_citations

    assert extract_citations("see [EVID-1000001]") == ["EVID-1000001"]


def test_synthesis_finding_strips_other_case_citations(mem_session):
    from app.investigations.workflow import save_synthesis_as_finding

    session, inv_a, _ = mem_session
    finding, ok, _ = save_synthesis_as_finding(session, inv_a.id, "OBSERVED: x [EVID-000101] y [EVID-000102]", system_context=True)
    assert ok
    assert finding.get_evidence_ids() == ["EVID-000101"]
    assert "EVID-000102" not in finding.finding
    assert finding.analyst_validated is False


def test_record_analyst_finding_never_self_validates_and_enforces_scope(mem_session):
    from app.investigations.workflow import record_analyst_finding

    session, inv_a, inv_b = mem_session
    analyst = _user(scope=[inv_a.id])

    f, ok, msg = record_analyst_finding(session, inv_a.id, "Observed pattern.", ["EVID-000101"], user=analyst)
    assert ok, msg
    assert f.analyst_validated is False

    _, ok, msg = record_analyst_finding(session, inv_a.id, "Cross-case.", ["EVID-000102"], user=analyst)
    assert not ok and "not attached" in msg

    _, ok, msg = record_analyst_finding(session, inv_b.id, "Unauthorized case.", [], user=analyst)
    assert not ok and "Access denied" in msg

    _, ok, msg = record_analyst_finding(session, inv_a.id, "Inactive.", [], user=_user(active=False))
    assert not ok

    _, ok, msg = record_analyst_finding(session, inv_a.id, "Anonymous.", [], user=None)
    assert not ok and "Authentication required" in msg

    assert session.query(AnalyticFinding).filter_by(analyst_validated=True).count() == 0


def test_investigation_access_helpers(mem_session):
    from app.investigations.access import (
        InvestigationAccessDenied,
        get_accessible_investigations,
        require_investigation_access,
    )

    session, inv_a, inv_b = mem_session
    admin = _user(role=Role.ADMIN, name="admin")
    scoped = _user(scope=[inv_b.id])
    unscoped = _user(scope=None)

    assert {i.id for i in get_accessible_investigations(session, admin)} == {inv_a.id, inv_b.id}
    assert {i.id for i in get_accessible_investigations(session, scoped)} == {inv_b.id}
    assert {i.id for i in get_accessible_investigations(session, unscoped)} == {inv_a.id, inv_b.id}
    assert get_accessible_investigations(session, None) == []  # auth enforced by default
    assert get_accessible_investigations(session, _user(active=False)) == []

    require_investigation_access(scoped, inv_b.id)
    with pytest.raises(InvestigationAccessDenied):
        require_investigation_access(scoped, inv_a.id)
    with pytest.raises(InvestigationAccessDenied):
        require_investigation_access(None, inv_a.id)


def test_create_investigation_service_boundary(mem_session):
    from app.investigations.workflow import create_investigation

    session, _, _ = mem_session
    _, ok, msg = create_investigation(session, "T", "Q?", user=None)
    assert not ok and "Authentication required" in msg
    _, ok, msg = create_investigation(session, "T", "Q?", user=_user(scope=[1]))
    assert not ok and "scoped" in msg
    _, ok, _ = create_investigation(session, "T", "Q?", user=_user(active=False))
    assert not ok
    inv, ok, _ = create_investigation(session, " Title ", " Q? ", user=_user(role=Role.ADMIN))
    assert ok and inv.status == "OPEN" and inv.title == "Title"


def test_attach_detach_enforce_user_access(mem_session):
    from app.investigations.workflow import attach_evidence_to_investigation, detach_evidence_from_investigation

    session, inv_a, inv_b = mem_session
    scoped_a = _user(scope=[inv_a.id])
    _, ok, msg = attach_evidence_to_investigation(session, inv_b.id, "EVID-000103", user=scoped_a)
    assert not ok and "Access denied" in msg
    # Cannot pull another case's evidence into an authorized case without access to the other case.
    _, ok, msg = attach_evidence_to_investigation(session, inv_a.id, "EVID-000102", allow_transfer=True, user=scoped_a)
    assert not ok and "Access denied" in msg
    _, ok, _ = attach_evidence_to_investigation(session, inv_a.id, "EVID-000103", user=scoped_a)
    assert ok
    _, ok, msg = detach_evidence_from_investigation(session, inv_b.id, "EVID-000102", user=scoped_a)
    assert not ok and "Access denied" in msg
    _, ok, _ = detach_evidence_from_investigation(session, inv_a.id, "EVID-000103", user=scoped_a)
    assert ok


def test_mint_requires_excerpt_in_source_and_authorized_user(mem_session):
    from app.evidence.provenance import create_evidence_item

    session, inv_a, inv_b = mem_session
    doc = session.query(Document).first()
    with pytest.raises(ValueError, match="does not occur"):
        create_evidence_item(session, doc.id, "fabricated quote", require_excerpt_in_source=True)
    with pytest.raises(PermissionError):
        create_evidence_item(session, doc.id, "Fixture text 0", investigation_id=inv_b.id, user=_user(scope=[inv_a.id]))
    ev = create_evidence_item(session, doc.id, "  fixture   TEXT 0 ", require_excerpt_in_source=True, user=_user(scope=[inv_a.id]))
    assert ev.evidence_id.startswith("EVID-")


@pytest.mark.parametrize("lookalike", ["evid-000101", "EVID 000101", "EVID-12345", "Evid_000101", "EVID—000101", "EVID:000101"])
def test_citation_lookalikes_are_rejected_and_neutralized(mem_session, lookalike):
    from app.evidence.citations import sanitize_citations, validate_citations

    session, inv_a, _ = mem_session
    text = f"OBSERVED: claim [{lookalike}] and valid [EVID-000101]."
    res = validate_citations(session, text, authorized_tokens=["EVID-000101"], investigation_id=inv_a.id)
    assert lookalike in res["malformed_citations"]
    assert res["valid_citations"] == ["EVID-000101"]
    assert res["is_fully_sourced"] is False
    clean, changed = sanitize_citations(text, res["invalid_citations"])
    assert changed and lookalike not in clean and "[EVID-000101]" in clean


def test_validate_citations_tolerates_non_string_input(mem_session):
    from app.evidence.citations import validate_citations

    session, _, _ = mem_session
    for value in (None, 12345, b"EVID-000101 bytes", ["EVID-000101"]):
        res = validate_citations(session, value)
        assert isinstance(res, dict) and "valid_citations" in res
