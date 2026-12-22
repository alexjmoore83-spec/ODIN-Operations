# System Architecture Specification
### ODIN Operations (Beta v0.1)

---

## 1. Architectural Principles

The platform follows a strict evidence-first and analyst-support design:
$$\text{DATA} \longrightarrow \text{COMPUTATION} \longrightarrow \text{ANALYTICAL CONTEXT BUILDER} \longrightarrow \text{AI GATEWAY} \longrightarrow \text{HUMAN ANALYST}$$

- **Analyst-Assistance, Not Autonomous Decision-Making**: The system provides structured intelligence analysis tools to augment human researchers. It does not make autonomous operational decisions, take automated actions, or label individuals pejoratively.
- **Provider-Agnostic, Zero-Weight Core**: The core analytical platform operates 100% deterministically without requiring large language model weights, embedding model downloads, PyTorch, Transformers, MLX, or local neural runtimes.
- **AI as an Optional Synthesis Layer**: AI is an optional external synthesis service. The platform functions completely offline with `AI_PROVIDER = mock` and zero external API keys.
- **Strict Evidence Grounding & 4-Part Analytical Taxonomy**: All AI and analytical assessments strictly delineate:
  1. `OBSERVED`: Primary empirical evidence anchored to verifiable `[EVID-xxxxxx]` tokens.
  2. `COMPUTED`: Deterministic algorithmic metrics (graph centrality, velocity, propagation lags, Jaccard similarity).
  3. `INTERPRETED`: Probabilistic analytical hypotheses and plausible alternative explanations.
  4. `NOT ESTABLISHED`: Epistemic collection boundaries, gaps, uncertainties, and mandatory analyst review.
- **Provenance & Anti-Hallucination**: The system cryptographically audits generated text against the underlying SQLite database using SHA-256 hashes and explicit token lookups. Phantom or hallucinated tokens are flagged immediately.
- **Hardware Optimization**: Built specifically for local execution on Apple Silicon (M4 / ARM64, 24 GB RAM, macOS) using vectorized NumPy, scikit-learn, NetworkX, and SQLite WAL mode.
- **Compliance & Data Boundary**: Built strictly for open-source and synthetic data. No restricted, non-public or proprietary data is used or required.

---

## 2. Layered Architecture Diagram

```mermaid
flowchart TD
    subgraph Ingestion ["1. Multi-Format Ingestion & Normalization"]
        I1["CSV / JSON / RSS / Plain Text / HTML / Synthetic Streams"] --> N1["Unicode NFKC & HTML Tag Stripper"]
        N1 --> N2["Timezone-Aware UTC Normalizer"]
        N2 --> N3["SHA-256 Deduplication & Appearance Reconciler"]
    end

    subgraph Storage ["2. Persistence & Cryptographic Provenance"]
        N3 --> DB[("SQLite Database (WAL Mode)\n13 Relational Entities")]
        DB --> DA["Document Appearances (1:N Syndication)"]
        DB --> EVID["Cryptographic Evidence Registry\n(EVID-xxxxxx)"]
    end

    subgraph Analytics ["3. Deterministic Analytics Engine (Zero LLM Required)"]
        DB --> C1["Thematic NLP & Keyword Analysis\nTF-IDF & Lexical Overlap"]
        DB --> C2["NetworkX Multi-Relational Graph\nCentrality & Modularity Communities"]
        DB --> C3["Coordination Pattern Analysis\nJaccard Index & Temporal Sync"]
        DB --> C4["Cross-Platform Propagation\nSequence, Lags & Sankey Flows"]
        DA --> C4
    end

    subgraph ContextBuilder ["4. Deterministic Analytical Context Builder"]
        C1 --> ACB["Analytical Context Builder\n(app.ai.context_builder)"]
        C2 --> ACB
        C3 --> ACB
        C4 --> ACB
        EVID --> ACB
        DB --> ACB
        ACB --> PROMPT["Bounded 4-Part Analytical Context & Prompt"]
    end

    subgraph Gateway ["5. Multi-Provider AI Gateway & Synthesis"]
        PROMPT --> GW["AI Provider Gateway\n(app.ai.gateway)"]
        GW --> P1["MockProvider\n(Default / 100% Offline)"]
        GW --> P2["Google Gemini API\n(REST via httpx)"]
        GW --> P3["OpenRouter API\n(OpenAI-Compatible)"]
        GW --> P4["Ollama Cloud / Remote API\n(OpenAI-Compatible)"]
        GW --> P5["Generic OpenAI-Compatible\n(vLLM / Groq / Local)"]
        GW --> P6["NVIDIA NIM / API\n(OpenAI-Compatible)"]
        GW --> AUDIT["Citation Validation & Provenance Audit\n(app.evidence.citations)"]
    end

    subgraph Presentation ["6. Analyst Workspace Layer"]
        Analytics --> ST["Streamlit UI (Multi-Panel Workspace & Standalone Views)"]
        AUDIT --> ST
        ST --> REP["Structured Intelligence Production\n(Markdown, JSON, CSV Exports)"]
        ST --> SETT["Provider Settings & Connectivity UI"]
    end
```

