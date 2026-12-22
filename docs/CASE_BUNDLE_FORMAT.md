# Portable Case Bundle Format (.odin-case)
### Specification Version 1.0

---

## 1. Overview & Objectives

The `.odin-case` bundle format is a standardized, self-contained archive format for exporting and importing complete OSINT and Information Operations investigations across analyst workstations, air-gapped enclaves, and deployment environments.

### Core Objectives:
1. **Complete Analytical Portability**: Transfer an entire investigation including its primary documents, multi-channel syndication appearances, registered evidence items, competing hypotheses, ACH evaluation matrix, analytic findings, and relational graph context.
2. **Deterministic Cryptographic Integrity**: Every component file is hashed via SHA-256. A deterministic root hash guarantees bit-level tamper detection. The same logical case exported twice produces an identical root hash across round-trip exports.
3. **Evidence-First Provenance Preservation**: Permanent `[EVID-xxxxxx]` tokens remain immutably anchored to canonical document content hashes (`content_hash`).
4. **Syndication-Aware Integrity**: Decoupled canonical `Document` records and multi-platform `DocumentAppearance` records are fully preserved without artificial corroboration multiplication.
5. **Defensive Security**: Built-in safeguards prevent directory traversal (Zip-Slip), decompression bombs, unexpected executable injection, investigation collisions, and cross-investigation EVID token hijacking.
6. **Integrity vs. Authenticity Delineation**: SHA-256 hashes verify bit-level bundle integrity and detect accidental corruption or modification. They do not constitute asymmetric cryptographic signatures (PKI) or legal non-repudiation.

---

## 2. Archive Structure

A `.odin-case` archive is a standard ZIP container (`deflated` or `stored`) containing exactly the following files:

```
case-archive.odin-case (ZIP)
├── manifest.json         # Package manifest, metadata, version, and root hash
├── integrity.json        # Comprehensive SHA-256 checksums per file
├── README.txt            # Human-readable analyst cover sheet
├── investigation.json    # Investigation title, question, status, created_at
├── hypotheses.json       # Hypothesis statements, rationales, statuses
├── evaluations.json      # ACH matrix evaluations (hypothesis, evidence, assessment, weight)
├── evidence.json         # Registered EVID items, excerpts, notes, document hashes
├── documents.json        # Canonical documents deduplicated by content_hash
├── appearances.json      # Syndication appearances per document (platform, author, url)
├── sources.json          # Source outlets, platforms, and URLs
├── findings.json         # Human-validated analytic findings and linked evidence
├── relationships.json    # Graph entity links and narrative linkages
├── context.json          # Scoped contextual metadata and analytical parameters
└── metadata.json         # Export environment flags, filters, and software version
```

Any archive containing files outside this approved whitelist is rejected immediately upon ingestion.

---

## 3. Component File Specifications

### 3.1 `manifest.json`
Contains overall package metadata, format specification version, and the deterministic root hash:
```json
{
  "bundle_format_version": "1.0",
  "generator": "odin_operations",
  "generator_version": "0.1.0",
  "investigation_title": "Operation Borealis: Polar Maritime Relay Anomaly",
  "export_timestamp": "2026-10-08T02:40:00Z",
  "file_count": 14,
  "files": [
    "appearances.json",
    "context.json",
    "documents.json",
    "evaluations.json",
    "evidence.json",
    "findings.json",
    "hypotheses.json",
    "integrity.json",
    "investigation.json",
    "manifest.json",
    "metadata.json",
    "README.txt",
    "relationships.json",
    "sources.json"
  ],
  "root_hash": "8b8f1f062e10c74b...64_hex_chars..."
}
```

### 3.2 `integrity.json`
Provides individual SHA-256 hex checksums and byte counts for every file in the package:
```json
{
  "algorithm": "SHA-256",
  "files": {
    "appearances.json": "a3b2c1...",
    "documents.json": "d4e5f6...",
    "evidence.json": "789abc...",
    "evaluations.json": "123def...",
    "findings.json": "456abc...",
    "hypotheses.json": "789012...",
    "investigation.json": "345678...",
    "relationships.json": "901234...",
    "sources.json": "567890...",
    "context.json": "123456...",
    "metadata.json": "789012..."
  },
  "root_hash": "8b8f1f062e10c74b...64_hex_chars..."
}
```

### 3.3 `investigation.json`
Stores the case identity:
- `title`: String
- `research_question`: String
- `status`: String (`"ACTIVE"`, `"OPEN"`, `"CLOSED"`)
- `created_at`: ISO 8601 UTC timestamp

Internal database row IDs are strictly excluded from all data payloads to guarantee portability across distinct database sequence counters.

