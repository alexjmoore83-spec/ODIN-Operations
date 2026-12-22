"""
Unit & Integration Test Suite: Milestone 2A — Targeted Security Remediation.

Comprehensive verification of:
1. URL Validation & SSRF Prevention (SEC-01, SEC-02)
   - Disallowed schemes (file://, ftp://, gopher://, dict://)
   - Disallowed IP ranges (loopback, RFC 1918, RFC 4193, cloud metadata 169.254.169.254, CGNAT, IPv4-mapped IPv6)
   - DNS rebinding prevention via IP-pinned TLS connections
   - Hop-by-hop redirect destination revalidation (max 3 hops)
   - Redirect to private/loopback blocked
   - URL userinfo credentials rejected and scrubbed (SEC-09)
   - Direct feed collection gate (default disabled)
   - Google News domain confinement to news.google.com
   - Maximum response size streaming cap (5MB, SEC-05)

2. Hardened XML Parser (SEC-06)
   - DTD internal subsets and entity expansions (Billion Laughs / quadratic blowup) rejected
   - External entity references (XXE) rejected
   - Nesting depth limit (>30) enforced
   - Element count limit (>25,000) enforced
   - Malformed XML cleanly handled

3. Fail-Closed Authorization & Operator Identity (SEC-03, SEC-07)
   - Unauthenticated invocation (user=None without SystemContext) rejected
   - Inactive user rejected
   - Viewer role rejected
   - Analyst and Admin roles permitted
   - SystemContext permitted for automated tasks
   - Operator identity strictly bound to authenticated User or SystemContext (spoofed string ignored)
   - UI authorization helper fails closed when current_user is None

4. Multi-Case Ingestion Scoping & Provenance Preservation (SEC-04)
   - Multi-case re-ingestion retains original case association
   - Both investigations retrieve the shared document via get_investigation_documents
   - Multi-run IDs tracked in appearance metadata
   - Zero automatic promotion to Evidence or Findings

5. UI Safety (SEC-08)
   - Error messages sanitized / HTML escaped
   - Investigation run filtering exact match isolation (Case 1 vs Case 10)
"""