---

## 3. Subsystem Breakdown

### 3.1 Normalization, Deduplication, and Appearance Decoupling
- **Text Normalizer** (`app.normalization.text_cleaner`): Normalizes Unicode NFKC, unescapes HTML entities, strips tags, and extracts URLs, hashtags, and mentions.
- **Timestamp Normalizer** (`app.normalization.timestamp_normalizer`): Converts arbitrary date representations into timezone-aware UTC `datetime` objects.
- **Content Hashing & Appearance Reconciliation** (`app.ingestion.reconciler`): Decouples Content Identity (`Document.content_hash` UNIQUE) from Source Appearance (`DocumentAppearance` 1-to-$N$). All loaders follow an idempotent 2-step insert pattern:
  1. Calculate canonical content hash.
  2. Find or create the canonical `Document`.
  3. Create or reconcile the `DocumentAppearance` record.
  Duplicate replays create 0 duplicate appearances; cross-source syndication creates separate appearances while keeping `corroboration_credit = 1`.

### 3.2 Computational Analytics Engine (Zero Neural Model Files)
- **Thematic Keyword & Volume Engine** (`app.nlp`): Deterministic keyword co-occurrence, TF-IDF n-grams, volume velocity, acceleration, and cross-platform spread.
- **Syndication-Aware Analytics** (`app.nlp.syndication`): Evaluates content identity clusters across appearances, tracking publication timestamps, earliest vs. subsequent appearances, and propagation lags without artificial corroboration inflation.
- **Network Engine** (`app.network`): Multi-relational graph modeling accounts, hashtags, and domains. Computes degree, betweenness, closeness, eigenvector centrality, PageRank, and Louvain modularity communities.
- **Coordination Engine** (`app.network.coordination`): Multi-factor assessment:
  - Text similarity (Jaccard $\ge 0.80$)
  - Temporal synchronization ($\Delta t \le 300\text{s}$)
  - Shared URLs and hashtags
  - Outputs transparent ratings (`HIGH`/`MEDIUM`/`LOW`) and strictly avoids categorical pejorative labeling.
- **Propagation Engine** (`app.network.propagation`): Chronological sequence tracking, time lags from origin platform, and Sankey transition flows across documents and appearances. Enforces epistemic boundary: propagation sequence $\ne$ causality.

### 3.3 Deterministic Analytical Context Builder
Located in `app/ai/context_builder.py`:
- Bounded aggregation of primary source records, candidate `EVID-xxxxxx` tokens, narrative lifecycle stages, network centrality bridging nodes, coordination indicators, cross-platform propagation sequences, and prior investigation findings.
- Enforces strict upper bounds on document count and excerpt length to prevent prompt bloat and uncontrolled data leakage.
- Intercepts adversarial prompts (instructions to invent sources, overstate certainty, or classify entities as hostile actors) and injects mandatory analytical governance disclosures.