### 3.4 `documents.json` & `appearances.json`
Preserves the Phase 3A decoupled syndication architecture:
- **Canonical Document**:
  - `content_hash`: SHA-256 content hash (canonical primary key)
  - `text`: Normalized primary text
  - `title`, `author`, `platform`, `url`
  - `publication_timestamp`, `collection_timestamp`, `language`
- **Document Appearances**:
  - `document_content_hash`: References canonical document
  - `platform`, `author`, `url`, `headline`
  - `publication_timestamp`, `collection_timestamp`, `raw_metadata`

### 3.5 `evidence.json`
Preserves analytical evidence records:
- `evidence_id`: Canonical token (e.g. `EVID-000501`)
- `excerpt`: Text excerpt
- `evidence_type`: `text_excerpt`, `quote`, `statistic`, etc.
- `document_content_hash`: Foreign linkage to canonical document
- `source_name`, `source_platform`, `analyst_notes`, `collected_at`

### 3.6 `hypotheses.json` & `evaluations.json`
Preserves the Phase 3B Analysis of Competing Hypotheses (ACH) state:
- **Hypotheses**:
  - `id`: Relative intra-bundle 1-based index (1, 2, ...)
  - `title`: Hypothesis statement (e.g. `H1: Solar Flare Ionospheric Disruption`)
  - `description`: Detailed explanation or proposed mechanism
  - `status`: `ACTIVE`, `ACCEPTED`, `REJECTED`
- **Evaluations**:
  - `hypothesis_id`: Intra-bundle reference
  - `evidence_id`: Canonical `EVID-xxxxxx` token
  - `assessment`: `CONSISTENT`, `INCONSISTENT`, `NEUTRAL`, `NOT_ESTABLISHED`
  - `diagnostic_weight`: Float $\ge 0.0$ (default 1.0)
  - `analyst_note`: Optional justification
  - `is_ai_suggested`: Boolean
  - `analyst_validated`: Boolean

---

## 4. Deterministic Root Hash Algorithm

To guarantee reproducibility and round-trip verification:
1. Core data files (`DATA_FILES`) are strictly defined:
   - `investigation.json`
   - `hypotheses.json`
   - `evaluations.json`
   - `evidence.json`
   - `documents.json`
   - `appearances.json`
   - `sources.json`
   - `findings.json`
   - `relationships.json`
   - `context.json`
   - `metadata.json`
2. Sort file paths lexicographically.
3. Compute the SHA-256 hexadecimal hash of each raw file's bytes.
4. Construct a canonical string of lines:
   ```
   <filename>:<sha256>\n
   ```
5. Compute the SHA-256 hash of this UTF-8 canonical string.
6. The resulting 64-character lowercase hex digest is the **Deterministic Root Hash**.

Volatile metadata (such as the bundle creation timestamp in `manifest.json` and human-formatted `README.txt`) is excluded from the root hash calculation. Consequently, exporting an investigation, importing it into a clean database, and re-exporting it produces an identical root hash.

---

## 5. Security & Defensive Ingestion Pipeline

Importing an `.odin-case` archive executes a strict 7-phase validation pipeline:

```mermaid
flowchart TD
    A["Input .odin-case"] --> B["1. Archive Security Scan\n(Traversal, Bombs, Whitelist)"]
    B --> C["2. Version & Whitelist Check\n(Format 1.x)"]
    C --> D["3. Cryptographic Audit\n(Individual SHA-256 & Root Hash)"]
    D --> E["4. Collision & Identity Checks\n(Investigation Title, EVID Conflicts)"]
    E --> F["5. Atomic Transaction Ingestion\n(Sources, Docs, Appearances, Evidence, Hypotheses, ACH)"]
    F --> G["6. Deterministic ACH Recalculation\n(Verify Consistency Scores)"]
    G --> H["7. Transaction Commit\n(Zero Partial State on Failure)"]
```

### Security Defenses:
1. **Path Traversal (Zip-Slip) Defense**: Rejects entries with `..`, absolute paths, drive letters, backslashes, or symlinks.
2. **Decompression Bomb Defense**:
   - Rejects single files exceeding `MAX_SINGLE_FILE_BYTES` (100 MB).
   - Rejects archives whose uncompressed sum exceeds `MAX_TOTAL_UNCOMPRESSED_BYTES` (500 MB).
3. **Secret Hygiene**: Exporter scans and scrubs credentials, API keys, and secret tokens before archiving.
4. **Collision Handling**:
   - If an investigation with the same title already exists in the target database, import raises `InvestigationCollisionError`.
   - If an `evidence_id` in the bundle already exists in the destination database and belongs to another investigation, import raises `EVIDConflictError`.
5. **Transactional Rollback**: The entire import executes within a single database transaction (`session.begin_nested()` / `session.rollback()`). If any validation, integrity check, foreign key relation, or database error occurs, 100% of mutations are rolled back.
