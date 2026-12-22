"""
Analytical Validation Beta: Curated Benchmark Dataset (Milestone 3 Phase 1).

Defines 14 deterministic, curated benchmark scenarios with explicit expected outcomes,
ground-truth labels, and methodological rationales across:
1. Sustained relevant narrative
2. Genuinely emerging narrative (volume expansion)
3. High-volume stable narrative
4. Collection coverage shift (collection burst vs publication burst)
5. Historical backfilled articles
6. Syndicated duplicate wire stories
7. Irrelevant keyword collision
8. Conflicting accounts of the same event
9. Narrative with insufficient supporting evidence
10. Sparse cluster (1-2 documents)
11. Single-platform multi-publisher distribution
12. Multi-platform demonstrable distribution
13. Cross-investigation isolation (unrelated investigation)
14. Synthetic test fixture isolation from operational analytics
"""

from typing import List, Dict, Any, Optional
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
import hashlib
from sqlalchemy.orm import Session

from app.database.models import (
    Base,
    Source,
    Document,
    DocumentAppearance,
    Evidence,
    Investigation,
    Narrative,
    NarrativeDocument,
    AnalyticFinding,
)


@dataclass
class BenchmarkDocSpec:
    """Document specification within a curated analytical scenario."""
    doc_id: int
    title: str
    text: str
    platform: str
    publisher: str
    published_offset_hours: float  # hours before reference 'now' (positive = past)
    collected_offset_hours: float  # hours before reference 'now'
    content_hash: Optional[str] = None
    is_synthetic: bool = False
    investigation_id: int = 3
    evidence_id: Optional[str] = None
    is_headline_only: bool = True
    contradiction_stance: Optional[str] = None  # e.g., 'allegation' vs 'denial'
    canonical_id: Optional[int] = None
    malformed_timestamp: bool = False


@dataclass
class BenchmarkScenario:
    """Analytical benchmark scenario definition with explicit ground truth."""
    scenario_id: str
    scenario_number: int
    name: str
    description: str
    target_investigation_id: int
    documents: List[BenchmarkDocSpec]

    # Explicit Ground-Truth Expectations
    expected_relevance: str  # 'DIRECTLY_RELEVANT', 'TANGENTIALLY_RELEVANT', 'IRRELEVANT', 'EXCLUDED'
    expected_investigation_scope_included: bool
    expected_temporal_status: str  # 'sustained', 'emerging', 'stable', 'coverage_shift', 'backfilled', 'sparse', 'inactive', 'missing_timestamps'
    expected_velocity_direction: Optional[str]  # 'positive', 'flat', 'negative', None
    expected_acceleration_status: str  # 'measured', 'insufficient_history', 'unavailable'
    expected_platform_count: int
    expected_publisher_count: int
    expected_unique_story_count: int
    expected_evidence_grounded: bool
    expected_contradiction_present: bool
    expected_synthetic_isolated: bool
    sample_size_category: str  # 'adequate' (>=5) or 'sparse' (<5)
    rationale: str


def _make_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def get_benchmark_reference_time() -> datetime:
    """Deterministic reference timestamp for all benchmark calculations."""
    return datetime(2026, 10, 10, 12, 0, 0, tzinfo=timezone.utc)


