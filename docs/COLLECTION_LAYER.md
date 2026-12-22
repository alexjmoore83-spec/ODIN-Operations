# Autonomous Public Collection Layer (Phase 4A)

## 1. Overview and Core Objective

The Autonomous Public Collection Layer transforms the ODIN Operations from a manual URL-entry workflow into an automated discovery and acquisition system:

```
PUBLIC INTERNET
      ↓
COLLECTION LAYER (Discovery & Normalization)
      ↓
INGESTION & RECONCILIATION
      ↓
DOCUMENT (Canonical Content Hash) + DOCUMENT APPEARANCE (Syndication)
      ↓
PROVENANCE / EVIDENCE REPOSITORY
      ↓
COMPUTATIONAL ANALYTICS (Narratives, Networks, Propagation, ACH)
      ↓
AI ASSISTED SYNTHESIS (Grounded & Epistemically Scoped)
      ↓
HUMAN ANALYST (Authoritative Decision-Maker)
```

### Ethical & Analytical Boundaries
- **Discovery and Acquisition Only:** The Collection Layer is an automated retrieval tool, not an intelligence agent.
- **No Autonomous Attribution:** Does not attribute operations or intent.
- **No Adversary Classification:** Does not label individuals, groups, or accounts as adversaries.
- **No Invented Evidence:** Does not fabricate articles, texts, metadata, or URLs.
- **Evidence Distinction:** Discovered materials are ingested as `Document` and `DocumentAppearance` records. They do **not** automatically become analyst-validated evidence (`analyst_validated=True` is never automated).

---

## 2. Non-Negotiable Source Policy

All initial active collectors strictly adhere to the project's zero-auth policy:

$$\text{FREE} + \text{PUBLICLY ACCESSIBLE} + \text{NO ACCOUNT} + \text{NO API KEY} + \text{NO ACCESS CONTROL BYPASS}$$

### Prohibited Operations:
- No bypassing CAPTCHAs, paywalls, or authentication gates.
- No credential harvesting or login automation.
- No private, restricted or non-public information.
- No scraping of platforms that enforce authentication.

---

## 3. Supported Zero-Auth Public Providers (14 Active)

| # | Provider Key | Name | Type | Access Method | Documentation & Capabilities |
|---|---|---|---|---|---|
| 1 | `google_news` | Google News RSS | News Discovery | Unauthenticated RSS | Keyword/phrase query, lang/region filtering, true publisher extraction from `<source>` tag. Snippet only. |
| 2 | `gdelt` | GDELT 2.0 Doc API | Global News | Open REST JSON / RSS | Keyword search, domain filter (`domain:reuters.com`), date range, source country, global coverage. |
| 3 | `rss` | Generic RSS / Atom | Feed Ingestion | Open RSS 2.0 / Atom XML | Reusable collector; dynamic `feed_url` configuration; keyword filtering; no code changes required for new feeds. |
| 4 | `govinfo` | GovInfo Publications | Government Publications | Official RSS Feeds | Federal Register, Congressional Record, Public Laws, and Hearings. Official package links. |
| 5 | `datagov` | Data.gov Catalog | Open Data Catalog | CKAN `package_search` API | Dataset metadata, organizations, notes, downloadable resource links. Metadata only; no bulk corpus downloads. |
| 6 | `sec` | SEC EDGAR Filings | Corporate Disclosures | EFTS Full-Text Search | Compliant User-Agent; strict rate limit ($\le 4\text{ req/s}$); indexes 10-K, 8-K, 13-F filings and accessions. |
| 7 | `wayback` | Wayback Machine CDX | Web Archive | Internet Archive CDX API | URL capture history, timestamps, original URLs, SHA-1 digests. Explicitly flagged as historical captures. |
| 8 | `commoncrawl` | Common Crawl Index | Web Archive Index | CDX Index Search | WARC segment pointers, offsets, digests. Strictly metadata index; does not download bulk crawl corpus. |
| 9 | `noaa` | NOAA Weather Alerts | Environmental Alerts | Open REST GeoJSON | Active marine warnings, gale advisories, meteorological events matching query keywords. |
| 10 | `usgs` | USGS ScienceBase | Scientific Catalog | ScienceBase REST Catalog | Geological, bathymetric, and research catalog records with links and publication dates. |
| 11 | `fred` | FRED Economic Data | Macroeconomics | St. Louis Fed Research Feeds | Open public economic releases. Rest API marked optional if API key is unconfigured. |
| 12 | `worldbank` | World Bank Open Data | Global Development | Open REST JSON API | International logistics, maritime trade indicators, and economic metrics across countries. |
| 13 | `nasa` | NASA Technical Reports | Aerospace Research | NTRS Citations Search API | Technical reports, spaceborne SAR telemetry papers, and scientific publication citations. |
| 14 | `bluesky` | Bluesky Public Posts | Social Microblog | Public AT Protocol Search | Dynamic unauthenticated endpoint detection; gracefully reports `AUTH_REQUIRED` if restricted. |