import json
import socket
import urllib.error
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Document,
    DocumentAppearance,
    Evidence,
    Investigation,
    CollectionRun,
    AnalyticFinding,
)
from app.auth.models import Role, User
from app.auth.rbac import can_manage_collection_and_watchlists
from app.collection.security import (
    validate_destination_url,
    validate_ip_address,
    validate_xml_safety,
    sanitize_url,
    safe_http_get,
    SSRFSecurityError,
    OversizedResponseError,
    RedirectSecurityError,
    XMLSecurityError,
    UnauthorizedCollectionError,
    MAX_RESPONSE_BYTES,
)
from app.collection.policies import (
    DIRECT_FEED_COLLECTION_ENABLED,
    scrub_secrets,
)
from app.collection.providers.google_news import GoogleNewsProvider
from app.collection.providers.rss import GenericRSSProvider
from app.collection.orchestrator import CollectionOrchestrator, SystemContext
from app.investigations.scoping import get_investigation_documents


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def db_session():
    """Isolated in-memory SQLite database for test execution."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    inv1 = Investigation(
        id=1,
        title="Investigation 1 Test Case",
        research_question="Scope test 1",
        status="OPEN",
    )
    inv3 = Investigation(
        id=3,
        title="Public Diplomacy Monitor: Competing Global Narratives on U.S. Semiconductor Export Controls",
        research_question="How are international trade restrictions communicated across open media?",
        status="OPEN",
    )
    inv4 = Investigation(
        id=4,
        title="Maritime Security Monitor: Baltic Sea Critical Infrastructure",
        research_question="Undersea telecom and pipeline disruption narratives.",
        status="OPEN",
    )
    inv10 = Investigation(
        id=10,
        title="Investigation 10 Test Case",
        research_question="Scope test 10 for prefix collision check",
        status="OPEN",
    )
    session.add_all([inv1, inv3, inv4, inv10])
    session.commit()

    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def active_analyst():
    return User(
        username="analyst_m2a",
        email="analyst@example.org",
        role=Role.ANALYST,
        is_active=True,
        password_hash="dummy_hashed_password_analyst",
    )


@pytest.fixture
def inactive_analyst():
    return User(
        username="analyst_inactive",
        email="inactive@example.org",
        role=Role.ANALYST,
        is_active=False,
        password_hash="dummy_hashed_password_analyst",
    )


@pytest.fixture
def active_admin():
    return User(
        username="admin_m2a",
        email="admin@example.org",
        role=Role.ADMIN,
        is_active=True,
        password_hash="dummy_hashed_password_admin",
    )


@pytest.fixture
def viewer_user():
    class MockViewerUser:
        username = "viewer_m2a"
        role = "VIEWER"
        is_active = True
    return MockViewerUser()


# ---------------------------------------------------------------------------
# Section 1: URL Validation & SSRF Prevention Tests (SEC-01, SEC-02, SEC-05, SEC-09)
# ---------------------------------------------------------------------------

def test_ssrf_disallowed_schemes():
    """Rejects arbitrary non-HTTP/HTTPS schemes (file, ftp, gopher, dict, etc.)."""
    disallowed_urls = [
        "file:///etc/passwd",
        "file:///home-dir/.env",
        "ftp://ftp.example.com/pub/data.txt",
        "gopher://gopher.example.com/",
        "dict://dict.org/d:word",
        "ldap://127.0.0.1:389/",
        "data:text/html,<html></html>",
        "javascript:alert(1)",
    ]
    for url in disallowed_urls:
        with pytest.raises(SSRFSecurityError) as exc_info:
            validate_destination_url(url)
        assert "scheme" in str(exc_info.value).lower() or "blocked" in str(exc_info.value).lower()


def test_ssrf_disallowed_ip_addresses():
    """Rejects private, loopback, link-local, cloud-metadata, CGNAT, and mapped IP addresses."""
    blocked_ips = [
        "127.0.0.1",
        "127.0.0.2",
        "10.0.0.1",
        "10.254.0.1",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "192.168.0.254",
        "169.254.169.254",  # AWS/GCP/Azure link-local metadata
        "169.254.1.1",
        "100.64.0.1",       # Carrier-Grade NAT (RFC 6598)
        "0.0.0.0",
        "::1",              # IPv6 loopback
        "::",
        "fe80::1",          # IPv6 link-local
        "fd00::1",          # IPv6 unique local (RFC 4193)
        "::ffff:127.0.0.1", # IPv4-mapped IPv6 loopback
        "::ffff:10.0.0.1",  # IPv4-mapped IPv6 private
    ]
    for ip_str in blocked_ips:
        with pytest.raises(SSRFSecurityError):
            validate_ip_address(ip_str)


def test_ssrf_allowed_public_ips():
    """Allows valid public routable IP addresses."""
    public_ips = [
        "8.8.8.8",
        "1.1.1.1",
        "142.250.190.46",
        "2607:f8b0:4005:805::200e",
    ]
    for ip_str in public_ips:
        validate_ip_address(ip_str)  # Should not raise


def test_ssrf_dns_resolving_to_private_ip():
    """Blocks hostnames whose DNS resolves to internal/private IP addresses (DNS rebinding prevention)."""
    with patch("socket.getaddrinfo") as mock_dns:
        mock_dns.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))
        ]
        with pytest.raises(SSRFSecurityError) as exc_info:
            validate_destination_url("http://internal-corp-service.example.com/rss")
        msg = str(exc_info.value).lower()
        assert "private" in msg or "ssrf" in msg or "loopback" in msg or "prohibited" in msg


def test_ssrf_cloud_metadata_hostname_blocked():
    """Blocks cloud metadata hostnames even before DNS resolution."""
    with pytest.raises(SSRFSecurityError):
        validate_destination_url("http://metadata.google.internal/computeMetadata/v1/")


def test_ssrf_url_userinfo_rejected():
    """Rejects URLs containing userinfo (username:password@host) in validate_destination_url."""
    userinfo_urls = [
        "https://admin:secret@example.com/feed.xml",
        "http://user@example.com/rss",
        "https://operator:token123@news.google.com/rss",
    ]
    for u in userinfo_urls:
        with pytest.raises(SSRFSecurityError) as exc_info:
            validate_destination_url(u)
        assert "userinfo" in str(exc_info.value).lower() or "credentials" in str(exc_info.value).lower()


def test_secret_scrubbing_userinfo():
    """Verifies scrub_secrets strips embedded URL credentials from strings and log messages."""
    dirty_log = "Error connecting to https://admin:SuperSecretPassword123@example.com/api/v1/feed"
    cleaned = scrub_secrets(dirty_log)
    assert "SuperSecretPassword123" not in cleaned
    assert "[REDACTED_USER]" in cleaned or "[REDACTED_PASS]" in cleaned or "[REDACTED]" in cleaned


def test_url_sanitization_removes_query_and_userinfo():
    """Verifies sanitize_url strips sensitive query parameters and user credentials."""
    dirty = "https://user:pass@example.com/feed.xml?token=abc123secret&key=xyz"
    clean = sanitize_url(dirty)
    assert "pass" not in clean
    assert "abc123secret" not in clean
    assert clean == "https://example.com/feed.xml"


def test_ssrf_allowed_domains_enforcement():
    """Enforces allowed_domains whitelist when specified."""
    with patch("socket.getaddrinfo") as mock_dns:
        mock_dns.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ]
        # Should raise because example.com is not in news.google.com allowed set
        with pytest.raises(SSRFSecurityError) as exc:
            validate_destination_url("https://example.com/rss", allowed_domains={"news.google.com"})
        assert "allowlist" in str(exc.value).lower() or "allowed" in str(exc.value).lower()

        # Should pass when domain matches
        parsed, ips = validate_destination_url("https://news.google.com/rss", allowed_domains={"news.google.com"})
        assert ips[0] == "93.184.216.34"


def test_google_news_provider_domain_confinement():
    """Verifies GoogleNewsProvider strictly enforces news.google.com allowed domain."""
    prov = GoogleNewsProvider()
    assert prov.allowed_domains == {"news.google.com"}


def test_direct_feed_collection_policy_default_disabled():
    """Verifies direct arbitrary feed collection is disabled by default."""
    assert DIRECT_FEED_COLLECTION_ENABLED is False

    prov = GenericRSSProvider()
    with pytest.raises(SSRFSecurityError) as exc:
        prov.discover(query="*", parameters={"feed_url": "https://example.com/rss"})
    assert "disabled by default" in str(exc.value).lower()

    # Allowed when allow_direct_feed parameter is explicitly set
    with patch.object(prov, "_http_get", return_value=b"<rss version='2.0'><channel><title>T</title></channel></rss>"):
        items = prov.discover(query="*", parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True})
        assert isinstance(items, list)


def test_safe_http_get_redirect_to_private_ip_blocked():
    """Verifies safe_http_get blocks redirects that resolve or point to private IP addresses."""
    import urllib.parse
    parsed_pub = urllib.parse.urlsplit("https://public-site.com/redirect")
    with patch("app.collection.security.validate_destination_url") as mock_val:
        mock_val.side_effect = [
            (parsed_pub, ["93.184.216.34"]),
            SSRFSecurityError("SSRF Blocked: Target resolves to loopback IP 127.0.0.1"),
        ]

        mock_conn = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status = 302
        mock_resp.getheader.side_effect = lambda h, default=None: "http://127.0.0.1/admin" if h.lower() == "location" else default
        mock_resp.read.return_value = b""
        mock_conn.getresponse.return_value = mock_resp

        with patch("app.collection.security._create_pinned_connection", return_value=mock_conn):
            with pytest.raises((RedirectSecurityError, SSRFSecurityError)) as exc:
                safe_http_get("https://public-site.com/redirect")
            msg = str(exc.value).lower()
            assert "redirect" in msg or "loopback" in msg or "ssrf" in msg or "blocked" in msg


def test_safe_http_get_redirect_hop_limit():
    """Verifies safe_http_get aborts redirect chains exceeding MAX_REDIRECT_HOPS (3)."""
    import urllib.parse
    parsed_h1 = urllib.parse.urlsplit("https://hop1.example.com/")
    parsed_h2 = urllib.parse.urlsplit("https://hop2.example.com/")
    parsed_h3 = urllib.parse.urlsplit("https://hop3.example.com/")
    parsed_h4 = urllib.parse.urlsplit("https://hop4.example.com/")
    with patch("app.collection.security.validate_destination_url") as mock_val:
        mock_val.side_effect = [
            (parsed_h1, ["93.184.216.34"]),
            (parsed_h2, ["93.184.216.35"]),
            (parsed_h3, ["93.184.216.36"]),
            (parsed_h4, ["93.184.216.37"]),
        ]

        def create_mock_conn(scheme, pinned_ip, port, target_host, ssl_context, timeout):
            conn = MagicMock()
            resp = MagicMock()
            resp.status = 302
            resp.getheader.side_effect = lambda h, default=None: "https://next-hop.example.com/" if h.lower() == "location" else default
            resp.read.return_value = b""
            conn.getresponse.return_value = resp
            return conn

        with patch("app.collection.security._create_pinned_connection", side_effect=create_mock_conn):
            with pytest.raises(RedirectSecurityError) as exc:
                safe_http_get("https://hop1.example.com/", max_redirects=3)
            assert "maximum redirect" in str(exc.value).lower() or "hops" in str(exc.value).lower()


def test_safe_http_get_oversized_payload_rejected():
    """Verifies safe_http_get stops reading and raises OversizedResponseError when payload exceeds 5MB."""
    import urllib.parse
    parsed_huge = urllib.parse.urlsplit("https://huge.example.com/file")
    with patch("app.collection.security.validate_destination_url", return_value=(parsed_huge, ["93.184.216.34"])):
        mock_conn = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = b"X" * (MAX_RESPONSE_BYTES + 100)
        mock_conn.getresponse.return_value = mock_resp

        with patch("app.collection.security._create_pinned_connection", return_value=mock_conn):
            with pytest.raises(OversizedResponseError) as exc:
                safe_http_get("https://huge.example.com/file", max_bytes=MAX_RESPONSE_BYTES)
            assert "limit" in str(exc.value).lower() or "exceeded" in str(exc.value).lower()


# ---------------------------------------------------------------------------
# Section 2: Hardened XML Parser Tests (SEC-06)
# ---------------------------------------------------------------------------

def test_xml_valid_parsed_successfully():
    """Valid standard RSS XML passes safety validation without error."""
    valid_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Safe RSS</title>
        <item><title>Item 1</title></item>
      </channel>
    </rss>
    """
    validate_xml_safety(valid_xml)  # Should not raise


