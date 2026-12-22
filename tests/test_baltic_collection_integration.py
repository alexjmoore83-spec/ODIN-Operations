"""
End-to-End Integration Test for Autonomous Public Collection Layer.
Workflow: "Operation Baltic Monitor"
Executes full pipeline:
Public Collection
  ↓
Normalization
  ↓
Deduplication & Document / DocumentAppearance Ingestion
  ↓
Provenance & Integrity Verification
  ↓
Analyst Evidence Promotion (EVID-xxxxxx)
  ↓
Narrative & Propagation Analysis
  ↓
AI Analytical Context Compatibility
"""

import json
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Base,
    Document,
    DocumentAppearance,
    Source,
    Evidence,
    Investigation,
    Narrative,
    NarrativeDocument,
    CollectionJob,
    CollectionRun,
)
from app.collection.models import CollectionItem
from app.collection.registry import CollectionProviderRegistry
from app.collection.orchestrator import CollectionOrchestrator
from app.collection.providers.google_news import GoogleNewsProvider
from app.collection.providers.gdelt import GDELTProvider
from app.collection.providers.rss import GenericRSSProvider
from app.collection.providers.wayback import WaybackProvider
from app.collection.providers.datagov import DataGovProvider
from app.collection.providers.bluesky import BlueskyProvider
from app.evidence.provenance import create_evidence_item, get_evidence_provenance
from app.network.propagation import analyze_cross_platform_propagation
from app.ai.context_builder import AnalyticalContextBuilder


@pytest.fixture
def test_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


