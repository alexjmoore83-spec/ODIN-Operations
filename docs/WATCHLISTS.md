# Analyst Watchlists & Continuous Monitoring Specification
### ODIN Operations (Beta v0.1 — Phase 4B)

---

## 1. Overview & Architecture Philosophy

Phase 4B transforms the autonomous public collection layer (Phase 4A) from reactive ad-hoc querying into **persistent analyst-defined continuous monitoring**.

$$\text{PUBLIC INTERNET} \longrightarrow \text{COLLECTION} \longrightarrow \text{WATCHLIST} \longrightarrow \text{SCHEDULED COLLECTION} \longrightarrow \text{RECONCILIATION} \longrightarrow \text{CHANGE DETECTION INPUTS} \longrightarrow \text{EVIDENCE / ANALYTICS} \longrightarrow \text{AI OPTIONAL} \longrightarrow \text{HUMAN ANALYST}$$

### Core Operating Principles:
1. **Analyst Sovereignty & Evidence Boundary**: Raw continuous collection does **not** create validated evidence automatically. Discoveries populate the document catalog and generate `WatchlistMatch` change records. Analysts retain sole authority to inspect, corroborate, and promote items into the Evidence Dossier with minted `EVID-xxxxxx` tokens.
2. **Deterministic Change Classification**: Every item discovered by a watchlist is evaluated against persistent state and categorized into exactly one of three states:
   - `NEW`: First time this content and external identity has been observed by this watchlist.
   - `PREVIOUSLY_SEEN`: Identical canonical content and appearance already recorded in a prior monitoring run.
   - `UPDATED`: Identical canonical content observed with a new appearance (e.g. wire syndication reprint, modified publication timestamp, or updated source URL).
3. **Syndication-Aware Integrity**: Re-syndicated articles appearing across multiple wire services do not inflate corroboration or create duplicate canonical documents. They link to the canonical `Document` via `DocumentAppearance` and register as `UPDATED` appearances.
4. **Conservative, Predictable Scheduling**: Scheduled collection is **disabled by default** (`enabled=False`). The platform never spawns unmanaged background threads or runaway infinite polling loops. Runs execute deterministically via `process_due_jobs()`.
5. **Zero-Key, Public Boundary**: Operates exclusively across authorized, unauthenticated, public data sources. Platforms requiring credentials or access control bypass are strictly isolated.
6. **Provider Failure Isolation & Secret Hygiene**: If any individual provider fails or times out, other providers continue unaffected. All error messages and logs are scrubbed via `scrub_secrets()`.

---

## 2. Relational Schema & State Tracking

Continuous monitoring introduces three normalized database entities in `app/database/models.py`:

```mermaid
erDiagram
    Investigation ||--o{ Watchlist : scopes
    Watchlist ||--o{ WatchlistRun : logs
    Watchlist ||--o{ WatchlistMatch : tracks
    Document ||--o{ WatchlistMatch : references
    DocumentAppearance ||--o{ WatchlistMatch : references

    Watchlist {
        int id PK
        int investigation_id FK
        string name
        string description
        boolean enabled
        string status
        text queries_json
        text providers_json
        text domains_json
        text platforms_json
        text entities_json
        text narratives_json
        string schedule
        datetime created_at
        datetime updated_at
        datetime last_run_at
        datetime next_run_at
        string created_by
    }

    WatchlistRun {
        int id PK
        string run_id UK
        int watchlist_id FK
        int investigation_id FK
        datetime started_at
        datetime completed_at
        string status
        text providers_attempted_json
        int items_discovered
        int items_new
        int items_seen
        int items_updated
        int items_failed
        text errors_json
        float duration_seconds
    }

    WatchlistMatch {
        int id PK
        int watchlist_id FK
        int document_id FK
        int appearance_id FK
        string external_id
        string content_hash
        datetime first_seen_at
        datetime last_seen_at
        int seen_count
        string match_state
        string matched_query
        string matched_provider
    }
```

### Key Entity Fields:
- **`Watchlist`**:
  - `queries_json`: Exact search query strings preserved verbatim (no lossy truncation or casing).
  - `providers_json`: Selected subset of unauthenticated public collection providers.
  - `domains_json`, `platforms_json`, `entities_json`, `narratives_json`: Structured filtering criteria.
  - `schedule`: `"manual"`, `"hourly"`, `"daily"`, or `"interval_N"`.
  - `status`: Lifecycle state (`NEVER_RUN`, `IDLE`, `RUNNING`, `SUCCESS`, `PARTIAL`, `ERROR`, `DISABLED`).
  - `enabled`: Conservative boolean flag (default: `False`).