---

## 4. Optional / Restricted Connectors

The following platforms are explicitly categorized as **Optional / Future Connectors** and are **not** enabled for unauthenticated collection:
- **X / Twitter** (`x_twitter`)
- **Reddit** (`reddit`)
- **Telegram** (`telegram`)
- **Facebook** (`facebook`)
- **Instagram** (`instagram`)
- **LinkedIn** (`linkedin`)
- **TikTok** (`tiktok`)

**Rationale:** These services enforce authentication, API keys, or developer approval. In compliance with the project's ethical source policy, scraping around their access controls is strictly prohibited. Their classes inherit from `CollectionProvider` and return status `AUTH_REQUIRED`.

---

## 5. Deduplication & Ingestion Architecture

The collection pipeline integrates directly with the existing `Document` + `DocumentAppearance` schema:

1. **Idempotent 2-Step Ingestion:**
   - **Canonical Content Identity:** SHA-256 hash computed over normalized record text.
   - **Canonical Document:** Found or created once per unique content hash.
   - **DocumentAppearance Record:** Created for every unique source/URL appearance of that content.
2. **Syndication Corroboration Bounding:**
   - $N$ identical wire republishings across $N$ domains resolve to 1 canonical Document and $N$ appearances.
   - Preserves chronological propagation lags and prevents false corroboration multiplication.
3. **Provenance Integrity:**
   - Document appearance metadata records `collection_provider`, `collection_method`, `external_id`, `query`, and `investigation_id`.

---

## 6. Rate Limiting, Failure Isolation, and Scheduling

* **Rate Limiting:**
  - Token-free polite interval timer per provider (default 1.0s, SEC EDGAR configured at 0.25s).
  - Exponential backoff ($2\times$ up to $32\times$) triggered automatically on HTTP 429.
* **Failure Isolation:**
  - In `CollectionOrchestrator`, every provider execution is wrapped in an isolated exception handler.
  - A failure or timeout in one provider (e.g. GDELT or Bluesky) will **never** interrupt or abort discovery across other providers.
* **CollectionRun Auditing:**
  - Every run generates an immutable database audit record (`CollectionRun`) detailing:
    - `run_id`, `job_id`, `started_at`, `completed_at`, `status`
    - `items_discovered`, `items_new`, `items_duplicate`, `items_failed`
    - `duration_seconds`, sanitized `errors` list (zero secret leakage).
* **Scheduling:**
  - Manual execution is authoritative, deterministic, and immediate.
  - Recurring schedules (`hourly`, `daily`, `interval_N`) are **disabled by default** (`enabled=False`), requiring explicit analyst activation.

---

## 7. Investigation Integration & Evidence Promotion

1. **Investigation-Aware Jobs:**
   - Collection jobs can be attached to an active `Investigation` (`investigation_id`).
   - Discovered items retain the investigation scope in appearance metadata.
2. **Evidence Promotion Workflow:**
   - Ingested records appear in the collection inspector.
   - Analysts promote specific relevant documents to the Evidence Dossier via one-click promotion, issuing canonical `EVID-xxxxxx` identifiers via `create_evidence_item()`.
   - The platform never marks evidence as analyst-validated without explicit human verification.