### 3.4 Multi-Provider AI Gateway
Located in `app/ai/gateway.py`:
- **Provider Abstraction** (`app.ai.base.AIProvider`): Lightweight unified interface (`generate()`, `analyze()`, `connection_test()`) powered solely by standard `httpx`.
- **Supported Providers**:
  1. `MockProvider`: Default built-in offline synthesis. Requires zero keys or network access. Strictly cites genuine `EVID-xxxxxx` tokens from the context and emits structured 4-part taxonomy sections.
  2. `GeminiProvider`: Direct REST interface to Google Gemini 2.5/3.x models without proprietary heavy SDKs.
  3. `OpenRouter`: OpenAI-compatible endpoint supporting OpenRouter model routing and attribution headers.
  4. `Ollama Cloud`: Remote endpoint supporting hosted or cloud Ollama instances.
  5. `Generic OpenAI-Compatible`: Configurable base URL, API key, model name, and custom headers supporting vLLM, Groq, LiteLLM, or proprietary endpoints.
  6. `NvidiaProvider`: Official OpenAI-compatible endpoint for NVIDIA NIM models with reasoning tag sanitization.
- **Routing Policies**:
  - `fallback` (default): Attempts configured providers in user-defined priority order; automatically catches timeouts (HTTP 408), authentication errors (HTTP 401/403), rate limits (HTTP 429), and server faults (HTTP 500/502/503), gracefully falling back to `MockProvider`.
  - `automatic`: Selects the highest-priority enabled external provider with valid credentials, falling back to Mock if unreachable.
  - `specific`: Strictly routes to the designated provider without silent fallback. Operational failures return clear error diagnostics.
- **Secret Hygiene & Security**: API keys are masked in the UI (`type="password"`), excluded from logs and exception messages, and never returned in synthesis metadata or telemetry dictionaries.

### 3.5 Structured Analysis of Competing Hypotheses (ACH) & Counterfactual Analysis
- **Core Engine** (`app.investigations.ach`): Implements deterministic Richards Heuer ACH methodology:
  - Distinguishes 4 discrete evaluation states: `CONSISTENT`, `INCONSISTENT`, `NEUTRAL`, and `NOT_ESTABLISHED`.
  - Unassessed matrix cells are tracked as explicit data gaps (never silently converted to `NEUTRAL`).
  - Primary ranking minimizes inconsistency $\sum w(e) \cdot \mathbb{I}(\text{INCONSISTENT})$; secondary ranking maximizes diagnostic balance ($C - I$).
  - Evaluates discriminatory power per evidence item: `HIGHLY DIAGNOSTIC` (contains both `CONSISTENT` and `INCONSISTENT`), `MODERATELY DIAGNOSTIC`, and `NON-DIAGNOSTIC`.
  - Mandatory disclosure enforced: *"ACH ranking reflects mathematical consistency with logged evidence items and does NOT represent statistical probability or objective ground truth."*
- **Investigation Scoping & Syndication Protection**:
  - Evaluations enforce `Evidence.investigation_id == Hypothesis.investigation_id`; cross-case evaluations fail safely with rollback.
  - Evaluations operate at the `Evidence` entity level; multiple syndicated `DocumentAppearance` records never multiply evidence weight.
- **AI Counterfactual & Suggestion Bounds** (`app.ai.counterfactual`):
  - Generates hypothetical observable indicators: *"If Hypothesis H were true, what would we observe?"*
  - Deterministically compares indicators against authorized investigation evidence, classifying them strictly as `OBSERVED`, `CONTRADICTED`, or `NOT_ESTABLISHED` (unobserved data gaps).
  - All AI evaluations and hypothesis suggestions are tagged as `is_ai_suggested=True, analyst_validated=False` and excluded from authoritative scoring until approved by a human analyst.

