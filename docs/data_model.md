# Relational Data Model Specification
### ODIN Operations (Beta v0.1)

The platform implements 12 core relational entities in SQLAlchemy backed by SQLite with write-ahead logging (WAL) and foreign-key enforcement.

---

## Entity Relationship Overview

```mermaid
erDiagram
    SOURCE ||--o{ DOCUMENT : "publishes"
    SOURCE ||--o{ EVIDENCE : "sources"
    DOCUMENT ||--o{ ENTITY_MENTION : "contains"
    DOCUMENT ||--o{ NARRATIVE_DOCUMENT : "associated_with"
    DOCUMENT ||--o{ EVIDENCE : "anchors"
    ENTITY ||--o{ ENTITY_MENTION : "referenced_in"
    ENTITY ||--o{ RELATIONSHIP : "participates_in"
    ENTITY ||--o{ NETWORK_NODE : "maps_to"
    NARRATIVE ||--o{ NARRATIVE_DOCUMENT : "clusters"
    INVESTIGATION ||--o{ EVIDENCE : "contains"
    INVESTIGATION ||--o{ ANALYTIC_FINDING : "concludes"

    SOURCE {
        int id PK
        string name
        string platform
        string url
        string source_type
        datetime collection_timestamp
        datetime publication_timestamp
        string language
        text reliability_note
        text metadata
    }

    DOCUMENT {
        int id PK
        int source_id FK
        string title
        text text
        string author
        string platform
        string url
        datetime publication_timestamp
        datetime collection_timestamp
        string language
        string content_hash UK
    }

    ENTITY {
        int id PK
        string entity_type
        string canonical_name
        text aliases_json
        text metadata
    }

    ENTITY_MENTION {
        int id PK
        int document_id FK
        int entity_id FK
        int start_position
        int end_position
        float confidence
    }

    NARRATIVE {
        int id PK
        string name
        text description
        datetime created_at
        datetime updated_at
        string status
        float confidence
    }

    NARRATIVE_DOCUMENT {
        int narrative_id PK, FK
        int document_id PK, FK
        float similarity_score
    }

    RELATIONSHIP {
        int id PK
        int source_entity_id FK
        int target_entity_id FK
        string relationship_type
        int document_id FK
        datetime timestamp
        float confidence
    }

    NETWORK_NODE {
        int id PK
        int entity_id FK
        string network_id
    }

    NETWORK_EDGE {
        int id PK
        int source_node
        int target_node
        string relationship
        float weight
        datetime timestamp
    }

    INVESTIGATION {
        int id PK
        string title
        text research_question
        datetime created_at
        string status
    }

    EVIDENCE {
        int id PK
        string evidence_id UK
        int investigation_id FK
        int source_id FK
        int document_id FK
        text excerpt
        string evidence_type
        datetime collected_at
        text analyst_notes
    }

    ANALYTIC_FINDING {
        int id PK
        int investigation_id FK
        text finding
        text evidence_ids_json
        string confidence
        text methodology
        boolean analyst_validated
        datetime created_at
    }
```

---

## Cryptographic Provenance Schema
1. **Document Content Hash**: SHA-256 computed on normalized raw text + source headers. Unique constraint prevents duplicate re-ingestion.
2. **Evidence Identifier Token**: Formatted as `EVID-000143` with zero-padded 6-digit sequence. Guaranteed immutable pointer to the underlying document record and cryptographic hash.
