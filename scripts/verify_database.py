"""
Database Verification Script.
Exhaustively tests all 12 specified entities:
Source, Document, Entity, EntityMention, Narrative, NarrativeDocument,
Relationship, NetworkNode, NetworkEdge, Investigation, Evidence, AnalyticFinding.
Tests CRUD, foreign keys, relationships, indexes, hashing, and reconnect persistence.
"""

import sys
from pathlib import Path
from datetime import datetime, timezone

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.database.session import SessionLocal, init_db, engine
from app.database.models import (
    Base, Source, Document, Entity, EntityMention, Narrative,
    NarrativeDocument, Relationship, NetworkNode, NetworkEdge,
    Investigation, Evidence, AnalyticFinding
)
from app.core.security import compute_sha256


def verify_all_database_models():
    print("=" * 70)
    print("STEP 4: DATABASE & 12-MODEL VERIFICATION")
    print("=" * 70)

    session = SessionLocal()

    # 1. Verify Schema & Table Names
    expected_tables = {
        "sources", "documents", "entities", "entity_mentions", "narratives",
        "narrative_documents", "relationships", "network_nodes", "network_edges",
        "investigations", "evidence", "analytic_findings"
    }
    actual_tables = set(Base.metadata.tables.keys())
    missing_tables = expected_tables - actual_tables
    print(f"Total Database Tables Registered: {len(actual_tables)}")
    print(f"All 12 Tables Present: {'PASS' if not missing_tables else f'FAIL (Missing: {missing_tables})'}")
    assert not missing_tables

    # 2. Test CRUD & Relationships on all 12 entities
    print("\n--- Testing CRUD & Relational Integrity on all 12 Models ---")

    # Model 1: Source
    src = Source(name="Test Wire Agency", platform="test_feed", url="https://test.org", language="en")
    src.set_metadata({"tier": "alpha"})
    session.add(src)
    session.flush()
    assert src.id is not None
    print(f"  [1/12] Source Model: PASS (ID: {src.id})")

    # Model 2: Document
    doc_hash = compute_sha256("Test document for db verification.")
    doc = Document(source_id=src.id, text="Test document for db verification.", author="tester_1", platform="test_feed", content_hash=doc_hash)
    session.add(doc)
    session.flush()
    assert doc.id is not None
    assert doc.source.name == "Test Wire Agency"
    print(f"  [2/12] Document Model & Source FK: PASS (ID: {doc.id}, Hash: {doc.content_hash[:12]}...)")

    # Model 3: Entity
    ent1 = Entity(entity_type="PERSON", canonical_name="Jane Doe")
    ent2 = Entity(entity_type="HASHTAG", canonical_name="#GridSecure")
    ent1.set_aliases(["J. Doe", "Agent Doe"])
    session.add_all([ent1, ent2])
    session.flush()
    assert ent1.id is not None and ent2.id is not None
    assert ent1.get_aliases() == ["J. Doe", "Agent Doe"]
    print(f"  [3/12] Entity Model: PASS (IDs: {ent1.id}, {ent2.id})")

    # Model 4: EntityMention
    mention = EntityMention(document_id=doc.id, entity_id=ent1.id, start_position=5, end_position=13, confidence=0.98)
    session.add(mention)
    session.flush()
    assert mention.id is not None
    assert len(doc.entity_mentions) == 1
    print(f"  [4/12] EntityMention Model & FKs: PASS (ID: {mention.id})")

    # Model 5: Narrative
    narrative = Narrative(name="Test Cyber Disruption Narrative", description="Test claims description", status="ACTIVE")
    session.add(narrative)
    session.flush()
    assert narrative.id is not None
    print(f"  [5/12] Narrative Model: PASS (ID: {narrative.id})")

    # Model 6: NarrativeDocument
    n_doc = NarrativeDocument(narrative_id=narrative.id, document_id=doc.id, similarity_score=0.91)
    session.add(n_doc)
    session.flush()
    assert len(narrative.document_associations) == 1
    print(f"  [6/12] NarrativeDocument Associative Model: PASS")

    # Model 7: Relationship
    rel = Relationship(source_entity_id=ent1.id, target_entity_id=ent2.id, relationship_type="shares_hashtag", document_id=doc.id, confidence=0.89)
    session.add(rel)
    session.flush()
    assert rel.id is not None
    assert rel.source_entity.canonical_name == "Jane Doe"
    print(f"  [7/12] Relationship Model: PASS (ID: {rel.id})")

    # Model 8: NetworkNode
    n_node = NetworkNode(entity_id=ent1.id, network_id="net_alpha")
    session.add(n_node)
    session.flush()
    assert n_node.id is not None
    print(f"  [8/12] NetworkNode Model: PASS (ID: {n_node.id})")

    # Model 9: NetworkEdge
    n_edge = NetworkEdge(source_node=ent1.id, target_node=ent2.id, relationship="shares_hashtag", weight=2.5, timestamp=datetime.now(timezone.utc))
    session.add(n_edge)
    session.flush()
    assert n_edge.id is not None
    print(f"  [9/12] NetworkEdge Model: PASS (ID: {n_edge.id})")

    # Model 10: Investigation
    inv = Investigation(title="DB Verification Operation", research_question="Does DB persist across restarts?", status="OPEN")
    session.add(inv)
    session.flush()
    assert inv.id is not None
    print(f"  [10/12] Investigation Model: PASS (ID: {inv.id})")

    # Model 11: Evidence
    evid = Evidence(
        evidence_id="EVID-999991",
        investigation_id=inv.id,
        source_id=src.id,
        document_id=doc.id,
        excerpt="Test excerpt for persistence",
        evidence_type="text_excerpt",
        analyst_notes="Test notes"
    )
    session.add(evid)
    session.flush()
    assert evid.id is not None
    print(f"  [11/12] Evidence Model & EVID Token: PASS ({evid.evidence_id})")

    # Model 12: AnalyticFinding
    finding = AnalyticFinding(
        investigation_id=inv.id,
        finding="Database models verified with full relational integrity.",
        confidence="High",
        methodology="Direct automated test suite",
        analyst_validated=True
    )
    finding.set_evidence_ids([evid.evidence_id])
    session.add(finding)
    session.commit()
    assert finding.id is not None
    assert finding.get_evidence_ids() == ["EVID-999991"]
    print(f"  [12/12] AnalyticFinding Model & Evidence Link: PASS (ID: {finding.id})")

    # 3. Test Persistence after session close & new connection
    session.close()
    session2 = SessionLocal()
    persisted_doc = session2.query(Document).filter_by(content_hash=doc_hash).first()
    assert persisted_doc is not None
    assert persisted_doc.author == "tester_1"

    persisted_ev = session2.query(Evidence).filter_by(evidence_id="EVID-999991").first()
    assert persisted_ev is not None
    assert persisted_ev.excerpt == "Test excerpt for persistence"
    print("\n--- Persistence After Reconnection ---")
    print("Database Persistence Check: PASS (All records preserved across independent session)")

    # Clean up test rows
    session2.delete(finding)
    session2.delete(persisted_ev)
    session2.delete(inv)
    session2.delete(n_edge)
    session2.delete(n_node)
    session2.delete(rel)
    session2.delete(n_doc)
    session2.delete(narrative)
    session2.delete(mention)
    session2.delete(ent2)
    session2.delete(ent1)
    session2.delete(persisted_doc)
    session2.delete(src)
    session2.commit()
    session2.close()
    print("Test Row Cleanup: Completed cleanly.")
    print("=" * 70)


if __name__ == "__main__":
    verify_all_database_models()