### 3.6 Portable Investigation Case Bundles & Cryptographic Integrity (.odin-case)
Located in `app/cases/`:
- **Portable Package Architecture**: Self-contained ZIP archives (`.odin-case`) enabling analyst-to-analyst and station-to-station transfer of complete analytical investigations.
- **State Preservation**:
  - Full investigation metadata, status, research question, and timestamps.
  - Canonical `Document` records identified by unique SHA-256 `content_hash`.
  - Complete syndication tree (`DocumentAppearance`) preserving platform origins, republication timelines, and metadata without corroboration inflation.
  - Cryptographic evidence tokens (`EVID-xxxxxx`), excerpts, notes, and provenance links.
  - Full ACH hypothesis state, diagnostic weights, evaluations, and AI validation flags (`is_ai_suggested`, `analyst_validated`).
  - Human-validated findings and multi-relational entity linkages.
- **Cryptographic Verification & Deterministic Root Hash**:
  - Every individual JSON data file is hashed with SHA-256 and tracked in `manifest.json` / `integrity.json`.
  - Deterministic Root Hash: Computed across canonical lines `filename:sha256\n` for all core data files sorted lexicographically. Excludes volatile package metadata (such as export timestamps), guaranteeing identical content-derived roots across round-trip exports.
  - Strict tamper detection: Any modification, corruption, truncation, or unexpected file injection triggers immediate rejection.
- **Defensive Unpacking & Security Hardening**:
  - Safe ZIP extraction prevents directory traversal attacks (`../`, absolute paths, symlinks).
  - Decompression bomb protection: Enforces per-file maximums (100 MB) and aggregate uncompressed package limits (500 MB).
  - Strict file whitelist: Rejects packages containing unapproved files, executables, or hidden entries.
  - Identity collision & conflict defenses: Detects existing investigations with matching titles and aborts unless explicitly disambiguated.
  - EVID cross-investigation conflict protection: Verifies existing global EVID tokens; aborts if an evidence token is already attached to a different local investigation.
  - Full transactional atomicity: Ingestion occurs inside a single database transaction. Any validation failure, hash mismatch, or database constraint triggers a complete rollback with zero orphaned records.
  - Secret & credential hygiene: Exporters actively scrub credentials, environment keys, and sensitive tokens from package payloads.

### 3.7 Autonomous Public Collection Layer (Phase 4A)
Located in `app/collection/`:
- **Core Paradigm Shift**:
  - Shifts analytical workflow from manual analyst copying to automated discovery and acquisition across open public sources.
  - Architecture: $\text{Public Internet} \rightarrow \text{Collection Layer} \rightarrow \text{Ingestion Reconciler} \rightarrow \text{Document} + \text{DocumentAppearance} \rightarrow \text{Evidence / Provenance} \rightarrow \text{Analytics} \rightarrow \text{Human Analyst}$.
- **Zero-Auth Source Policy**:
  - Non-negotiable policy: FREE + PUBLICLY ACCESSIBLE + NO ACCOUNT + NO API KEY + NO BYPASSING ACCESS CONTROLS.
  - Platforms requiring credentials, authentication, or developer approval (X/Twitter, Reddit, Telegram, Meta, LinkedIn, TikTok) are strictly isolated as optional future connectors returning `AUTH_REQUIRED`. Scraping around access controls is strictly prohibited.
- **Provider Inventory (14 Zero-Auth Sources)**:
  - News Discovery: Google News RSS (true publisher extraction), GDELT 2.0 Doc API (global multi-lingual media monitoring), Generic RSS/Atom (reusable feed polling).
  - Government & Open Data: GovInfo (Federal Register, Congressional Record, Public Laws), Data.gov (CKAN catalog search for federal datasets), SEC EDGAR (compliant rate-limited public corporate filing search).
  - Web Archives: Wayback Machine CDX (historical capture verification), Common Crawl Index (WARC segment and digest index lookup).
  - Scientific & Environmental: NOAA (active weather and marine hazard alerts), USGS ScienceBase (scientific and bathymetric catalog), FRED (public economic releases), World Bank Open Data (macroeconomic indicators and trade logistics), NASA NTRS (technical reports and satellite papers).
  - Social Microblog: Bluesky AT Protocol (dynamic unauthenticated public post search; graceful fallback on access restrictions).
