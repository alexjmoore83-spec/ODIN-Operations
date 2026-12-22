"""
Synthetic Data Generator & Seeder for ODIN Operations.
Generates 10,000+ realistic synthetic posts across 5 narratives, 6 platforms,
hundreds of accounts, spanning 30 days with coordinated clusters, cross-platform propagation,
and organic background chatter.
Clearly marked: SYNTHETIC / DEMONSTRATION DATA
"""

import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
import random
import hashlib

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import compute_sha256
from app.core.production_guard import enforce_production_guard
from app.database.session import init_db, SessionLocal
from app.database.models import (
    Source,
    Document,
    Entity,
    EntityMention,
    Narrative,
    NarrativeDocument,
    Relationship,
    Investigation,
    Evidence,
    AnalyticFinding,
)
from app.evidence.retrieval import get_vector_index

logger = get_logger("scripts.seed_demo_data")

random.seed(42)

PLATFORMS = [
    "synth_x",
    "synth_telegram",
    "synth_bluesky",
    "synth_mastodon",
    "synth_forum",
    "synth_news_rss",
]

# 5 Core Narratives Specification
NARRATIVES_SPEC = [
    {
        "name": "Narrative A: Critical Port Logistics Breakdown",
        "description": "Claims asserting systemic failure and intentional paralysis at major container transshipment ports.",
        "keywords": ["port", "logistics", "container backlog", "dock strike", "harbor authority", "supply chain"],
        "origin_day": 1,
        "growth_day": 7,
        "peak_day": 14,
        "decline_day": 24,
        "primary_platforms": ["synth_forum", "synth_telegram", "synth_x"],
        "base_templates": [
            "Reports from Rotterdam dock terminal indicate severe container backlog halting outbound logistics #PortCrisis https://transshipment.synth/alert",
            "Freight handlers confirm cargo processing delays exceeding 96 hours across major European maritime terminals.",
            "Official port authority statement: rumors of total supply chain paralysis are unsubstantiated and false.",
            "Satellite tracking shows over 45 cargo vessels queued off harbor entrance awaiting customs processing.",
            "Logistics dispatch confirms system outage at dock cranes; operations operating at 30% normal throughput.",
        ],
    },
    {
        "name": "Narrative B: Subsea Telecommunications Cable Interruption",
        "description": "Claims attributing regional communication anomalies to coordinated physical cable cutting in international waters.",
        "keywords": ["subsea cable", "fiber optic", "Baltic Sea", "telecom blackout", "telemetry", "anchor dragging"],
        "origin_day": 4,
        "growth_day": 10,
        "peak_day": 18,
        "decline_day": 26,
        "primary_platforms": ["synth_telegram", "synth_bluesky", "synth_x", "synth_news_rss"],
        "base_templates": [
            "Maritime telecom operators report dual subsea fiber optic cables severed in Baltic Sea corridor #CableBreach",
            "Telemetry indicators show 80 Gbps traffic drop across undersea link between Nordic and Central European hubs.",
            "Naval patrol dispatch sent to investigate commercial vessel observed lingering over subsea cable route.",
            "Telecom regulatory agency declares: cable disruption caused by accidental commercial fishing gear, not sabotage.",
            "Internet latency spikes reported by network monitoring nodes following subsea infrastructure telemetry loss.",
        ],
    },
    {
        "name": "Narrative C: Regional Energy Grid Satellite Anomaly",
        "description": "Allegations of telemetry interference and SCADA frequency desynchronization affecting electrical substations.",
        "keywords": ["satellite telemetry", "power grid", "SCADA", "substation", "frequency anomaly", "blackout warning"],
        "origin_day": 8,
        "growth_day": 15,
        "peak_day": 21,
        "decline_day": 28,
        "primary_platforms": ["synth_forum", "synth_telegram", "synth_mastodon"],
        "base_templates": [
            "Telemetry reports claim high-frequency RF interference targeting electrical distribution grid substations #GridSecurity",
            "Utility operators report SCADA synchronization glitches coinciding with low-Earth orbit satellite pass.",
            "Energy ministry briefing: Grid operations remain 100% stable; claims of coordinated disruption are fabricated.",
            "Independent power analysts note automated safety tripwires engaged at two regional transformer stations.",
            "Frequency sensors register transient 0.2 Hz fluctuation before automated stabilization kicked in.",
        ],
    },
    {
        "name": "Narrative D: Maritime Chokepoint & Canal Transit Diversion",
        "description": "Claims of imminent closure and prohibitive war-risk insurance surcharges along critical global shipping canals.",
        "keywords": ["Suez Canal", "Strait of Hormuz", "maritime insurance", "freight surcharge", "shipping diversion"],
        "origin_day": 12,
        "growth_day": 18,
        "peak_day": 24,
        "decline_day": 29,
        "primary_platforms": ["synth_news_rss", "synth_x", "synth_bluesky"],
        "base_templates": [
            "Maritime underwriters announce 300% surge in war-risk insurance premiums for vessels transiting strategic chokepoint #MaritimeTrade",
            "Shipping conglomerates initiate contingency route diversions around Cape of Good Hope, adding 12 days transit.",
            "Port logistics bureau confirms canal transit remains fully open and operational under standard security protocols.",
            "Bulk carrier freight rates jump to 18-month high as global trade vessels divert from narrow maritime passages.",
            "Maritime advisory: Commercial merchant vessels cautioned to maintain heightened watch near coastal waters.",
        ],
    },
    {
        "name": "Narrative E: Synthetic Financial Clearing & Settlement Delay",
        "description": "Rumors of cross-border liquidity freezes and central clearing house transaction backlogs.",
        "keywords": ["currency clearing", "liquidity freeze", "settlement delay", "central bank", "trade credit"],
        "origin_day": 16,
        "growth_day": 22,
        "peak_day": 26,
        "decline_day": 30,
        "primary_platforms": ["synth_forum", "synth_mastodon", "synth_telegram"],
        "base_templates": [
            "Traders report unexpected settlement delays on multi-currency clearing platforms #LiquidityAlert https://clearing.synth/report",
            "Banking consortium issues technical note citing routine software maintenance for delayed transaction confirmations.",
            "Financial market analysts dismiss liquidity freeze rumors: central bank liquidity windows operating normally.",
            "Commercial banks report temporary backlog in cross-border trade letters of credit reconciliation.",
            "Forex desk notes overnight borrowing rate volatility in response to unverified clearing freeze claims.",
        ],
    },
]

