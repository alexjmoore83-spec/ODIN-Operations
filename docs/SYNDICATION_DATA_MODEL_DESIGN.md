# Syndication & Content-Appearance Data Model Design Review

**Author:** Antigravity AI Engineering & Architecture  
**Status:** Architectural Review & Design Specification  
**Decision:** **READY FOR FUTURE MIGRATION** (Subject to Scheduled Phasing)  
**Target Milestone:** Post-UI Redesign Platform Hardening  

---

## 1. Executive Summary

This design review examines the architectural separation of **Content Identity** from **Source Appearance** within the ODIN Operations. 

During **Experiment 2**, real-world public data ingestion revealed that the platform's uniqueness constraint on `Document.content_hash` (`compute_sha256(text)`) drops subsequent publisher appearances of identical wire reports, syndicated articles, and press releases. While this protects against duplicate raw documents, it creates two major operational deficiencies:
1. **Suppression of Propagation Telemetry:** Cross-platform migration and time-lag tracking cannot observe the dissemination of identical text across multiple publishers or accounts.
2. **Impairment of Coordinated Campaign Detection:** Coordinated posting of verbatim identical messages across independent accounts is discarded at ingestion.

This review evaluates whether a naive 2-table replacement (`content_payloads` + `document_appearances`) is sufficient or whether a non-disruptive, **Canonical Document + Appearances** architecture is required to preserve the platform's evidence-first design, authoritative EVID tokens, existing investigations, and 281 passing tests.

---

## 2. Current Architecture

The existing data model centers on the `Document` entity as the unified container for both textual content and publication metadata:

```
┌──────────────┐          1:N          ┌────────────────┐
│   Sources    │───────────────────────▶   Documents    │
└──────────────┘                       └────────────────┘
       │                                       │
       │                                       │ 1:N
       │ 1:N                                   ▼
       │                               ┌────────────────┐
       └───────────────────────────────▶    Evidence    │
                                       └────────────────┘
                                               │
                                               │ N:1
                                               ▼
                                       ┌────────────────┐
                                       │ Investigations │
                                       └────────────────┘
```

### Current Schema Definition (`app/database/models.py`)
```python
class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_id = Column(Integer, ForeignKey("sources.id", ondelete="SET NULL"), nullable=True)
    title = Column(String(512), nullable=True)
    text = Column(Text, nullable=False)
    author = Column(String(255), nullable=False, index=True, default="unknown")
    platform = Column(String(64), nullable=False, index=True)
    url = Column(String(1024), nullable=True)
    publication_timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    collection_timestamp = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    language = Column(String(16), default="en")
    content_hash = Column(String(64), unique=True, nullable=False, index=True)

    source = relationship("Source", back_populates="documents")
    entity_mentions = relationship("EntityMention", back_populates="document", cascade="all, delete-orphan")
    narrative_associations = relationship("NarrativeDocument", back_populates="document", cascade="all, delete-orphan")
    evidence_records = relationship("Evidence", back_populates="document")
```

---

## 3. Current Constraint

In `Document`, `content_hash = Column(String(64), unique=True, nullable=False, index=True)`.
All four ingestion loaders (`rss_loader.py`, `csv_loader.py`, `json_loader.py`, `document_loader.py`) enforce this via:
```python
content_hash = compute_sha256(rec["text"])
if session.query(Document).filter_by(content_hash=content_hash).first():
    continue  # Silently skip
```

---

## 4. Problem Statement

`Document` currently conflates two fundamentally distinct concepts:
1. **Content Identity:** The invariant text payload and its cryptographic fingerprint (`SHA-256`).
2. **Source Appearance:** The observable publication event by a specific author on a specific platform at a specific timestamp and URL.

When multiple publishers (e.g., FreightWaves, gCaptain, Splash247) syndicate the exact same trade dispatch or official release:
- Only the **first** publisher's appearance is preserved in `documents`.
- Subsequent appearances are dropped.
- The platform loses visibility into:
  - Dissemination sequence (which publisher carried it first, second, third).
  - Time lag between wire release and trade press adoption.
  - Cross-platform propagation trajectories.
  - Coordinated verbatim copy-paste campaigns across social accounts.