def test_operation_baltic_monitor_e2e_workflow(test_db):
    # Step 1: Initialize Investigation
    investigation = Investigation(
        title="Operation Baltic Monitor",
        research_question="Monitor public information concerning Baltic Sea maritime infrastructure.",
        status="OPEN",
    )
    test_db.add(investigation)
    test_db.commit()

    # Step 2: Configure Collection Job
    job = CollectionJob(
        name="Baltic Infrastructure Monitoring",
        investigation_id=investigation.id,
        schedule="manual",
        enabled=False,
    )
    target_queries = [
        "Baltic Sea",
        "subsea cable",
        "undersea cable",
        "maritime infrastructure",
    ]
    job.set_queries(target_queries)
    job.set_providers(["google_news", "gdelt", "rss", "wayback", "datagov", "bluesky"])
    test_db.add(job)
    test_db.commit()

    # Step 3: Mock HTTP discovery responses for each target provider
    gn_rss = b"""<?xml version="1.0"?>
    <rss version="2.0">
        <channel>
            <item>
                <title>Baltic Subsea Cable Disruption Confirmed - Nordic Post</title>
                <link>https://nordicpost.no/article/baltic-cable-101</link>
                <pubDate>Wed, 07 Oct 2026 08:00:00 GMT</pubDate>
                <description>Operators report loss of telemetry on undersea fiber link.</description>
                <source url="https://nordicpost.no">Nordic Post</source>
            </item>
        </channel>
    </rss>"""

    gdelt_json = json.dumps({
        "articles": [
            {
                "url": "https://nordicpost.no/article/baltic-cable-101",  # Same URL syndication test
                "title": "Baltic Subsea Cable Disruption Confirmed",
                "seendate": "20261007T081500Z",
                "domain": "nordicpost.no",
                "language": "English",
                "sourcecountry": "Norway"
            },
            {
                "url": "https://shippingtimes.com/baltic-reroute",
                "title": "Maritime Traffic Diverted Around Gulf of Finland",
                "seendate": "20261007T090000Z",
                "domain": "shippingtimes.com",
                "language": "English",
                "sourcecountry": "United Kingdom"
            }
        ]
    }).encode("utf-8")

    generic_rss = b"""<?xml version="1.0"?>
    <rss version="2.0">
        <channel>
            <title>Baltic Marine Safety Alerts</title>
            <item>
                <title>Notice to Mariners: Subsea Inspection Vessels Active</title>
                <link>https://balticsafety.org/nav-warning-42</link>
                <pubDate>Wed, 07 Oct 2026 10:30:00 GMT</pubDate>
                <description>Restricted zone declared in Swedish EEZ.</description>
            </item>
        </channel>
    </rss>"""

    wayback_json = json.dumps([
        ["urlkey", "timestamp", "original", "mimetype", "statuscode", "digest", "length"],
        ["no,nordicpost)/", "20261007073000", "https://nordicpost.no", "text/html", "200", "SHA1-NORDIC-ARCHIVE", "2048"]
    ]).encode("utf-8")

    datagov_json = json.dumps({
        "result": {
            "results": [
                {
                    "name": "noaa-baltic-bathymetric-grid-2026",
                    "title": "Baltic Subsea Bathymetric Survey Grid",
                    "notes": "Multibeam seabed depth contours.",
                    "organization": {"title": "NOAA Ocean Service"},
                    "metadata_modified": "2026-09-01T00:00:00Z",
                    "resources": [{"url": "https://data.noaa.gov/baltic.tif", "format": "GeoTIFF"}]
                }
            ]
        }
    }).encode("utf-8")

    bluesky_json = json.dumps({
        "posts": [
            {
                "uri": "at://did:plc:marineops/app.bsky.feed.post/100",
                "author": {"handle": "marinetracker.bsky.social"},
                "record": {
                    "text": "Cable repair vessel dispatched from Karlskrona to coordinates in Baltic Sea.",
                    "createdAt": "2026-10-07T11:00:00Z"
                }
            }
        ]
    }).encode("utf-8")

    # Wire up custom provider instances with mocked HTTP gets
    p_gn = GoogleNewsProvider()
    p_gn._http_get = MagicMock(return_value=gn_rss)

    p_gdelt = GDELTProvider()
    p_gdelt._http_get = MagicMock(return_value=gdelt_json)

    p_rss = GenericRSSProvider()
    p_rss._http_get = MagicMock(return_value=generic_rss)

    p_wb = WaybackProvider()
    p_wb._http_get = MagicMock(return_value=wayback_json)

    p_dgov = DataGovProvider()
    p_dgov._http_get = MagicMock(return_value=datagov_json)

    p_bsky = BlueskyProvider()
    p_bsky._http_get = MagicMock(return_value=bluesky_json)

    registry = CollectionProviderRegistry()
    registry.register(p_gn)
    registry.register(p_gdelt)
    registry.register(p_rss)
    registry.register(p_wb)
    registry.register(p_dgov)
    registry.register(p_bsky)

    # Step 4: Execute Collection Orchestrator
    orchestrator = CollectionOrchestrator(session=test_db, registry=registry)
    run_rec = orchestrator.run_job(job.id)

    # Step 5: Verify Collection Execution & Audit
    assert run_rec.status == "SUCCESS"
    assert run_rec.items_discovered > 0
    assert run_rec.items_new > 0
    assert run_rec.duration_seconds >= 0.0

    # Step 6: Verify Database Ingestion: Document & DocumentAppearance
    docs = test_db.query(Document).all()
    appearances = test_db.query(DocumentAppearance).all()
    assert len(docs) >= 5, "Should have created canonical Documents"
    assert len(appearances) >= len(docs), "Appearances must be >= Documents"

    # Verify that raw collection items did NOT automatically become validated evidence
    assert test_db.query(Evidence).count() == 0

    # Step 7: Analyst Promotes Relevant Document to Evidence
    cable_doc = next(d for d in docs if "Subsea Cable" in (d.title or ""))
    evidence_item = create_evidence_item(
        session=test_db,
        document_id=cable_doc.id,
        excerpt=cable_doc.text[:120],
        analyst_notes="Critical initial report of Baltic undersea link disruption.",
        investigation_id=investigation.id,
    )
    test_db.commit()

    assert evidence_item.evidence_id.startswith("EVID-")
    assert evidence_item.investigation_id == investigation.id

    # Verify Provenance
    prov = get_evidence_provenance(test_db, evidence_item.evidence_id)
    assert prov is not None
    assert prov["evidence_id"] == evidence_item.evidence_id
    assert prov["document_id"] == cable_doc.id
    assert prov["content_hash_sha256"] == cable_doc.content_hash

    # Step 8: Propagation Analysis Compatibility
    doc_dicts = [
        {"id": d.id, "platform": d.platform, "published_at": d.publication_timestamp, "text": d.text}
        for d in docs
    ]
    prop_res = analyze_cross_platform_propagation(doc_dicts)
    assert "platform_sequence" in prop_res
    assert len(prop_res["platform_sequence"]) >= 2

    # Step 9: Narrative Analysis Compatibility
    narrative = Narrative(
        name="Baltic Subsea Cable Disruption",
        description="Public reporting tracking infrastructure incident in the Baltic.",
    )
    test_db.add(narrative)
    test_db.flush()

    assoc = NarrativeDocument(
        narrative_id=narrative.id,
        document_id=cable_doc.id,
        similarity_score=0.95,
    )
    test_db.add(assoc)
    test_db.commit()
    assert len(narrative.document_associations) == 1

    # Step 10: AI Analytical Context Compatibility
    context_builder = AnalyticalContextBuilder(session=test_db)
    context = context_builder.build_context(
        query="What is the observed reporting sequence for the Baltic cable incident?",
        investigation_id=investigation.id,
    )
    assert context is not None
    assert "candidate_evidence_tokens" in context
    assert evidence_item.evidence_id in context["candidate_evidence_tokens"]
    assert context["investigation_id"] == investigation.id