ORGANIC_TEMPLATES = [
    "Weather forecast predicts heavy coastal gales affecting regional maritime transit over the weekend.",
    "Municipal transit authority completes annual maintenance of light rail infrastructure ahead of schedule.",
    "Academic research paper published on quantum sensor calibration for deep-sea acoustic monitoring.",
    "Open-source software release v4.2 introduces enhanced memory profiling tools for local data scientists.",
    "Agricultural commodity market summary: grain export volumes match quarterly seasonal averages.",
    "Tech conference in Berlin announces keynote speakers on artificial intelligence and signal processing.",
    "Standard flight route adjustments enacted due to upper atmospheric jet stream shifts.",
    "Commercial satellite imaging firm launches new high-resolution optical constellation into sun-synchronous orbit.",
    "Local civil engineering teams begin construction on modern dry-dock repair basin.",
    "Renewable energy report shows offshore wind generation achieved record quarterly efficiency.",
]


class SeedRefusedError(RuntimeError):
    """Raised when seeding would destroy existing (potentially real) analytical data."""


def _count_nonsynthetic_records(session) -> dict:
    """Count documents/investigations that are NOT synthetic fixtures and would be destroyed by a reset."""
    from app.investigations.scoping import is_synthetic_investigation

    nonsynthetic_docs = (
        session.query(Document)
        .outerjoin(Source, Document.source_id == Source.id)
        .filter(
            ~Document.platform.like("synth_%"),
            ~Document.platform.like("fixture_%"),
        )
        .count()
    )
    nonsynthetic_invs = sum(
        1 for inv in session.query(Investigation).all() if not is_synthetic_investigation(inv)
    )
    return {"documents": nonsynthetic_docs, "investigations": nonsynthetic_invs}