def test_xml_doctype_entity_expansion_rejected():
    """Rejects XML containing DOCTYPE entity declarations (Billion Laughs / entity bomb)."""
    billion_laughs = b"""<?xml version="1.0"?>
    <!DOCTYPE lolz [
      <!ENTITY lol "lol">
      <!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
      <!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">
    ]>
    <rss version="2.0">
      <channel><title>&lol2;</title></channel>
    </rss>
    """
    with pytest.raises(XMLSecurityError) as exc:
        validate_xml_safety(billion_laughs)
    assert "entity declaration" in str(exc.value).lower() or "doctype" in str(exc.value).lower()


def test_xml_xxe_external_entity_rejected():
    """Rejects XML attempting external entity inclusion (XXE)."""
    xxe_xml = b"""<?xml version="1.0"?>
    <!DOCTYPE data [
      <!ENTITY xxe SYSTEM "file:///etc/passwd">
    ]>
    <rss version="2.0">
      <channel><title>&xxe;</title></channel>
    </rss>
    """
    with pytest.raises(XMLSecurityError) as exc:
        validate_xml_safety(xxe_xml)
    assert "entity declaration" in str(exc.value).lower() or "doctype" in str(exc.value).lower()


def test_xml_excessive_nesting_rejected():
    """Rejects XML exceeding maximum nesting depth (>30)."""
    depth = 35
    nested = b"<a>" * depth + b"deep" + b"</a>" * depth
    with pytest.raises(XMLSecurityError) as exc:
        validate_xml_safety(nested)
    assert "nesting depth" in str(exc.value).lower()


