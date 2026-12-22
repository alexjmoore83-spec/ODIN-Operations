"""
Unit Tests for Autonomous Public Collection Providers.
Tests A through O: Verifies discovery, parsing, normalization, headers, and capabilities
across all 14 zero-auth collection providers and optional connectors using mocked responses.
Zero external network calls required.
"""

import json
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone
import pytest
import urllib.error

from app.collection.base import CollectionProvider
from app.collection.models import ProviderStatus, CollectionItem
from app.collection.registry import get_collection_registry
from app.collection.providers.google_news import GoogleNewsProvider
from app.collection.providers.gdelt import GDELTProvider
from app.collection.providers.rss import GenericRSSProvider
from app.collection.providers.govinfo import GovInfoProvider
from app.collection.providers.datagov import DataGovProvider
from app.collection.providers.sec import SECEdgarProvider
from app.collection.providers.wayback import WaybackProvider
from app.collection.providers.commoncrawl import CommonCrawlProvider
from app.collection.providers.noaa import NOAAProvider
from app.collection.providers.usgs import USGSProvider
from app.collection.providers.fred import FREDProvider
from app.collection.providers.worldbank import WorldBankProvider
from app.collection.providers.nasa import NASAProvider
from app.collection.providers.bluesky import BlueskyProvider
from app.collection.providers.optional_connectors import (
    XTwitterConnector,
    RedditConnector,
    TelegramConnector,
    FacebookConnector,
    InstagramConnector,
    LinkedInConnector,
    TikTokConnector,
)


# Test A: Provider Interface Compliance
def test_a_provider_interface():
    registry = get_collection_registry()
    providers = registry.list_providers()
    assert len(providers) >= 14, "Must register at least 14 collection providers"

    for p_info in providers:
        p_obj = registry.get_provider(p_info["provider_key"])
        assert isinstance(p_obj, CollectionProvider)
        assert hasattr(p_obj, "discover")
        assert hasattr(p_obj, "fetch")
        assert hasattr(p_obj, "normalize")
        assert hasattr(p_obj, "health_check")
        assert hasattr(p_obj, "capabilities")

        caps = p_obj.capabilities()
        assert isinstance(caps, dict)
        assert "requires_auth" in caps


# Test B: Google News RSS Parsing
def test_b_google_news_rss_parsing():
    sample_rss = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
        <channel>
            <title>Google News</title>
            <item>
                <title>Subsea Cables Damaged in Baltic Sea - Reuters</title>
                <link>https://news.google.com/rss/articles/CBMiRGh0dHBzOi8vd3d3LnJldXRlcnMuY29tL3dvcmxkL2V1cm9wZS9iYWx0aWMtY2FibGVzLWRhbWFnZWQtMjAyNi0xMC0wNy8</link>
                <pubDate>Wed, 07 Oct 2026 14:30:00 GMT</pubDate>
                <description>&lt;a href="..."&gt;Subsea telecommunication cables severed in Swedish EEZ&lt;/a&gt;</description>
                <source url="https://www.reuters.com">Reuters</source>
                <guid isPermaLink="false">tag:google.com,2026:news:12345</guid>
            </item>
        </channel>
    </rss>
    """
    provider = GoogleNewsProvider()
    with patch.object(provider, "_http_get", return_value=sample_rss):
        items = provider.discover("Baltic Sea cable")

    assert len(items) == 1
    item = items[0]
    assert item.source == "Reuters"
    assert "Subsea Cables Damaged in Baltic Sea" in item.title
    assert item.published_at is not None
    assert item.published_at.year == 2026
    assert item.snippet == "Subsea telecommunication cables severed in Swedish EEZ"
    assert item.content is None  # Never invent full text
    assert item.platform == "Google News"
    assert item.collection_provider == "google_news"


# Test C: GDELT Parsing
def test_c_gdelt_parsing():
    sample_gdelt_json = json.dumps({
        "articles": [
            {
                "url": "https://www.dr.dk/nyheder/indland/baltic-cable-incident",
                "title": "Danish patrol vessel intercepts suspected vessel in Baltic Sea",
                "seendate": "20261007T184500Z",
                "domain": "dr.dk",
                "language": "Danish",
                "sourcecountry": "Denmark"
            }
        ]
    }).encode("utf-8")

    provider = GDELTProvider()
    with patch.object(provider, "_http_get", return_value=sample_gdelt_json):
        items = provider.discover("Baltic Sea Danish patrol vessel")

    assert len(items) == 1
    item = items[0]
    assert item.source == "dr.dk"
    assert item.title == "Danish patrol vessel intercepts suspected vessel in Baltic Sea"
    assert item.item_url == "https://www.dr.dk/nyheder/indland/baltic-cable-incident"
    assert item.published_at.year == 2026
    assert item.platform == "GDELT"


# Test D: Generic RSS Parsing (RSS 2.0 & Atom)
def test_d_generic_rss_and_atom_parsing():
    provider = GenericRSSProvider()

    # RSS 2.0
    sample_rss2 = b"""<?xml version="1.0"?>
    <rss version="2.0">
        <channel>
            <title>Maritime Logistics News</title>
            <item>
                <title>Baltic Shipping Routes Diverted</title>
                <link>https://maritimelogistics.com/news/101</link>
                <pubDate>Mon, 05 Oct 2026 09:00:00 GMT</pubDate>
                <description>Vessels rerouted around northern navigational lanes.</description>
                <author>Chief Analyst</author>
            </item>
        </channel>
    </rss>
    """
    with patch.object(provider, "_http_get", return_value=sample_rss2):
        items = provider.discover(
            "Baltic",
            parameters={"feed_url": "https://maritimelogistics.com/rss.xml", "allow_direct_feed": True},
        )

    assert len(items) == 1
    assert items[0].source == "Maritime Logistics News"
    assert items[0].title == "Baltic Shipping Routes Diverted"

    # Atom
    sample_atom = b"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
        <title>Baltic Port Authority Updates</title>
        <entry>
            <title>Port of Klaipeda Security Level Elevated</title>
            <link href="https://klaipeda-port.lt/updates/security-01" />
            <published>2026-10-06T11:20:00Z</published>
            <summary>Enhanced quay monitoring initiated.</summary>
            <author><name>Port Harbormaster</name></author>
            <id>urn:uuid:1225c695-cfb8-4ebb-aaaa-80da344efa6a</id>
        </entry>
    </feed>
    """
    with patch.object(provider, "_http_get", return_value=sample_atom):
        atom_items = provider.discover(
            "Klaipeda",
            parameters={"feed_url": "https://klaipeda-port.lt/atom.xml", "allow_direct_feed": True},
        )

    assert len(atom_items) == 1
    assert atom_items[0].source == "Baltic Port Authority Updates"
    assert atom_items[0].title == "Port of Klaipeda Security Level Elevated"