- **Deduplication & Provenance Integration**:
  - Direct integration with 2-step idempotent reconciler (`ingest_or_reconcile_record`):
    - Identical content + identical source URL $\rightarrow$ 1 Document + 1 Appearance.
    - Identical content + different source URL $\rightarrow$ 1 Document + $N$ Appearances (syndication).
    - Different content $\rightarrow$ separate canonical Document.
  - Discovered materials are ingested as catalog documents; they do **not** automatically become validated evidence. Analysts manually promote relevant records to the Evidence Dossier with `EVID-xxxxxx` tokens.
- **Resilience & Governance**:
  - Multi-provider orchestrator with complete failure isolation: failure of one provider never crashes collection across remaining providers.
  - Polite token-free rate limiting with exponential backoff on HTTP 429.
  - Automated secret scrubbing on error logs and collection run summaries.
  - Scheduling conservative default: recurring jobs are disabled by default (`enabled=False`).

### 3.8 Persistent Watchlists & Continuous Monitoring (Phase 4B)
Located in `app/watchlists/`:
- **Continuous Monitoring Paradigm**:
  - Extends public discovery into persistent, analyst-governed monitoring profiles.
  - Pipeline: $\text{Public Internet} \rightarrow \text{Collection} \rightarrow \text{Watchlist} \rightarrow \text{Scheduled Collection} \rightarrow \text{Reconciliation} \rightarrow \text{Change Detection Inputs} \rightarrow \text{Evidence / Analytics} \rightarrow \text{Human Analyst}$.
- **Persistent State Models**:
  - `Watchlist`: Persistent profiles containing exact target queries, provider selections, domain/entity/narrative filters, and conservative scheduling.
  - `WatchlistRun`: Full cryptographic execution record auditing items discovered, new, seen, updated, and failed.
  - `WatchlistMatch`: Persistent match state tracking `NEW`, `PREVIOUSLY_SEEN`, and `UPDATED` classifications, observation counters, and SHA-256 content hashes.
- **Change Detection Classification**:
  - `NEW`: First observation of canonical content and external identity.
  - `PREVIOUSLY_SEEN`: Identical content and appearance already observed in a prior monitoring run.
  - `UPDATED`: Identical content observed with a new appearance (e.g. syndication republication, modified timestamp, revised source URL).
- **Syndication-Aware Integrity**:
  - Corroboration is never falsely inflated by syndicated content reprints.
  - Identical wire texts link to the canonical `Document` via `DocumentAppearance` and register as `UPDATED` appearances rather than creating duplicate canonical records.
- **Scheduling Discipline & Governance**:
  - Recurring execution is strictly disabled by default (`enabled=False`).
  - Safe, deterministic execution via `CollectionScheduler.process_due_jobs()`. Zero unmanaged background daemon threads.
- **Evidence Boundary**:
  - Raw continuous discoveries do not automatically become validated evidence or receive `analyst_validated=True`.
  - Analysts explicitly promote relevant matches to the Evidence Dossier with `EVID-xxxxxx` tokens.

### 3.9 Minimal Deterministic Change Detection (Phase 4C)
Located in `app/change_detection/`:
- **Architecture**:
  $$\text{Watchlist} \longrightarrow \text{Collection} \longrightarrow \text{Watchlist Matches} \longrightarrow \text{Baseline Comparison} \longrightarrow \text{Change Detection} \longrightarrow \text{Analyst Review} \longrightarrow \text{Optional AI Explanation}$$