Conversely, if the platform naively dropped the `unique=True` constraint and duplicated `Document` records:
- An AI analyst or automated corroboration algorithm would observe 5 distinct document IDs and falsely infer that *5 independent sources independently confirmed the claim*, when in fact *5 publishers merely reprinted the same press release*.

---

## 5. Proposed Target Model

### Architectural Assessment: Option A vs. Option B
- **Option A (Complete 2-Table Replacement):** Deprecating `Document` in favor of `content_payloads` + `document_appearances` breaks over 10 foreign key relationships (`Evidence.document_id`, `EntityMention.document_id`, `NarrativeDocument.document_id`, `Relationship.document_id`) and alters 40+ files across the platform.
- **Option B (Recommended Target Model — Canonical Document + Appearances):** Retain `Document` as the **Canonical Analytical Record** representing the content payload, and add a child table `document_appearances` capturing 1-to-$N$ publication events.

### Conceptual Schema

```
┌─────────────────────────────────────────────────────────────┐
│                           Source                            │
│  - id: PK                                                   │
│  - name: String                                             │
│  - platform: String                                         │
└─────────────────────────────────────────────────────────────┘
       │                                             ▲
       │ 1:N                                         │ 1:N
       ▼                                             │
┌──────────────────────────────┐              ┌──────┴──────────────────────┐
│           Document           │              │     DocumentAppearance      │
│   (Canonical Content)        │     1:N      │     (Publisher Instance)    │
│  - id: PK                    │─────────────▶│  - id: PK                   │
│  - text: Text                │              │  - document_id: FK(doc.id)  │
│  - content_hash: SHA256 (UQ) │              │  - source_id: FK(source.id) │
│  - language: String          │              │  - url: String              │
│  - primary_source_id: FK     │              │  - author: String           │
│  - originating_published_at  │              │  - platform: String         │
└──────────────────────────────┘              │  - publication_timestamp    │
       │                                      │  - collection_timestamp     │
       │ 1:N                                  │  - headline: String         │
       ▼                                      │  - raw_metadata: JSON       │
┌──────────────────────────────┐              └─────────────────────────────┘
│           Evidence           │                             ▲
│  - id: PK                    │                             │
│  - evidence_id: EVID-xxxxxx  │                             │ (optional)
│  - document_id: FK           │                             │
│  - appearance_id: FK (opt)   │─────────────────────────────┘
│  - excerpt: Text             │
└──────────────────────────────┘
```

---

## 6. Relationship Diagram in Mermaid

```mermaid
erDiagram
    Source ||--o{ Document : "originates"
    Source ||--o{ DocumentAppearance : "publishes"
    Source ||--o{ Evidence : "sourced_from"

    Document ||--o{ DocumentAppearance : "syndicated_as"
    Document ||--o{ Evidence : "grounded_in"
    Document ||--o{ NarrativeDocument : "associates"
    Document ||--o{ EntityMention : "contains"
    Document ||--o{ Relationship : "evidences"

    Investigation ||--o{ Evidence : "contains"
    Investigation ||--o{ AnalyticFinding : "produces"

    Document {
        int id PK
        string content_hash UK "SHA-256 of text"
        text text "Canonical content"
        int source_id FK "Originating publisher"
        datetime publication_timestamp "Earliest observed"
        datetime collection_timestamp
        string platform "Origin platform"
        string author "Origin author"
        string url "Origin URL"
    }

    DocumentAppearance {
        int id PK
        int document_id FK "References canonical doc"
        int source_id FK "Republishing source"
        string url "Publisher URL"
        string author "Author/byline"
        string platform "Publisher platform"
        string headline "Local headline"
        datetime publication_timestamp "Local pub date"
        datetime collection_timestamp "Crawl date"
        text raw_metadata "JSON extra fields"
    }

    Evidence {
        int id PK
        string evidence_id UK "EVID-xxxxxx"
        int document_id FK "Canonical Document"
        int appearance_id FK "Optional specific appearance"
        int investigation_id FK "Investigation scope"
        text excerpt "Verified snippet"
    }
```

---

## 7. Backward Compatibility Strategy