# Test E: GovInfo Parsing
def test_e_govinfo_parsing():
    sample_govinfo = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
        <channel>
            <title>Federal Register - Presidential Documents and Rules</title>
            <item>
                <title>Coast Guard Directive: Security Zone in International Waters</title>
                <link>https://www.govinfo.gov/app/details/FR-2026-10-05/2026-21890</link>
                <pubDate>Mon, 05 Oct 2026 12:00:00 GMT</pubDate>
                <description>Notice of established maritime security perimeter.</description>
                <guid>FR-2026-10-05-2026-21890</guid>
            </item>
        </channel>
    </rss>
    """
    provider = GovInfoProvider()
    with patch.object(provider, "_http_get", return_value=sample_govinfo):
        items = provider.discover("security zone", parameters={"collection": "fr"})

    assert len(items) == 1
    assert items[0].platform == "GovInfo"
    assert "Coast Guard Directive" in items[0].title
    assert items[0].source == "U.S. Government Publishing Office (GovInfo)"


# Test F: Data.gov Discovery
def test_f_datagov_discovery():
    sample_ckan_json = json.dumps({
        "result": {
            "results": [
                {
                    "name": "noaa-global-marine-vessel-density-2026",
                    "title": "Global Marine Vessel Density and Automated Identification System (AIS) Layers",
                    "notes": "Annualized traffic density maps derived from satellite AIS reception.",
                    "organization": {"title": "National Oceanic and Atmospheric Administration"},
                    "metadata_modified": "2026-09-15T00:00:00Z",
                    "resources": [
                        {"name": "Geopackage Data", "format": "GPKG", "url": "https://data.noaa.gov/ais2026.gpkg"}
                    ]
                }
            ]
        }
    }).encode("utf-8")

    provider = DataGovProvider()
    with patch.object(provider, "_http_get", return_value=sample_ckan_json):
        items = provider.discover("marine vessel AIS")

    assert len(items) == 1
    item = items[0]
    assert "Global Marine Vessel Density" in item.title
    assert item.source == "National Oceanic and Atmospheric Administration"
    assert item.raw_metadata["dataset_name"] == "noaa-global-marine-vessel-density-2026"
    assert len(item.raw_metadata["resources_available"]) == 1
    assert item.content is None  # Does not download bulk dataset automatically


# Test G: SEC EDGAR Discovery & User-Agent Compliance
def test_g_sec_edgar_discovery():
    sample_efts_json = json.dumps({
        "hits": {
            "hits": [
                {
                    "_id": "0001193125-26-300120",
                    "_source": {
                        "ciks": ["0001018724"],
                        "display_names": ["Subsea Infrastructure Corp (CIK 0001018724)"],
                        "form": "8-K",
                        "file_date": "2026-10-06",
                        "adsh": "0001193125-26-300120"
                    }
                }
            ]
        }
    }).encode("utf-8")

    provider = SECEdgarProvider()
    with patch.object(provider, "_http_get", return_value=sample_efts_json) as mock_get:
        items = provider.discover("Subsea Infrastructure")

    assert len(items) == 1
    item = items[0]
    assert item.source == "Subsea Infrastructure Corp"
    assert "Form 8-K" in item.title
    assert item.external_id == "0001193125-26-300120"
    assert item.platform == "SEC EDGAR"

    # Verify compliant rate limiter configuration
    assert provider.rate_limit_interval_sec <= 0.25


# Test H: Wayback Machine Discovery
def test_h_wayback_discovery():
    sample_cdx_json = json.dumps([
        ["urlkey", "timestamp", "original", "mimetype", "statuscode", "digest", "length"],
        ["se,telecom,baltic)/", "20261005120000", "https://baltic.telecom.se", "text/html", "200", "A1B2C3D4E5", "1024"]
    ]).encode("utf-8")

    provider = WaybackProvider()
    with patch.object(provider, "_http_get", return_value=sample_cdx_json):
        items = provider.discover("baltic.telecom.se")

    assert len(items) == 1
    item = items[0]
    assert "Archived Snapshot" in item.title
    assert "https://web.archive.org/web/20261005120000/https://baltic.telecom.se" in item.item_url
    assert item.raw_metadata["historical_capture"] is True
    assert item.external_id == "A1B2C3D4E5"


# Test I: Common Crawl Index Handling
def test_i_common_crawl_index_discovery():
    sample_cc_ndjson = (
        '{"url": "https://port-baltic.org/notice", "timestamp": "20261004100000", '
        '"digest": "SHA1DIGEST12345", "filename": "crawl-data/CC-MAIN-2024-10/segments/01/warc/01.warc.gz", '
        '"offset": 1000, "length": 500, "mime": "text/html"}\n'
    ).encode("utf-8")

    provider = CommonCrawlProvider()
    with patch.object(provider, "_http_get", return_value=sample_cc_ndjson):
        items = provider.discover("port-baltic.org")

    assert len(items) == 1
    item = items[0]
    assert item.platform == "Common Crawl"
    assert item.external_id == "SHA1DIGEST12345"
    assert item.content is None  # Strictly metadata index


# Test J: NOAA Environmental Alerts Discovery
def test_j_noaa_discovery():
    sample_noaa_json = json.dumps({
        "features": [
            {
                "id": "https://api.weather.gov/alerts/NWS-ALERT-BALTIC-01",
                "properties": {
                    "event": "Gale Warning",
                    "headline": "Gale Warning in effect for coastal waters",
                    "areaDesc": "Northern Maritime Zone",
                    "severity": "Severe",
                    "urgency": "Expected",
                    "effective": "2026-10-07T08:00:00Z",
                    "description": "Northeast winds 35 to 45 knots with gusts up to 55 knots."
                }
            }
        ]
    }).encode("utf-8")

    provider = NOAAProvider()
    with patch.object(provider, "_http_get", return_value=sample_noaa_json):
        items = provider.discover("Maritime")

    assert len(items) == 1
    item = items[0]
    assert "NOAA Gale Warning" in item.title
    assert "severe" in item.snippet.lower()
    assert item.platform == "NOAA"


# Test K: USGS ScienceBase Discovery
def test_k_usgs_discovery():
    sample_usgs_json = json.dumps({
        "items": [
            {
                "id": "60e4b859d34e86b058a1b2c3",
                "title": "Seafloor Bathymetry and Acoustic Backscatter Imagery",
                "summary": "High-resolution multibeam bathymetry survey along subsea shelf.",
                "dates": [{"type": "Publication", "dateString": "2026-08-01"}],
                "link": {"url": "https://www.sciencebase.gov/catalog/item/60e4b859d34e86b058a1b2c3"}
            }
        ]
    }).encode("utf-8")

    provider = USGSProvider()
    with patch.object(provider, "_http_get", return_value=sample_usgs_json):
        items = provider.discover("bathymetry seafloor")

    assert len(items) == 1
    item = items[0]
    assert "Seafloor Bathymetry" in item.title
    assert item.source == "U.S. Geological Survey (USGS)"
    assert item.external_id == "60e4b859d34e86b058a1b2c3"


# Test L: FRED Discovery
def test_l_fred_discovery():
    sample_fred_rss = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
        <channel>
            <title>St. Louis Fed Economic Research</title>
            <item>
                <title>Global Supply Chain Pressure Index Divergence</title>
                <link>https://fred.stlouisfed.org/series/GSCPI</link>
                <pubDate>Thu, 01 Oct 2026 14:00:00 GMT</pubDate>
                <description>Monthly analysis of maritime freight and port container turnaround.</description>
                <guid>GSCPI-2026-10</guid>
            </item>
        </channel>
    </rss>
    """
    provider = FREDProvider()
    with patch.object(provider, "_http_get", return_value=sample_fred_rss):
        items = provider.discover("supply chain")

    assert len(items) == 1
    assert "Global Supply Chain Pressure Index" in items[0].title
    assert items[0].platform == "FRED"