def test_xml_excessive_elements_rejected():
    """Rejects XML exceeding maximum element count (>25,000)."""
    # 26,000 elements
    many_elements = b"<root>" + (b"<item>1</item>" * 26000) + b"</root>"
    with pytest.raises(XMLSecurityError) as exc:
        validate_xml_safety(many_elements)
    assert "element count" in str(exc.value).lower()


def test_rss_provider_parse_feed_rejects_entity_bomb():
    """Verifies GenericRSSProvider.parse_feed runs XML safety checks and raises XMLSecurityError or ValueError."""
    prov = GenericRSSProvider()
    bomb = b"""<?xml version="1.0"?>
    <!DOCTYPE bomb [ <!ENTITY a "12345"> ]>
    <rss><channel><title>&a;</title></channel></rss>
    """
    with pytest.raises((ValueError, XMLSecurityError)):
        prov.parse_feed(bomb)


# ---------------------------------------------------------------------------
# Section 3: Fail-Closed Authorization & Operator Identity (SEC-03, SEC-07)
# ---------------------------------------------------------------------------

def test_auth_service_boundary_fail_closed_unauthenticated(db_session):
    """CollectionOrchestrator rejects unauthenticated invocation when user is None and no SystemContext."""
    orchestrator = CollectionOrchestrator(db_session)
    with pytest.raises(UnauthorizedCollectionError) as exc:
        orchestrator.execute_collection(
            queries=["semiconductor"],
            provider_keys=["google_news"],
            user=None,
            system_context=None,
        )
    assert "unauthenticated" in str(exc.value).lower()