1. **Zero Foreign Key Mutations:** All existing tables (`evidence`, `entity_mentions`, `narrative_documents`, `relationships`) continue referencing `documents.id`.
2. **Preservation of Document Identity:** Existing document primary keys ($1$ to $10,600$) remain strictly immutable.
3. **Dual Access Pattern:** Code reading `doc.author`, `doc.platform`, and `doc.publication_timestamp` receives the canonical originating appearance without refactoring. Advanced modules can iterate `doc.appearances` for cross-publisher telemetry.
4. **Authoritative Evidence Invariance:** Every existing `Evidence` item maintains its exact `document_id` link. Provenance resolution functions continue to operate without breaking changes.

---

## 8. Ingestion Implications

Loaders (`rss_loader.py`, `csv_loader.py`, `json_loader.py`, `document_loader.py`) adopt an idempotent 2-step insert pattern:

```python
content_hash = compute_sha256(rec["text"])
doc = session.query(Document).filter_by(content_hash=content_hash).first()

if not doc:
    # Step 1: Ingest canonical content record
    doc = Document(
        source_id=source.id,
        title=rec.get("title"),
        text=rec["text"],
        author=rec.get("author", "unknown"),
        platform=rec.get("platform", source.platform),
        url=rec.get("url"),
        publication_timestamp=rec.get("published_at"),
        collection_timestamp=rec.get("collected_at"),
        content_hash=content_hash,
    )
    session.add(doc)
    session.flush()

# Step 2: Ingest appearance (with replay protection against duplicate crawls)
existing_app = session.query(DocumentAppearance).filter_by(
    document_id=doc.id,
    source_id=source.id,
    url=rec.get("url"),
).first()

if not existing_app:
    appearance = DocumentAppearance(
        document_id=doc.id,
        source_id=source.id,
        url=rec.get("url"),
        author=rec.get("author", "unknown"),
        platform=rec.get("platform", source.platform),
        headline=rec.get("title"),
        publication_timestamp=rec.get("published_at"),
        collection_timestamp=rec.get("collected_at"),
        raw_metadata=json.dumps(rec.get("metadata", {})),
    )
    session.add(appearance)
```

---

## 9. Analytics Implications

1. **Evidence Corroboration:**
   - Evaluated as $\text{Corroboration Credit} = \text{COUNT(DISTINCT Document.id)}$.
   - 5 publishers syndicating identical wire copy yield **1** corroborating credit, preventing artificial corroboration inflation.
2. **Cross-Platform Propagation (`app/network/propagation.py`):**
   - Queries `DocumentAppearance`s to trace full multi-hop trajectories:
     $$\text{Forum (09:00 UTC)} \longrightarrow \text{Blog (10:15 UTC)} \longrightarrow \text{News Wire (12:30 UTC)}$$
3. **Coordination Indicators (`app/network/coordination.py`):**
   - Groups appearances by `document_id`. Verbatim copy-paste campaigns across distinct accounts within tight time windows trigger high synchronization indicators.
4. **Narrative Lifecycle Analysis (`app/nlp/narratives.py`):**
   - Incorporates appearance timestamps to evaluate multi-platform adoption and velocity curves accurately.

---

## 10. Evidence and Provenance Implications

1. **Authoritative Evidence Tokens:**
   - Every analytical synthesis cites genuine `EVID-xxxxxx` tokens.
   - `Evidence` continues to link directly to `Document.id`.
2. **Expanded Audit Provenance (`get_evidence_provenance`):**
   - Returns originating source and URL.
   - Includes child array of `syndicated_appearances` showing all confirmed republishing outlets.
3. **Zero Orphaned Tokens:**
   - Because `Document.id` is never renumbered or dropped, every historical and active token resolves completely.

---

## 11. Index / Constraint Design

1. **Table `documents`:**
   - `content_hash`: `UNIQUE INDEX uq_documents_content_hash (content_hash)`
   - `publication_timestamp`: `INDEX idx_documents_pub_ts (publication_timestamp)`