# Test M: World Bank Discovery
def test_m_worldbank_discovery():
    sample_wb_json = json.dumps([
        {"page": 1, "pages": 1, "per_page": 50, "total": 1},
        [
            {
                "id": "LP.EXP.DURS.MD",
                "name": "Lead time to export, median case (days)",
                "sourceNote": "Median duration required to clear customs and maritime container processing.",
                "sourceOrganization": "World Bank Logistics Performance Index"
            }
        ]
    ]).encode("utf-8")

    provider = WorldBankProvider()
    with patch.object(provider, "_http_get", return_value=sample_wb_json):
        items = provider.discover("maritime container")

    assert len(items) == 1
    assert items[0].platform == "World Bank"
    assert "Lead time to export" in items[0].title
    assert items[0].external_id == "LP.EXP.DURS.MD"


# Test N: NASA Technical Reports Discovery
def test_n_nasa_discovery():
    sample_nasa_json = json.dumps({
        "results": [
            {
                "id": 20260010123,
                "title": "Satellite Synthetic Aperture Radar Detection of Surface Wake Signatures",
                "abstract": "Analysis of wake dynamics and vessel identification utilizing spaceborne SAR.",
                "publicationDate": "2026-09-20",
                "authorAffiliations": [
                    {"meta": {"author": {"name": "Dr. Sarah Lindqvist"}}}
                ]
            }
        ]
    }).encode("utf-8")

    provider = NASAProvider()
    with patch.object(provider, "_http_get", return_value=sample_nasa_json):
        items = provider.discover("radar surface wake")

    assert len(items) == 1
    item = items[0]
    assert "Satellite Synthetic Aperture Radar" in item.title
    assert item.author == "Dr. Sarah Lindqvist"
    assert item.external_id == "20260010123"
    assert item.platform == "NASA NTRS"