- **`WatchlistRun`**:
  - Full cryptographic run identifier (`WLRUN-YYYYMMDDHHMMSS-xxxxxxxx`).
  - Item metrics: `items_discovered`, `items_new`, `items_seen`, `items_updated`, `items_failed`.
  - Scrubbed error log entries.
- **`WatchlistMatch`**:
  - State tracking: `match_state` (`NEW`, `PREVIOUSLY_SEEN`, `UPDATED`).
  - Observation counters: `first_seen_at`, `last_seen_at`, `seen_count`.
  - Content integrity: SHA-256 `content_hash`, `external_id`.

---

## 3. Monitoring Lifecycle & Deterministic Replay

```mermaid
sequenceDiagram
    autonumber
    actor Analyst as Analyst / Scheduler
    participant WS as WatchlistService
    participant Reg as CollectionProviderRegistry
    participant Prov as Collection Providers
    participant Ingest as Deduplication & Reconciler
    participant DB as SQLite Database

    Analyst->>WS: run_watchlist(watchlist_id)
    WS->>DB: Set status = RUNNING, Create WatchlistRun
    loop For each configured Provider
        WS->>Reg: get_provider(key)
        WS->>Prov: collect(query)
        alt Success
            Prov-->>WS: List[CollectionItem]
        else Failure / Timeout
            WS->>WS: Isolate failure, scrub error message
        end
    end
    loop For each CollectionItem
        WS->>Ingest: ingest_collected_item(item)
        Ingest-->>WS: (Document, DocumentAppearance, is_new_doc, is_new_app)
        WS->>DB: Lookup existing WatchlistMatch (watchlist_id, content_hash)
        alt No match found
            WS->>DB: Create WatchlistMatch(match_state="NEW", count=1)
        else Match exists & new appearance
            WS->>DB: Update WatchlistMatch(match_state="UPDATED", count++)
        else Match exists & same appearance
            WS->>DB: Update WatchlistMatch(match_state="PREVIOUSLY_SEEN", count++)
        end
    end
    WS->>DB: Update WatchlistRun & Watchlist(last_run_at, next_run_at, status)
    WS-->>Analyst: WatchlistRun Summary
```

---

## 4. Change Detection States

| State | Definition | Example Scenario |
| :--- | :--- | :--- |
| **`NEW`** | First time this canonical content has been observed by this watchlist. | A new breaking news report or regulatory filing is published for the first time. |
| **`PREVIOUSLY_SEEN`** | The exact content and source appearance have been observed in a previous run. | A subsequent poll retrieves the identical article from the same URL with unchanged text. |
| **`UPDATED`** | The canonical content matches an existing record, but a new appearance (syndication reprint or revised URL) is discovered. | A wire report originally on Reuters is syndicated and reprinted on BBC News or Yahoo News. |

---

## 5. Scheduling Architecture

The watchlist scheduler directly extends `CollectionScheduler` in `app/collection/scheduler.py`:

```python
class CollectionScheduler:
    def get_due_watchlists(self) -> List[Watchlist]:
        ...
    def enable_watchlist_schedule(self, watchlist_id: int, schedule: Optional[str] = None) -> Watchlist:
        ...
    def disable_watchlist_schedule(self, watchlist_id: int) -> Watchlist:
        ...
    def trigger_watchlist_manually(self, watchlist_id: int) -> WatchlistRun:
        ...
    def process_due_watchlists(self) -> List[WatchlistRun]:
        ...
    def process_due_jobs(self, include_watchlists: bool = True) -> List[Union[CollectionRun, WatchlistRun]]:
        ...
```

- **Cron-Safe**: Calling `process_due_jobs()` from an external periodic runner or cron job safely processes due jobs and watchlists without background daemon bloat.
- **Deterministic Next-Run**: Automatically computes `next_run_at = completed_at + delta` upon successful execution.

---

## 6. Security & Evidence Governance

1. **Strict Provenance Boundary**: Raw discovery $\neq$ Validated evidence. Analysts must manually review matches and click **"Promote to Evidence"**, which mints a tamper-evident `EVID-xxxxxx` token and sets `analyst_validated=True`.
2. **Investigation Scoping**: Watchlists can be scoped to a specific investigation or set to global. Discoveries and promotions adhere strictly to the target investigation scope.
3. **Secret Hygiene**: All exception payloads captured during network failures pass through `scrub_secrets()` prior to persisting into `WatchlistRun.errors_json`.
4. **Offline Replay**: Full test coverage operates with isolated mock providers, guaranteeing zero network calls and deterministic replay during automated CI runs.