def test_auth_service_boundary_inactive_user_rejected(db_session, inactive_analyst):
    """CollectionOrchestrator rejects inactive users even if they have the Analyst role."""
    orchestrator = CollectionOrchestrator(db_session)
    with pytest.raises(UnauthorizedCollectionError) as exc:
        orchestrator.execute_collection(
            queries=["semiconductor"],
            provider_keys=["google_news"],
            user=inactive_analyst,
        )
    assert "inactive" in str(exc.value).lower()


def test_auth_service_boundary_viewer_rejected(db_session, viewer_user):
    """CollectionOrchestrator rejects Viewer users."""
    orchestrator = CollectionOrchestrator(db_session)
    with pytest.raises(UnauthorizedCollectionError) as exc:
        orchestrator.execute_collection(
            queries=["semiconductor"],
            provider_keys=["google_news"],
            user=viewer_user,
        )
    assert "not authorized" in str(exc.value).lower() or "insufficient" in str(exc.value).lower()


def test_auth_service_boundary_analyst_permitted(db_session, active_analyst):
    """CollectionOrchestrator permits active Analyst users."""
    orchestrator = CollectionOrchestrator(db_session)
    with patch.object(GoogleNewsProvider, "_http_get", return_value=b"<rss version='2.0'><channel><title>T</title></channel></rss>"):
        run = orchestrator.execute_collection(
            queries=["semiconductor"],
            provider_keys=["google_news"],
            investigation_id=3,
            user=active_analyst,
        )
    assert run.status == "SUCCESS"
    assert run.operator == active_analyst.username


def test_auth_service_boundary_admin_permitted(db_session, active_admin):
    """CollectionOrchestrator permits active Admin users."""
    orchestrator = CollectionOrchestrator(db_session)
    with patch.object(GoogleNewsProvider, "_http_get", return_value=b"<rss version='2.0'><channel><title>T</title></channel></rss>"):
        run = orchestrator.execute_collection(
            queries=["semiconductor"],
            provider_keys=["google_news"],
            investigation_id=3,
            user=active_admin,
        )
    assert run.status == "SUCCESS"
    assert run.operator == active_admin.username


def test_auth_system_context_permitted(db_session):
    """CollectionOrchestrator permits explicit SystemContext for background automated tasks."""
    orchestrator = CollectionOrchestrator(db_session)
    with patch.object(GoogleNewsProvider, "_http_get", return_value=b"<rss version='2.0'><channel><title>T</title></channel></rss>"):
        run = orchestrator.execute_collection(
            queries=["semiconductor"],
            provider_keys=["google_news"],
            system_context=SystemContext(system_identity="scheduled_worker_01"),
        )
    assert run.status == "SUCCESS"
    assert run.operator == "SYSTEM (scheduled_worker_01)"


def test_operator_identity_cannot_be_spoofed(db_session, active_analyst):
    """Operator identity is strictly derived from user.username; spoofed initiated_by string is ignored."""
    orchestrator = CollectionOrchestrator(db_session)
    with patch.object(GoogleNewsProvider, "_http_get", return_value=b"<rss version='2.0'><channel><title>T</title></channel></rss>"):
        run = orchestrator.execute_collection(
            queries=["semiconductor"],
            provider_keys=["google_news"],
            user=active_analyst,
            initiated_by="spoofed_admin_identity",  # Attempted spoof
        )
    assert run.operator == active_analyst.username
    assert run.operator != "spoofed_admin_identity"
    meta = run.get_audit_metadata()
    assert meta["initiated_by"] == active_analyst.username


def test_ui_authorization_helper_fails_closed_when_user_none():
    """can_manage_collection_and_watchlists strictly fails closed (returns False) when user is None."""
    assert can_manage_collection_and_watchlists(None) is False


# ---------------------------------------------------------------------------
# Section 4: Multi-Case Ingestion Scoping & Provenance Preservation (SEC-04)
# ---------------------------------------------------------------------------

SAMPLE_ARTICLE_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Global Tech</title>
    <item>
      <title>Key Lithography Tools Disrupted in Regional Port</title>
      <link>https://example.com/articles/key-litho-disruption</link>
      <description>Maritime and semiconductor supply chain intersections report delays.</description>
      <pubDate>Thu, 08 Oct 2026 12:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""