2. **Table `document_appearances`:**
   - `document_id`: `INDEX idx_doc_app_doc_id (document_id)`
   - `source_id`: `INDEX idx_doc_app_source_id (source_id)`
   - `publication_timestamp`: `INDEX idx_doc_app_pub_ts (publication_timestamp)`
   - `platform`: `INDEX idx_doc_app_platform (platform)`
   - `author`: `INDEX idx_doc_app_author (author)`
   - `UNIQUE INDEX uq_doc_app_replay (document_id, source_id, url)` for crawl replay protection.

---

## 12. Migration / Backfill Plan

A zero-downtime, 4-stage migration:
1. **Stage 1 (DDL Creation):** Create table `document_appearances` with foreign keys and indices. Existing tables remain untouched.
2. **Stage 2 (Idempotent Backfill):**
   ```sql
   INSERT INTO document_appearances (
       document_id, source_id, url, author, platform, headline, 
       publication_timestamp, collection_timestamp, metadata
   )
   SELECT 
       id, source_id, url, author, platform, title, 
       publication_timestamp, collection_timestamp, '{}'
   FROM documents;
   ```
   *Verification:* Assert `COUNT(document_appearances) == COUNT(documents)` ($10,600$).
3. **Stage 3 (Dual Write Ingestion):** Deploy updated loaders that write to both `Document` and `DocumentAppearance`.
4. **Stage 4 (Analytics Query Activation):** Switch propagation and coordination queries to read from `DocumentAppearance`.

---

## 13. Rollback Strategy

1. **Instant Reversibility:**
   - If any regression occurs, loaders revert to writing only to `documents`.
   - Analytics revert to querying `documents`.
   - Table `document_appearances` can be dropped via simple `DROP TABLE`.
2. **Zero Data Loss:** Core documents, evidence records, findings, and investigations remain completely untouched.

---

## 14. Test Strategy

Required test suite prior to live migration:
1. `test_schema_migration_upgrade_and_downgrade` (Alembic migration test).
2. `test_backfill_data_integrity` (verify all 10,600 documents backfilled 1:1).
3. `test_ingestion_canonical_and_appearance_dual_write`.
4. `test_replay_protection_prevents_duplicate_crawl_appearance`.
5. `test_corroboration_credit_bounded_to_distinct_documents`.
6. `test_syndication_appearance_volume_calculated_correctly`.
7. `test_propagation_sequencing_across_appearances`.
8. `test_coordination_detection_identifies_verbatim_copy_paste_clusters`.
9. `test_evidence_provenance_backward_compatibility_100_percent`.
10. `test_deterministic_reports_13_sections_and_8_sections_intact`.

---

## 15. Risks and Mitigations

| Risk | Severity | Mitigation |
| :--- | :---: | :--- |
| **High write volume on viral spikes** | Medium | Batch insert appearances during ingestion commits. Composite index on `(document_id, source_id, url)`. |
| **URL query parameter churn** | Low | Normalize URLs using existing `extract_urls` utility (strip tracking tokens like `utm_*`). |
| **SQLite database locking** | Low | Retain existing transaction scoping and session management patterns. |
| **Accidental corroboration inflation** | Critical | Enforce strict query standard: corroboration queries must always aggregate `COUNT(DISTINCT Document.id)`. |

---

## 16. Recommendation

1. **Do NOT adopt a disruptive 2-table replacement (`content_payloads` + `document_appearances`).** It introduces unacceptable blast radius to over 40 modules and 281 passing tests.
2. **Adopt Option B (`Document` Canonical Content + `DocumentAppearance` Publisher Instances).** It provides 100% backward compatibility, zero orphaned evidence tokens, trivial rollback, and full syndication tracking.
3. **Sequence Phasing:**
   - **Current Milestone:** Design Review completed.
   - **Next Milestone:** Palantir / Sci-Fi Themed UI & Architecture Redesign (using current validated 281-test baseline).
   - **Subsequent Hardening Milestone:** Execute Stage 1–4 database migration of `document_appearances`.

---

## 17. Explicit Decision: READY FOR FUTURE MIGRATION or NOT READY

**READY FOR FUTURE MIGRATION**  
The proposed Canonical Document + Appearances model is architecturally sound, minimally invasive, completely backward compatible, and fully specified for execution when scheduled.