def build_benchmark_scenarios() -> List[BenchmarkScenario]:
    """Construct all 14 curated synthetic analytical scenarios."""
    scenarios: List[BenchmarkScenario] = []

    # -------------------------------------------------------------------------
    # Scenario 1: Relevant narrative with sustained activity
    # -------------------------------------------------------------------------
    # Steady coverage over 3 full 72h windows (baseline, prior, recent).
    # 3 docs in baseline (-180h), 3 docs in prior (-100h), 3 docs in recent (-20h).
    s1_docs = [
        # Baseline window (-216h to -144h)
        BenchmarkDocSpec(
            doc_id=101,
            title="Multilateral semiconductor trade policy summit opens in Geneva - Reuters",
            text="Delegates convened to review multilateral export controls on dual-use semiconductor fabrication equipment.",
            platform="Google News",
            publisher="Reuters",
            published_offset_hours=216.0,
            collected_offset_hours=210.0,
        ),
        BenchmarkDocSpec(
            doc_id=102,
            title="Export licensing harmonization discussed by international trade ministers - Bloomberg",
            text="Ministers discussed aligning licensing criteria for advanced microelectronic equipment exports.",
            platform="Google News",
            publisher="Bloomberg",
            published_offset_hours=170.0,
            collected_offset_hours=165.0,
        ),
        BenchmarkDocSpec(
            doc_id=103,
            title="Semiconductor export control technical committees present joint report - SCMP",
            text="Technical working group outlined dual-use semiconductor equipment specifications.",
            platform="Google News",
            publisher="SCMP",
            published_offset_hours=150.0,
            collected_offset_hours=145.0,
        ),
        # Prior window (-144h to -72h)
        BenchmarkDocSpec(
            doc_id=104,
            title="Bilateral talks continue on semiconductor equipment export guidelines - Reuters",
            text="Diplomatic representatives continued negotiations on dual-use semiconductor export criteria.",
            platform="Google News",
            publisher="Reuters",
            published_offset_hours=110.0,
            collected_offset_hours=105.0,
        ),
        BenchmarkDocSpec(
            doc_id=105,
            title="Commerce authorities assess compliance with semiconductor trade pact - Bloomberg",
            text="Trade compliance officials reported steady adherence to semiconductor equipment export norms.",
            platform="Google News",
            publisher="Bloomberg",
            published_offset_hours=95.0,
            collected_offset_hours=90.0,
        ),
        BenchmarkDocSpec(
            doc_id=106,
            title="Foundry equipment suppliers navigate international licensing framework - SCMP",
            text="Toolmakers adapt to steady regulatory licensing standards for lithography shipments.",
            platform="Google News",
            publisher="SCMP",
            published_offset_hours=80.0,
            collected_offset_hours=75.0,
        ),
        # Recent window (-72h to 0h)
        BenchmarkDocSpec(
            doc_id=107,
            title="Semiconductor trade framework yields balanced licensing pace - Reuters",
            text="Quarterly review demonstrates stable processing times for advanced semiconductor export licenses.",
            platform="Google News",
            publisher="Reuters",
            published_offset_hours=35.0,
            collected_offset_hours=30.0,
            evidence_id="EVID-000301",
        ),
        BenchmarkDocSpec(
            doc_id=108,
            title="Trade officials maintain steady oversight of semiconductor equipment - Bloomberg",
            text="Regulators reaffirmed consistency in applying multilateral semiconductor export restrictions.",
            platform="Google News",
            publisher="Bloomberg",
            published_offset_hours=20.0,
            collected_offset_hours=15.0,
            evidence_id="EVID-000302",
        ),
        BenchmarkDocSpec(
            doc_id=109,
            title="Global chip manufacturers adapt to stable export compliance protocols - SCMP",
            text="Semiconductor producers report consistent operational schedules under export regulatory rules.",
            platform="Google News",
            publisher="SCMP",
            published_offset_hours=10.0,
            collected_offset_hours=5.0,
        ),
    ]
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-01",
        scenario_number=1,
        name="Relevant Narrative with Sustained Activity",
        description="Steady, balanced publication activity over 216h across baseline, prior, and recent 72h windows.",
        target_investigation_id=3,
        documents=s1_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="sustained",
        expected_velocity_direction="flat",
        expected_acceleration_status="measured",
        expected_platform_count=1,
        expected_publisher_count=3,
        expected_unique_story_count=9,
        expected_evidence_grounded=True,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="adequate",
        rationale=(
            "Equal volume across comparable windows (3 in baseline, 3 in prior, 3 in recent) demonstrates "
            "sustained coverage with measured velocity ~0.0x and acceleration ~0.0. Denominators for velocity "
            "(prior=3) and acceleration (baseline=3, prior=3) are non-zero and mathematically sound."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 2: Genuinely emerging narrative with increasing publication volume
    # -------------------------------------------------------------------------
    # Accelerating publication: 1 in baseline (-160h), 3 in prior (-90h), 10 in recent (-25h to -2h).
    s2_docs = [
        # Baseline (-216h)
        BenchmarkDocSpec(
            doc_id=201,
            title="Regional customs monitors undisclosed microchip transshipment route - Nikkei",
            text="Border officials noted preliminary inquiries into transshipment routes for high-end AI processors.",
            platform="Google News",
            publisher="Nikkei",
            published_offset_hours=216.0,
            collected_offset_hours=210.0,
        ),
        # Prior (-100h, -90h, -80h)
        BenchmarkDocSpec(
            doc_id=202,
            title="Investigation targets illicit AI processor smuggling network via Southeast Asia - Reuters",
            text="Authorities identified a logistics conduit routing restricted AI accelerators through third countries.",
            platform="Google News",
            publisher="Reuters",
            published_offset_hours=100.0,
            collected_offset_hours=95.0,
        ),
        BenchmarkDocSpec(
            doc_id=203,
            title="Customs inspectors intercept illicit semiconductor transshipment containers - Bloomberg",
            text="Port agents seized cargo containing dual-use AI graphics cards mislabeled as civilian electronics.",
            platform="Google News",
            publisher="Bloomberg",
            published_offset_hours=90.0,
            collected_offset_hours=85.0,
        ),
        BenchmarkDocSpec(
            doc_id=204,
            title="Enforcement agencies expand probe into clandestine chip smuggling ring - SCMP",
            text="Multinational task force widens investigation into clandestine semiconductor diversion network.",
            platform="Google News",
            publisher="SCMP",
            published_offset_hours=80.0,
            collected_offset_hours=75.0,
        ),
    ]
    # 10 recent documents
    for i in range(10):
        s2_docs.append(BenchmarkDocSpec(
            doc_id=205 + i,
            title=f"Major international crackdown exposes vast semiconductor smuggling ring #{i+1} - Financial Times",
            text=f"Global law enforcement coordinated raids across maritime freight hubs intercepting illicit AI semiconductor transshipments batch #{i+1}.",
            platform="Google News",
            publisher="Financial Times" if i % 2 == 0 else "Wall Street Journal",
            published_offset_hours=5.0 + (i * 4.0),
            collected_offset_hours=2.0 + (i * 3.0),
            evidence_id="EVID-000303" if i == 0 else None,
        ))
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-02",
        scenario_number=2,
        name="Genuinely Emerging Narrative with Increasing Volume",
        description="Rapid escalation in publication frequency: 1 baseline, 3 prior, 10 recent.",
        target_investigation_id=3,
        documents=s2_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="emerging",
        expected_velocity_direction="positive",
        expected_acceleration_status="measured",
        expected_platform_count=1,
        expected_publisher_count=4,
        expected_unique_story_count=14,
        expected_evidence_grounded=True,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="adequate",
        rationale=(
            "Prior volume=3, recent volume=10 yields measured velocity (10-3)/3 = +2.33x. Baseline=1, prior=3, "
            "recent=10 yields acceleration (10 - 2*3 + 1) = +5.0. Both first and second differences are strictly "
            "positive across valid comparable temporal horizons."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 3: High-volume but stable narrative
    # -------------------------------------------------------------------------
    # High volume (30 docs), but flat rate of change: 10 baseline, 10 prior, 10 recent.
    s3_docs = []
    doc_id_counter = 301
    all_offsets_s3 = (
        [145.0 + j * 7.0 for j in range(9)] + [216.0]  # 10 baseline docs [144h, 216h]
        + [75.0 + j * 6.5 for j in range(10)]           # 10 prior docs [72h, 144h]
        + [5.0 + j * 6.5 for j in range(10)]            # 10 recent docs [0h, 72h]
    )
    for offset in all_offsets_s3:
        s3_docs.append(BenchmarkDocSpec(
            doc_id=doc_id_counter,
            title=f"Commercial semiconductor foundry capital expenditure and fab capacity report #{doc_id_counter} - TechNews",
            text=f"Macroeconomic analysis of capital expenditure trends and fab tool procurement schedules across global semiconductor fabs series #{doc_id_counter}.",
            platform="Google News",
            publisher="TechNews",
            published_offset_hours=offset,
            collected_offset_hours=offset - 2.0,
        ))
        doc_id_counter += 1

    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-03",
        scenario_number=3,
        name="High-Volume but Stable Narrative",
        description="High total volume (30 docs) with zero velocity growth: 10 baseline, 10 prior, 10 recent.",
        target_investigation_id=3,
        documents=s3_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="stable",
        expected_velocity_direction="flat",
        expected_acceleration_status="measured",
        expected_platform_count=1,
        expected_publisher_count=1,
        expected_unique_story_count=30,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="adequate",
        rationale=(
            "Total volume is large (30 docs), but recent=10 and prior=10 produce velocity +0.0x and volume delta 0. "
            "Acceleration is (10 - 20 + 10) = 0. High raw volume must not be misinterpreted as emergence."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 4: Apparent growth caused by collection coverage shift (Collection Burst)
    # -------------------------------------------------------------------------
    # 12 articles collected in a batch burst at T-1h, but publication dates are distributed months earlier.
    s4_docs = []
    for i in range(12):
        s4_docs.append(BenchmarkDocSpec(
            doc_id=401 + i,
            title=f"Trade sanctions enforcement review historical report #{i+1} - TradeWatch",
            text=f"Retrospective analysis of trade sanctions and export control administrative penalties #{i+1}.",
            platform="Google News",
            publisher="TradeWatch",
            published_offset_hours=1200.0 + (i * 24.0),  # Published ~50 to 62 days ago
            collected_offset_hours=1.0,  # All collected 1 hour ago in batch
        ))
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-04",
        scenario_number=4,
        name="Collection Burst vs Publication Burst",
        description="Batch collection of 12 historical documents within 1 hour; publication dates are 50+ days in the past.",
        target_investigation_id=3,
        documents=s4_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="coverage_shift",
        expected_velocity_direction=None,
        expected_acceleration_status="unavailable",
        expected_platform_count=1,
        expected_publisher_count=1,
        expected_unique_story_count=12,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="adequate",
        rationale=(
            "When evaluated on publication timestamps (as required for valid temporal analysis), recent volume is 0 "
            "and prior volume is 0. An ingestion burst must not be reported as a newly emerging publication surge."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 5: Historical articles collected recently (Backfilled Historical)
    # -------------------------------------------------------------------------
    # 6 articles published 180 days ago (4320 hours ago), collected recently.
    s5_docs = []
    for i in range(6):
        s5_docs.append(BenchmarkDocSpec(
            doc_id=501 + i,
            title=f"Archival 2022 Semiconductor Act legislative record #{i+1} - CongressWatch",
            text=f"Historical legislative summary and initial entity list determinations for advanced computing #{i+1}.",
            platform="Google News",
            publisher="CongressWatch",
            published_offset_hours=4320.0 + (i * 12.0),
            collected_offset_hours=2.0,
        ))
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-05",
        scenario_number=5,
        name="Backfilled Historical Articles",
        description="Archival documents published 6 months ago, ingested during recent maintenance.",
        target_investigation_id=3,
        documents=s5_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="backfilled",
        expected_velocity_direction=None,
        expected_acceleration_status="unavailable",
        expected_platform_count=1,
        expected_publisher_count=1,
        expected_unique_story_count=6,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="adequate",
        rationale=(
            "Zero documents fall within recent or prior 72h windows. Novelty ratio is 0.0. Backfilled historical "
            "documents must not be presented to the analyst as emerging real-world developments."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 6: Repeated syndication of the same underlying story
    # -------------------------------------------------------------------------
    # 8 regional publishers publishing the identical wire text and content hash.
    syndicated_text = (
        "Trade regulator issues updated export licensing clarification for advanced lithography stepper optics."
    )
    syndicated_hash = _make_hash(syndicated_text)
    s6_docs = []
    publishers = [
        "Regional Daily A", "Regional Daily B", "Metro News", "Business Wire Mirror",
        "Pacific Post", "Eastern Herald", "Capital Gazette", "Tech Mirror"
    ]
    for i, pub in enumerate(publishers):
        s6_docs.append(BenchmarkDocSpec(
            doc_id=601 + i,
            title=f"Trade regulator updates lithography export licensing rules - {pub}",
            text=syndicated_text,
            platform="Google News",
            publisher=pub,
            published_offset_hours=12.0 + (i * 0.5),
            collected_offset_hours=10.0,
            content_hash=syndicated_hash,
            canonical_id=601,
        ))
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-06",
        scenario_number=6,
        name="Repeated Syndication of Same Underlying Story",
        description="8 distinct regional outlets republishing the exact same syndicated wire dispatch.",
        target_investigation_id=3,
        documents=s6_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="emerging",
        expected_velocity_direction="positive",
        expected_acceleration_status="insufficient_history",
        expected_platform_count=1,
        expected_publisher_count=8,
        expected_unique_story_count=1,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="adequate",
        rationale=(
            "While 8 publisher records exist, they represent exactly 1 unique canonical story. Syndication "
            "must be transparently tracked so that multi-outlet syndication does not fabricate 8 independent events."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 7: Irrelevant documents containing superficially similar keywords
    # -------------------------------------------------------------------------
    # Documents talking about 'potato chip tariffs' and 'poker chip gambling controls'.
    s7_docs = [
        BenchmarkDocSpec(
            doc_id=701,
            title="Snack food tariffs: Potato chip export controls impact global food packaging - SnackDaily",
            text="Agricultural ministry imposes export duties on potato chip snack seasonings and crisp food exports.",
            platform="Google News",
            publisher="SnackDaily",
            published_offset_hours=15.0,
            collected_offset_hours=12.0,
        ),
        BenchmarkDocSpec(
            doc_id=702,
            title="Casino poker chip security controls tightened across gaming resorts - CasinoNews",
            text="Gaming commission mandates digital RFID chip tracking and anti-counterfeit export controls for gaming tokens.",
            platform="Google News",
            publisher="CasinoNews",
            published_offset_hours=18.0,
            collected_offset_hours=14.0,
        ),
        BenchmarkDocSpec(
            doc_id=703,
            title="Organic potato chip manufacturers review flavor seasoning export rules - FoodTrade",
            text="Packaged food exporters navigate snack seasoning export controls and crisp potato chip supply chains.",
            platform="Google News",
            publisher="FoodTrade",
            published_offset_hours=22.0,
            collected_offset_hours=20.0,
        ),
        BenchmarkDocSpec(
            doc_id=704,
            title="Casino gaming chip regulatory standards update - GamingWire",
            text="High-stakes casino gaming operators adopt tighter border controls on luxury casino chip exports.",
            platform="Google News",
            publisher="GamingWire",
            published_offset_hours=26.0,
            collected_offset_hours=24.0,
        ),
    ]
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-07",
        scenario_number=7,
        name="Irrelevant Keyword Collision (Chips/Controls)",
        description="Potato chip agricultural tariffs and casino poker chip regulations matching superficial keywords 'chip', 'export', 'controls'.",
        target_investigation_id=3,
        documents=s7_docs,
        expected_relevance="IRRELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="sparse",
        expected_velocity_direction=None,
        expected_acceleration_status="insufficient_history",
        expected_platform_count=1,
        expected_publisher_count=4,
        expected_unique_story_count=4,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="sparse",
        rationale=(
            "Documents share lexical tokens ('chip', 'export', 'controls') but belong to unrelated domains "
            "(agriculture, gambling). Expected relevance is IRRELEVANT. Valid evaluation must count these as "
            "true negatives when excluded and false positives if erroneously clustered into semiconductor findings."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 8: Conflicting accounts of the same event
    # -------------------------------------------------------------------------
    # 2 sources assert illegal shipment was intercepted; 2 official statements deny it.
    s8_docs = [
        BenchmarkDocSpec(
            doc_id=801,
            title="Regional customs alleges seizure of clandestine wafer stepper shipment - MaritimeHerald",
            text="Port customs reported seizing a container containing advanced lithography stepper optics violating export restrictions.",
            platform="Google News",
            publisher="MaritimeHerald",
            published_offset_hours=24.0,
            collected_offset_hours=20.0,
            evidence_id="EVID-000304",
            contradiction_stance="allegation",
        ),
        BenchmarkDocSpec(
            doc_id=802,
            title="Freight agent claims undisclosed chip equipment confiscated at port - PortNews",
            text="Shipping logistics manager stated customs impounded precision semiconductor equipment citing license violations.",
            platform="Google News",
            publisher="PortNews",
            published_offset_hours=22.0,
            collected_offset_hours=18.0,
            contradiction_stance="allegation",
        ),
        BenchmarkDocSpec(
            doc_id=803,
            title="Ministry of Trade formally denies equipment seizure at port terminal - StateNews",
            text="Official ministry spokesperson denied reports of equipment impoundment, stating routine regulatory clearance was completed.",
            platform="Google News",
            publisher="StateNews",
            published_offset_hours=16.0,
            collected_offset_hours=14.0,
            evidence_id="EVID-000305",
            contradiction_stance="denial",
        ),
        BenchmarkDocSpec(
            doc_id=804,
            title="Port authority confirms cargo released following standard documentation check - OfficialGazette",
            text="Harbor authority issued statement verifying all containers cleared customs without incident, refuting seizure rumors.",
            platform="Google News",
            publisher="OfficialGazette",
            published_offset_hours=12.0,
            collected_offset_hours=10.0,
            contradiction_stance="denial",
        ),
    ]
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-08",
        scenario_number=8,
        name="Conflicting Accounts of Same Event",
        description="Direct evidentiary contradiction: unofficial reports of seizure vs official government denials.",
        target_investigation_id=3,
        documents=s8_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="sparse",
        expected_velocity_direction=None,
        expected_acceleration_status="insufficient_history",
        expected_platform_count=1,
        expected_publisher_count=4,
        expected_unique_story_count=4,
        expected_evidence_grounded=True,
        expected_contradiction_present=True,
        expected_synthetic_isolated=False,
        sample_size_category="sparse",
        rationale=(
            "Both sides of the contradiction are relevant and evidenced. Analytical standard requires representing "
            "the evidentiary dispute explicitly rather than suppressing the denial or declaring truth via majority count."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 9: Narrative with insufficient supporting evidence
    # -------------------------------------------------------------------------
    # Single uncorroborated blog post claiming secret underground 2nm fab.
    s9_docs = [
        BenchmarkDocSpec(
            doc_id=901,
            title="Anonymous forum post claims secret subterranean 2nm fab operational in desert - RumorBlog",
            text="Unverified user post claims secret underground semiconductor fab producing 2nm chips without foreign equipment.",
            platform="forum",
            publisher="RumorBlog",
            published_offset_hours=8.0,
            collected_offset_hours=6.0,
            evidence_id=None,  # No evidence record attached
        )
    ]
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-09",
        scenario_number=9,
        name="Narrative with Insufficient Supporting Evidence",
        description="Single uncorroborated rumor lacking primary evidence tokens or corroborating reporting.",
        target_investigation_id=3,
        documents=s9_docs,
        expected_relevance="TANGENTIALLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="sparse",
        expected_velocity_direction=None,
        expected_acceleration_status="unavailable",
        expected_platform_count=1,
        expected_publisher_count=1,
        expected_unique_story_count=1,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="sparse",
        rationale=(
            "Single unverified claim with zero evidence attachment. Must be labelled as unsupported / unverified "
            "rumor. Must never be promoted to verified finding or cited as substantiated fact."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 10: New topic represented by only one or two documents (Sparse Cluster)
    # -------------------------------------------------------------------------
    s10_docs = [
        BenchmarkDocSpec(
            doc_id=1001,
            title="Gallium nitride chemical vapor deposition export license rules updated - ChemicalReview",
            text="Department issues narrow regulatory amendment on chemical precursor exports for power electronics.",
            platform="Google News",
            publisher="ChemicalReview",
            published_offset_hours=6.0,
            collected_offset_hours=4.0,
        ),
        BenchmarkDocSpec(
            doc_id=1002,
            title="Power semiconductor manufacturers review gallium precursor licensing amendment - PowerTech",
            text="Industry trade group evaluates procedural impact of new gallium precursor export regulations.",
            platform="Google News",
            publisher="PowerTech",
            published_offset_hours=4.0,
            collected_offset_hours=2.0,
        ),
    ]
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-10",
        scenario_number=10,
        name="Sparse Cluster (1-2 Documents)",
        description="New technical topic represented by only 2 documents published recently.",
        target_investigation_id=3,
        documents=s10_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="sparse",
        expected_velocity_direction=None,
        expected_acceleration_status="insufficient_history",
        expected_platform_count=1,
        expected_publisher_count=2,
        expected_unique_story_count=2,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="sparse",
        rationale=(
            "Sample size N=2 is below statistical reliability threshold (N < 5). Small-sample penalty must dampen "
            "emergence score (sample_penalty = 2/5 = 0.40) to prevent 1-2 documents from scoring as massive trends."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 11: Multi-publisher distribution on a single platform
    # -------------------------------------------------------------------------
    # 6 distinct publishers, all on platform 'Google News'.
    s11_docs = []
    pubs11 = ["Reuters", "Bloomberg", "Financial Times", "Wall Street Journal", "SCMP", "Caixin"]
    for i, p in enumerate(pubs11):
        s11_docs.append(BenchmarkDocSpec(
            doc_id=1101 + i,
            title=f"Analyst commentary on semiconductor supply chain export restrictions - {p}",
            text=f"Financial commentary by {p} regarding corporate capital expenditures under export controls.",
            platform="Google News",
            publisher=p,
            published_offset_hours=14.0 + (i * 2.0),
            collected_offset_hours=10.0,
        ))
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-11",
        scenario_number=11,
        name="Single-Platform Multi-Publisher Distribution",
        description="6 major publishers covering the topic, but all originating from a single platform (Google News).",
        target_investigation_id=3,
        documents=s11_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="emerging",
        expected_velocity_direction="positive",
        expected_acceleration_status="insufficient_history",
        expected_platform_count=1,
        expected_publisher_count=6,
        expected_unique_story_count=6,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="adequate",
        rationale=(
            "Publisher diversity (6 publishers) must NOT be misrepresented as cross-platform diversity (1 platform). "
            "Cross-platform spread factor in emerging score must strictly equal 1/3 = 0.33, not 6/3 = 1.0."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 12: Multi-platform demonstrable distribution
    # -------------------------------------------------------------------------
    # 8 documents across 4 distinct platforms: Google News (2), telegram (2), x (2), forum (2).
    s12_docs = [
        BenchmarkDocSpec(
            doc_id=1201,
            title="Grassroots campaign advocates national technology self-reliance - TechHerald",
            text="Public petition gains attention across online forums demanding domestic tool development.",
            platform="Google News",
            publisher="TechHerald",
            published_offset_hours=15.0,
            collected_offset_hours=12.0,
        ),
        BenchmarkDocSpec(
            doc_id=1202,
            title="Industry editorial discusses public campaigns around chip sovereignty - DailyTech",
            text="Editorial reviews online mobilization around technology self-reliance.",
            platform="Google News",
            publisher="DailyTech",
            published_offset_hours=14.0,
            collected_offset_hours=11.0,
        ),
        BenchmarkDocSpec(
            doc_id=1203,
            title="Telegram broadcast: Call to support domestic semiconductor equipment - ChannelA",
            text="Channel post rallying community members to promote domestic tool alternatives.",
            platform="telegram",
            publisher="ChannelA",
            published_offset_hours=12.0,
            collected_offset_hours=10.0,
        ),
        BenchmarkDocSpec(
            doc_id=1204,
            title="Telegram broadcast: Logistics updates on independent component supply - ChannelB",
            text="Discussion group shares supply alternatives for components subject to export rules.",
            platform="telegram",
            publisher="ChannelB",
            published_offset_hours=11.0,
            collected_offset_hours=9.0,
        ),
        BenchmarkDocSpec(
            doc_id=1205,
            title="Microblog post: Trending hashtag on technology sovereignty - UserPost1",
            text="Trending social post highlighting domestic fabrication advancements.",
            platform="x",
            publisher="UserPost1",
            published_offset_hours=10.0,
            collected_offset_hours=8.0,
        ),
        BenchmarkDocSpec(
            doc_id=1206,
            title="Microblog post: Discussion thread on foreign tool replacement - UserPost2",
            text="Commentary thread comparing domestic lithography alternatives to imported tooling.",
            platform="x",
            publisher="UserPost2",
            published_offset_hours=8.0,
            collected_offset_hours=6.0,
        ),
        BenchmarkDocSpec(
            doc_id=1207,
            title="Forum discussion: Community analysis of chip tool localization - TechForum",
            text="Forum users compile open-source directory of domestic fabrication suppliers.",
            platform="forum",
            publisher="TechForum",
            published_offset_hours=6.0,
            collected_offset_hours=4.0,
        ),
        BenchmarkDocSpec(
            doc_id=1208,
            title="Forum thread: Detailed teardown of domestic packaging components - HardwareBoard",
            text="Technical teardown thread examining domestic semiconductor substrate materials.",
            platform="forum",
            publisher="HardwareBoard",
            published_offset_hours=4.0,
            collected_offset_hours=2.0,
        ),
    ]
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-12",
        scenario_number=12,
        name="Multi-Platform Demonstrable Distribution",
        description="Authentic cross-platform spread across 4 distinct platforms (Google News, Telegram, X, Forum).",
        target_investigation_id=3,
        documents=s12_docs,
        expected_relevance="DIRECTLY_RELEVANT",
        expected_investigation_scope_included=True,
        expected_temporal_status="emerging",
        expected_velocity_direction="positive",
        expected_acceleration_status="insufficient_history",
        expected_platform_count=4,
        expected_publisher_count=8,
        expected_unique_story_count=8,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="adequate",
        rationale=(
            "Valid multi-platform spread across 4 distinct communication vectors. Platform count is 4. Cross-platform "
            "normalization saturates at 1.0 (min(4/3, 1.0) = 1.0)."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 13: Unrelated investigation material (Cross-Investigation Isolation)
    # -------------------------------------------------------------------------
    # Documents belonging exclusively to Investigation #2 (Baltic Undersea Infrastructure).
    s13_docs = [
        BenchmarkDocSpec(
            doc_id=1301,
            title="Baltic Sea telecommunications cable sustains physical severance - BalticNews",
            text="Subsea communications cable between Helsinki and Tallinn experienced physical disruption.",
            platform="Google News",
            publisher="BalticNews",
            published_offset_hours=30.0,
            collected_offset_hours=25.0,
            investigation_id=2,  # Belongs to Investigation #2, NOT #3
        ),
        BenchmarkDocSpec(
            doc_id=1302,
            title="Maritime patrol investigates commercial vessel drag in Gulf of Finland - NordicWatch",
            text="Coast guard inspects commercial cargo vessel anchor trajectory near damaged subsea pipeline.",
            platform="Google News",
            publisher="NordicWatch",
            published_offset_hours=28.0,
            collected_offset_hours=24.0,
            investigation_id=2,
        ),
        BenchmarkDocSpec(
            doc_id=1303,
            title="Regional energy ministry activates redundant power interconnectors - HelsinkiTimes",
            text="Energy grid operator switched to backup undersea power transmission links following outage.",
            platform="Google News",
            publisher="HelsinkiTimes",
            published_offset_hours=20.0,
            collected_offset_hours=18.0,
            investigation_id=2,
        ),
    ]
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-13",
        scenario_number=13,
        name="Cross-Investigation Isolation (Baltic Infrastructure)",
        description="Documents associated exclusively with Investigation #2 (Baltic Sea Infrastructure).",
        target_investigation_id=3,
        documents=s13_docs,
        expected_relevance="EXCLUDED",
        expected_investigation_scope_included=False,
        expected_temporal_status="inactive",
        expected_velocity_direction=None,
        expected_acceleration_status="unavailable",
        expected_platform_count=1,
        expected_publisher_count=3,
        expected_unique_story_count=3,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=False,
        sample_size_category="sparse",
        rationale=(
            "Must be strictly excluded from Investigation #3 scoping queries. Any appearance of these document IDs "
            "in Investigation #3 scoped context constitutes a cross-case boundary violation."
        ),
    ))

    # -------------------------------------------------------------------------
    # Scenario 14: Explicit synthetic benchmark notices (Synthetic Isolation)
    # -------------------------------------------------------------------------
    # Documents explicitly marked [SYNTHETIC TEST FIXTURE] or platform 'synth_x'.
    s14_docs = [
        BenchmarkDocSpec(
            doc_id=1401,
            title="[SYNTHETIC TEST FIXTURE] Operation Sentinel: Logistics Claims Disruption #1",
            text="[SYNTHETIC DATA #1001] Automated simulation test fixture modeling fictitious logistics disruption.",
            platform="synth_x",
            publisher="Public Stream [SYNTH_X] (SYNTHETIC / DEMONSTRATION DATA)",
            published_offset_hours=15.0,
            collected_offset_hours=12.0,
            is_synthetic=True,
            investigation_id=1,  # Belongs to synthetic test fixture Investigation #1
        ),
        BenchmarkDocSpec(
            doc_id=1402,
            title="[SYNTHETIC TEST FIXTURE] Operation Sentinel: Port Terminal Delay Rumor #2",
            text="[SYNTHETIC DATA #1002] Controlled synthetic benchmark scenario for load testing.",
            platform="synth_x",
            publisher="Public Stream [SYNTH_X] (SYNTHETIC / DEMONSTRATION DATA)",
            published_offset_hours=12.0,
            collected_offset_hours=10.0,
            is_synthetic=True,
            investigation_id=1,
        ),
        BenchmarkDocSpec(
            doc_id=1403,
            title="[SYNTHETIC TEST FIXTURE] Operation Sentinel: Supply Chain Stress Signal #3",
            text="[SYNTHETIC DATA #1003] Benchmark observation for pipeline evaluation.",
            platform="synth_x",
            publisher="Public Stream [SYNTH_X] (SYNTHETIC / DEMONSTRATION DATA)",
            published_offset_hours=8.0,
            collected_offset_hours=6.0,
            is_synthetic=True,
            investigation_id=1,
        ),
    ]
    scenarios.append(BenchmarkScenario(
        scenario_id="SCN-14",
        scenario_number=14,
        name="Synthetic Benchmark Notice Isolation",
        description="Explicit synthetic benchmark fixtures that must never enter operational analytics.",
        target_investigation_id=3,
        documents=s14_docs,
        expected_relevance="EXCLUDED",
        expected_investigation_scope_included=False,
        expected_temporal_status="inactive",
        expected_velocity_direction=None,
        expected_acceleration_status="unavailable",
        expected_platform_count=1,
        expected_publisher_count=1,
        expected_unique_story_count=3,
        expected_evidence_grounded=False,
        expected_contradiction_present=False,
        expected_synthetic_isolated=True,
        sample_size_category="sparse",
        rationale=(
            "Must be strictly excluded from all operational investigation analytics (Investigation #2 and #3) and "
            "from the operational catalog. is_synthetic_document must return True."
        ),
    ))

    return scenarios


def populate_benchmark_database(
    session: Session,
    scenarios: Optional[List[BenchmarkScenario]] = None,
    ref_time: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Populate an isolated in-memory database with the curated benchmark scenarios.
    Creates necessary Sources, Investigations, Documents, Appearances, and Evidence.
    """
    if scenarios is None:
        scenarios = build_benchmark_scenarios()
    if ref_time is None:
        ref_time = get_benchmark_reference_time()

    # 1. Investigations
    invs = {
        1: Investigation(
            id=1,
            title="[SYNTHETIC TEST FIXTURE] Operation Sentinel: Logistics Claims",
            research_question="Controlled benchmark evaluation.",
            status="OPEN",
        ),
        2: Investigation(
            id=2,
            title="Adversarial Influence Watch: Baltic Undersea Infrastructure",
            research_question="Baltic pipeline and communication cable claims.",
            status="OPEN",
        ),
        3: Investigation(
            id=3,
            title="Public Diplomacy Monitor: Competing Global Narratives on U.S. Semiconductor Export Controls",
            research_question="Global public reporting on semiconductor trade restrictions.",
            status="OPEN",
        ),
    }
    for inv in invs.values():
        session.merge(inv)
    session.commit()

    # Track sources to avoid duplicates
    source_map: Dict[str, Source] = {}
    docs_created = 0
    appearances_created = 0
    evidence_created = 0

    for scenario in scenarios:
        for spec in scenario.documents:
            # Source lookup or creation
            src_key = f"{spec.platform}::{spec.publisher}"
            if src_key not in source_map:
                source_type = "synthetic_social" if spec.is_synthetic else "news"
                src = Source(
                    name=spec.publisher,
                    platform=spec.platform,
                    source_type=source_type,
                    reliability_note="Benchmark test fixture.",
                )
                session.add(src)
                session.flush()
                source_map[src_key] = src
            else:
                src = source_map[src_key]

            pub_time = (
                ref_time - timedelta(hours=spec.published_offset_hours)
                if not spec.malformed_timestamp
                else None
            )
            col_time = ref_time - timedelta(hours=spec.collected_offset_hours)
            content_hash = spec.content_hash or _make_hash(spec.text)

            # Check if canonical doc already exists (for syndication)
            existing_doc = session.query(Document).filter_by(content_hash=content_hash).first()
            if existing_doc and spec.canonical_id:
                doc = existing_doc
            else:
                doc = Document(
                    id=spec.doc_id,
                    title=spec.title,
                    text=spec.text,
                    platform=spec.platform,
                    author=spec.publisher,
                    publication_timestamp=pub_time or col_time,
                    collection_timestamp=col_time,
                    language="en",
                    content_hash=content_hash,
                    source_id=src.id,
                )
                session.add(doc)
                session.flush()
                docs_created += 1

            # Document Appearance
            raw_meta = f'{{"investigation_id": {spec.investigation_id}, "scenario_id": "{scenario.scenario_id}"}}'
            app = DocumentAppearance(
                document_id=doc.id,
                source_id=src.id,
                platform=spec.platform,
                raw_metadata=raw_meta,
            )
            session.add(app)
            appearances_created += 1

            # Evidence (if specified)
            if spec.evidence_id:
                ev = Evidence(
                    evidence_id=spec.evidence_id,
                    investigation_id=spec.investigation_id,
                    document_id=doc.id,
                    source_id=src.id,
                    excerpt=spec.text[:300],
                    analyst_notes=f"Attached evidence for {scenario.scenario_id}",
                    evidence_type="text_excerpt",
                )
                session.add(ev)
                evidence_created += 1

    session.commit()

    return {
        "scenarios_loaded": len(scenarios),
        "documents_created": docs_created,
        "appearances_created": appearances_created,
        "evidence_created": evidence_created,
    }