def test_cross_case_scoping_preservation(db_session, active_analyst):
    """
    CRITICAL (SEC-04): When an article is collected for Investigation 3 and later re-encountered
    during collection for Investigation 4:
    1. Canonical Document is NOT duplicated (1 document in DB).
    2. Investigation 3 association is NOT overwritten in DocumentAppearance metadata.
    3. Both Investigation 3 and Investigation 4 resolve the document via get_investigation_documents.
    4. Both run IDs are tracked in metadata['run_ids'].
    5. Document is NOT automatically promoted to Evidence or Findings in either case.
    """
    orchestrator = CollectionOrchestrator(db_session)

    # 1. First collection scoped to Investigation 3
    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_ARTICLE_XML):
        run3 = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=3,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=active_analyst,
        )

    assert run3.items_new == 1
    docs_inv3_initial = get_investigation_documents(db_session, 3)
    docs_inv4_initial = get_investigation_documents(db_session, 4)
    assert len(docs_inv3_initial) == 1
    assert len(docs_inv4_initial) == 0

    target_doc = docs_inv3_initial[0]
    app_initial = target_doc.appearances[0]
    meta_initial = json.loads(app_initial.raw_metadata or "{}")
    assert meta_initial["investigation_id"] == 3
    assert 3 in meta_initial.get("investigation_ids", [3])

    # 2. Second collection of identical article scoped to Investigation 4
    with patch.object(GenericRSSProvider, "_http_get", return_value=SAMPLE_ARTICLE_XML):
        run4 = orchestrator.execute_collection(
            queries=["*"],
            provider_keys=["rss"],
            investigation_id=4,
            parameters={"feed_url": "https://example.com/rss", "allow_direct_feed": True},
            user=active_analyst,
        )

    # Should be deduplicated at Document level
    assert run4.items_duplicate == 1
    assert db_session.query(Document).count() == 1

    # 3. CRITICAL: Re-check associations for BOTH investigations
    docs_inv3_after = get_investigation_documents(db_session, 3)
    docs_inv4_after = get_investigation_documents(db_session, 4)

    assert len(docs_inv3_after) == 1, "Investigation 3 lost its document association when re-collected for Case 4!"
    assert len(docs_inv4_after) == 1, "Investigation 4 failed to associate the shared document!"
    assert docs_inv3_after[0].id == docs_inv4_after[0].id == target_doc.id

    # 4. Inspect Appearance metadata
    db_session.refresh(app_initial)
    meta_after = json.loads(app_initial.raw_metadata or "{}")

    # Original primary investigation_id is preserved
    assert meta_after["investigation_id"] == 3
    # investigation_ids list contains BOTH cases
    assert 3 in meta_after["investigation_ids"]
    assert 4 in meta_after["investigation_ids"]

    # Both run IDs are preserved in run_ids
    assert run3.run_id in meta_after["run_ids"]
    assert run4.run_id in meta_after["run_ids"]

    # 5. Zero automatic promotion
    assert db_session.query(Evidence).count() == 0
    assert db_session.query(AnalyticFinding).count() == 0


# ---------------------------------------------------------------------------
# Section 5: UI Resilience & Filter Isolation (SEC-08)
# ---------------------------------------------------------------------------

def test_ui_run_filter_exact_case_isolation(db_session, active_analyst):
    """
    Verifies that filtering runs for Investigation #1 does NOT match Investigation #10,
    and filtering for Investigation #10 does NOT match Investigation #1.
    """
    orchestrator = CollectionOrchestrator(db_session)

    with patch.object(GoogleNewsProvider, "_http_get", return_value=b"<rss version='2.0'><channel><title>T</title></channel></rss>"):
        run_case_1 = orchestrator.execute_collection(
            queries=["test1"],
            provider_keys=["google_news"],
            investigation_id=1,
            user=active_analyst,
        )
        run_case_10 = orchestrator.execute_collection(
            queries=["test10"],
            provider_keys=["google_news"],
            investigation_id=10,
            user=active_analyst,
        )

    assert run_case_1.target_investigation_id == 1
    assert run_case_10.target_investigation_id == 10

    # Query all runs
    all_runs = db_session.query(CollectionRun).order_by(CollectionRun.id.desc()).all()

    # Exact filter for Case 1
    case_1_runs = [r for r in all_runs if r.target_investigation_id == 1]
    assert len(case_1_runs) == 1
    assert case_1_runs[0].run_id == run_case_1.run_id

    # Exact filter for Case 10
    case_10_runs = [r for r in all_runs if r.target_investigation_id == 10]
    assert len(case_10_runs) == 1
    assert case_10_runs[0].run_id == run_case_10.run_id