- **Core Deterministic Signals**:
  1. `VOLUME_SPIKE`: Mathematically verified surge in collected volume ($\ge 2.0\times$ baseline, $\ge 3$ items diff).
  2. `NEW_SOURCE`: Previously unseen source domains/publishers appearing in watchlist matches.
  3. `NEW_ENTITY`: Newly observed named entities (accounts, locations, organizations) via deterministic gazetteer & regex extraction.
  4. `PLATFORM_SHIFT`: Significant platform share shift ($\ge 25.0\%$ percentage points) in match distribution.
  5. `NARRATIVE_ACTIVITY`: Surge in documents associated with an established narrative ($\ge 2$ docs, $\ge 2.0\times$ baseline).
  6. `CONTENT_UPDATE`: Content revision or syndication republication tracked via `match_state == 'UPDATED'`.
- **Epistemic Invariant**:
  - Every signal is strictly **COMPUTED**.
  - System never automatically infers intent, coordination, attribution, maliciousness, bot activity, responsibility, or causality.
- **Analyst Sovereignty & Grounded AI**:
  - Detections are managed through simple lifecycle statuses (`NEW`, `REVIEWED`, `DISMISSED`).
  - Detections never create validated evidence automatically.
  - Optional AI explanation preserves the 4-part analytical structure (`OBSERVED`, `COMPUTED`, `INTERPRETED`, `NOT ESTABLISHED`) without inventing evidence tokens.

### 3.10 Multilingual OSINT Support & Source Preservation (Phase 4D)
Located in `app/translation/`:
- **Architecture**:
  $$\text{Public Source} \longrightarrow \text{Original Text (Authoritative)} \longrightarrow \text{Language Detection} \longrightarrow \text{Translation Layer} \longrightarrow \text{Original + English Translation} \longrightarrow \text{Evidence / AI} \longrightarrow \text{Human Analyst}$$
- **Core Invariant: Original-Language Primacy**:
  - Original text is immutable and authoritative ground truth (`Document.text`). It is never overwritten or replaced.
  - Machine translation is strictly **COMPUTED / DERIVED** and persisted in the separate `DocumentTranslation` model with full cryptographic provenance (`original_text_hash`, `translated_text_hash`).
- **Supported Target Languages**:
  1. Russian (`ru`)
  2. Simplified Chinese (`zh`)
  3. Arabic (`ar`)
  4. Persian / Farsi (`fa`)
  5. Dari (`prs`) / Undifferentiated Persian-Dari (`fa/prs`)
  6. Turkish (`tr`)
  Pivot/target language: English (`en`).
- **Epistemic Dari/Persian Safeguard**:
  - Dari and Persian share the Perso-Arabic alphabet and formal grammar.
  - Afghan lexical markers (`پوهنتون`, `ولسوالی`, `افغانی`) classify as `prs`; Iranian markers (`ایران`, `تهران`, `تومان`) classify as `fa`.
  - In the absence of distinguishing regional markers, text is labelled as `fa/prs` (undifferentiated) to avoid speculative attribution.
- **Provider-Agnostic Interface**:
  - `BaseTranslationProvider` abstraction supporting Google Gemini, OpenRouter / OpenAI-Compatible, Ollama, and offline `MockProvider`.
  - Inherits existing platform credentials with zero new API keys and zero credential leakage.
- **Fault-Tolerant Collection Hook**:
  - Ingestion and continuous collection continue uninterrupted if a translation provider is offline or fails (`TRANSLATION_UNAVAILABLE` / `TRANSLATION_FAILED`).
- **Evidence Boundary & AI Context**:
  - Translations do not create raw evidence records or mint `EVID` tokens.
  - AI synthesis clearly demarcates `ORIGINAL SOURCE TEXT` and `MACHINE TRANSLATION`.
  - English translations are searchable in RAG without corrupting original-text retrieval.
- **Frozen UI Preservation**:
  - Compact `ORIGINAL | TRANSLATION | SIDE-BY-SIDE` toggle with RTL styling for Arabic, Persian, and Dari without modifying theme or global layout.