def generate_synthetic_dataset(
    total_documents: int = 10500,
    allow_reset: bool = False,
    allow_destroy_nonsynthetic: bool = False,
) -> None:
    """
    Generate and ingest the full synthetic demonstration dataset.

    SAFETY: seeding replaces the analytical tables (documents, sources, investigations,
    evidence, findings, narratives, entities). It therefore refuses to run against a
    database that already contains records unless ``allow_reset`` is set, and refuses to
    destroy non-synthetic (e.g. publicly collected) records unless
    ``allow_destroy_nonsynthetic`` is also set.
    """
    enforce_production_guard("scripts/seed_demo_data.py")
    random.seed(42)  # deterministic corpus on every invocation, not only on first import
    logger.info(f"Initializing database and seeding {total_documents} synthetic documents...")
    init_db()
    session = SessionLocal()

    existing_docs = session.query(Document).count()
    existing_invs = session.query(Investigation).count()
    if existing_docs or existing_invs:
        if not allow_reset:
            session.close()
            raise SeedRefusedError(
                f"Target database already contains {existing_docs} documents and {existing_invs} investigations. "
                "Re-run with --reset to replace them with synthetic data (back up the database first)."
            )
        real = _count_nonsynthetic_records(session)
        if (real["documents"] or real["investigations"]) and not allow_destroy_nonsynthetic:
            session.close()
            raise SeedRefusedError(
                f"Refusing to reset: the database contains {real['documents']} non-synthetic documents and "
                f"{real['investigations']} non-synthetic investigations that would be permanently deleted. "
                "Point DATABASE_URL at a disposable database instead."
            )

    # Clear existing synthetic demo data if any
    try:
        session.query(AnalyticFinding).delete()
        session.query(Evidence).delete()
        session.query(Investigation).delete()
        session.query(Relationship).delete()
        session.query(EntityMention).delete()
        session.query(Entity).delete()
        session.query(NarrativeDocument).delete()
        session.query(Narrative).delete()
        session.query(Document).delete()
        session.query(Source).delete()
        session.commit()
    except Exception as e:
        session.rollback()
        logger.warning(f"Cleanup error (ignorable on fresh db): {e}")

    # Create Platform Sources
    sources_map = {}
    for plat in PLATFORMS:
        src = Source(
            name=f"Public Stream [{plat.upper()}] (SYNTHETIC / DEMONSTRATION DATA)",
            platform=plat,
            source_type="synthetic_social",
            reliability_note="Controlled synthetic simulation dataset for demonstration purposes.",
        )
        session.add(src)
        session.flush()
        sources_map[plat] = src

    # Create Accounts (400 accounts)
    accounts = [f"synth_actor_{i:03d}" for i in range(1, 401)]
    # Coordinated puppet cluster
    puppet_cluster = [f"coord_actor_{i:02d}" for i in range(1, 11)]

    # Create Narrative DB records
    narrative_objs = []
    for spec in NARRATIVES_SPEC:
        n_obj = Narrative(
            name=f"{spec['name']} (SYNTHETIC)",
            description=f"{spec['description']} [SYNTHETIC / DEMONSTRATION DATA]",
            status="ACTIVE",
            confidence=0.88,
        )
        session.add(n_obj)
        session.flush()
        narrative_objs.append((spec, n_obj))

    now = datetime.now(timezone.utc)
    base_start_date = now - timedelta(days=30)

    docs_to_insert = []
    doc_narrative_links = []
    entities_to_create = {}

    def get_or_register_entity(ename: str, etype: str):
        key = (ename.lower(), etype)
        if key not in entities_to_create:
            ent = Entity(entity_type=etype, canonical_name=ename)
            entities_to_create[key] = ent
        return entities_to_create[key]

    # Pre-register common entities
    for loc in ["Rotterdam", "Hamburg", "Baltic Sea", "Suez Canal", "Berlin", "Geneva"]:
        get_or_register_entity(loc, "GPE")
    for org in ["Maritime Safety Bureau", "Port Authority", "Energy Commission", "Central Bank"]:
        get_or_register_entity(org, "ORG")

    # 1. Generate Narrative-Specific Documents (~6,500 docs across 5 narratives)
    docs_per_narrative = (total_documents - 4000) // 5

    logger.info("Generating narrative clusters with realistic lifecycle distributions...")

    doc_counter = 1
    for spec, n_obj in narrative_objs:
        orig_day = spec["origin_day"]
        growth_day = spec["growth_day"]
        peak_day = spec["peak_day"]
        decline_day = spec["decline_day"]
        templates = spec["base_templates"]

        for i in range(docs_per_narrative):
            # Select day based on bell-curve-like lifecycle centered around peak_day
            day_offset = int(random.gauss(peak_day, 4.0))
            day_offset = max(orig_day, min(30, day_offset))

            # Progression of platform adoption
            if day_offset <= growth_day:
                plat = spec["primary_platforms"][0]
            elif day_offset <= peak_day:
                plat = random.choice(spec["primary_platforms"][:2])
            else:
                plat = random.choice(spec["primary_platforms"])

            source_obj = sources_map[plat]
            author = random.choice(accounts)

            # Minute/second randomization within the selected day
            pub_ts = base_start_date + timedelta(
                days=day_offset,
                hours=random.randint(0, 23),
                minutes=random.randint(0, 59),
                seconds=random.randint(0, 59),
            )

            # Narrative mutation / template variation
            base_text = random.choice(templates)
            # Add occasional mutations or citations
            mutations = [
                f"{base_text} [SYNTHETIC DATA]",
                f"Update: {base_text} Details developing.",
                f"Regarding situation: {base_text}",
                f"{base_text} #OpenSourceMonitoring",
                f"Analyst note: {base_text}",
            ]
            doc_text = random.choice(mutations)
            content_hash = compute_sha256(f"{doc_text}_{doc_counter}_{pub_ts.isoformat()}")

            doc = Document(
                source_id=source_obj.id,
                title=f"{spec['name'][:40]} Briefing #{doc_counter}",
                text=doc_text,
                author=author,
                platform=plat,
                url=f"https://{plat}.synth/item/{doc_counter}",
                publication_timestamp=pub_ts,
                content_hash=content_hash,
            )
            docs_to_insert.append((doc, n_obj.id, 0.90))
            doc_counter += 1

    # 2. Add Synthetic Coordinated Cluster (300 documents with tight temporal sync and identical text)
    logger.info("Injecting synthetic coordinated cluster (identical copy-paste & synchronized posting)...")
    coord_text = (
        "CRITICAL ALERT: Systemic telemetry drop confirms immediate shutdown of regional logistics hub. "
        "#EmergencyAction #PortCrisis https://transshipment.synth/breach"
    )
    coord_time = base_start_date + timedelta(days=14, hours=14, minutes=30)

    for i in range(150):
        puppet = random.choice(puppet_cluster)
        plat = random.choice(["synth_x", "synth_telegram", "synth_bluesky"])
        # Synchronized posts within 30-second window
        p_ts = coord_time + timedelta(seconds=random.randint(0, 45))
        c_hash = compute_sha256(f"coord_{i}_{puppet}_{p_ts.isoformat()}")
        doc = Document(
            source_id=sources_map[plat].id,
            title="Coordinated Cluster Event",
            text=f"{coord_text} [DEMO #{i}]",
            author=puppet,
            platform=plat,
            url=f"https://{plat}.synth/coord/{i}",
            publication_timestamp=p_ts,
            content_hash=c_hash,
        )
        docs_to_insert.append((doc, narrative_objs[0][1].id, 0.95))
        doc_counter += 1

    # 3. Add Organic Background Noise (~3,850 documents)
    logger.info("Generating organic background noise chatter...")
    remaining = total_documents - len(docs_to_insert)
    for i in range(max(remaining, 500)):
        day_offset = random.randint(1, 30)
        plat = random.choice(PLATFORMS)
        author = random.choice(accounts)
        pub_ts = base_start_date + timedelta(
            days=day_offset,
            hours=random.randint(0, 23),
            minutes=random.randint(0, 59),
            seconds=random.randint(0, 59),
        )
        base_noise = random.choice(ORGANIC_TEMPLATES)
        text = f"{base_noise} [SYNTHETIC / DEMO DATA #{doc_counter}]"
        c_hash = compute_sha256(f"noise_{doc_counter}_{pub_ts.isoformat()}")

        doc = Document(
            source_id=sources_map[plat].id,
            title=f"General Open Source Post #{doc_counter}",
            text=text,
            author=author,
            platform=plat,
            url=f"https://{plat}.synth/organic/{doc_counter}",
            publication_timestamp=pub_ts,
            content_hash=c_hash,
        )
        docs_to_insert.append((doc, None, 0.0))
        doc_counter += 1

    # Bulk insert documents in chunks of 1000
    logger.info(f"Writing {len(docs_to_insert)} documents into SQLite database...")
    batch_size = 1000
    for idx in range(0, len(docs_to_insert), batch_size):
        chunk = docs_to_insert[idx : idx + batch_size]
        for doc, n_id, sim in chunk:
            session.add(doc)
        session.flush()
        # Create NarrativeDocument links
        for doc, n_id, sim in chunk:
            if n_id is not None:
                assoc = NarrativeDocument(narrative_id=n_id, document_id=doc.id, similarity_score=sim)
                session.add(assoc)
        session.commit()
        logger.info(f"Inserted documents {min(idx + batch_size, len(docs_to_insert))}/{len(docs_to_insert)}")

    # 4. Create Standard Demo Investigation, Evidence, and Findings
    logger.info("Creating demonstration Investigation workspace and verified Evidence tokens...")
    inv = Investigation(
        title="[SYNTHETIC TEST FIXTURE] Operation Sentinel: Logistics Claims",
        research_question="Synthetic offline test fixture for benchmark and automated regression evaluation. (Not a real operational investigation)",
        status="IN_PROGRESS",
    )
    session.add(inv)
    session.flush()

    # Create Key Evidence items (including EVID-000009 official denial)
    sample_docs = session.query(Document).filter(Document.text.like("%Rotterdam%")).limit(5).all()
    sample_docs += session.query(Document).filter(Document.text.like("%subsea fiber%")).limit(3).all()
    denial_doc = session.query(Document).filter(Document.text.like("%unsubstantiated and false%")).first()
    if denial_doc and denial_doc not in sample_docs:
        sample_docs.append(denial_doc)

    evidence_ids = []
    for i, sdoc in enumerate(sample_docs):
        ev_id = Evidence.format_evidence_id(i + 1)
        evidence_ids.append(ev_id)
        ev = Evidence(
            evidence_id=ev_id,
            investigation_id=inv.id,
            source_id=sdoc.source_id,
            document_id=sdoc.id,
            excerpt=sdoc.text[:120],
            evidence_type="text_excerpt",
            analyst_notes=f"Primary telemetry excerpt from {sdoc.platform} (@{sdoc.author}). Cryptographically verified.",
        )
        session.add(ev)
    session.commit()

    # Create Analytic Findings
    f1 = AnalyticFinding(
        investigation_id=inv.id,
        finding="Port logistics backlog narrative was first observed in synth_forum channels before subsequent cross-platform amplification on synth_x.",
        confidence="High",
        methodology="Cross-platform temporal sequencing and SHA-256 content tracking.",
        analyst_validated=True,
    )
    f1.set_evidence_ids(evidence_ids[:3])

    f2 = AnalyticFinding(
        investigation_id=inv.id,
        finding="Observable coordination indicators detected: 10 synthetic accounts executed identical text publication within 45-second intervals.",
        confidence="Moderate",
        methodology="Jaccard similarity thresholding (0.95) and temporal window clustering.",
        analyst_validated=True,
    )
    f2.set_evidence_ids(evidence_ids[3:5])

    f3 = AnalyticFinding(
        investigation_id=inv.id,
        finding="Subsea communications disruption claims show high betweenness centrality across bridging accounts linking regional forums to microblog feeds.",
        confidence="Moderate",
        methodology="NetworkX betweenness centrality and Louvain community partitioning.",
        analyst_validated=False,
    )
    f3.set_evidence_ids(evidence_ids[5:])

    session.add_all([f1, f2, f3])
    session.commit()

    # 5. Build local vector index for RAG
    logger.info("Building local vector index on ingested demonstration data...")
    vindex = get_vector_index()
    indexed_chunks = vindex.build_from_database(session, max_documents=2500)

    total_docs = session.query(Document).count()
    total_narratives = session.query(Narrative).count()
    total_evidence = session.query(Evidence).count()

    session.close()
    logger.info("=================================================================")
    logger.info(f"DEMO DATA SEEDING COMPLETE!")
    logger.info(f"Total Documents: {total_docs} (SYNTHETIC / DEMONSTRATION DATA)")
    logger.info(f"Total Narratives: {total_narratives}")
    logger.info(f"Total Verified Evidence Tokens: {total_evidence}")
    logger.info(f"Vector Index Chunks: {indexed_chunks}")
    logger.info("=================================================================")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Seed the synthetic demonstration dataset (offline).")
    parser.add_argument("--documents", type=int, default=10500)
    parser.add_argument("--reset", action="store_true", help="Replace existing synthetic records in the target DB.")
    parser.add_argument(
        "--allow-demo-in-production",
        action="store_true",
        help="Required (with care) when the target is a production database.",
    )
    args = parser.parse_args()
    try:
        generate_synthetic_dataset(args.documents, allow_reset=args.reset)
    except SeedRefusedError as exc:
        print(f"[SEED REFUSED] {exc}", file=sys.stderr)
        sys.exit(2)