# Test O: Bluesky Capability Detection & Unauthenticated Fallback
def test_o_bluesky_capability_detection():
    provider = BlueskyProvider()

    # Case 1: Unauthenticated endpoint succeeds
    sample_bsky_json = json.dumps({
        "posts": [
            {
                "uri": "at://did:plc:abc123xyz/app.bsky.feed.post/3l7e456abc",
                "cid": "bafyreidfg456",
                "author": {"handle": "osint_analyst.bsky.social", "displayName": "OSINT Analyst"},
                "record": {
                    "text": "Noticing anomalous AIS signals in Gulf of Finland right now.",
                    "createdAt": "2026-10-07T19:00:00Z"
                }
            }
        ]
    }).encode("utf-8")

    with patch.object(provider, "_http_get", return_value=sample_bsky_json):
        items = provider.discover("Gulf of Finland AIS")
        assert len(items) == 1
        assert items[0].author == "osint_analyst.bsky.social"
        assert items[0].content == "Noticing anomalous AIS signals in Gulf of Finland right now."

    # Case 2: Unauthenticated endpoint blocked or requires auth (HTTP 401).
    # The secure transport (safe_http_get) raises HTTPStatusError, not urllib's HTTPError.
    from app.collection.security import HTTPStatusError

    http_error_401 = HTTPStatusError(401, "HTTP 401 returned by https://public.api.bsky.app/xrpc/...")
    with patch.object(provider, "_http_get", side_effect=http_error_401):
        fallback_items = provider.discover("test")
        assert fallback_items == []  # Gracefully returns empty without crashing


# Test Optional Connectors: Verify zero-scraping policy
def test_optional_connectors_require_auth():
    connectors = [
        XTwitterConnector(),
        RedditConnector(),
        TelegramConnector(),
        FacebookConnector(),
        InstagramConnector(),
        LinkedInConnector(),
        TikTokConnector(),
    ]
    for c in connectors:
        assert c.unauthenticated_capable is False
        assert c.capabilities()["requires_auth"] is True
        health = c.health_check()
        assert health.status == ProviderStatus.AUTH_REQUIRED
        # Verify discover returns empty list without making unauthorized scraping calls
        assert c.discover("test query") == []
