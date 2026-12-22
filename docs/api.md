# REST API Specification
### ODIN Operations (Beta v0.1)

Base URL: `http://127.0.0.1:8000/api`

Interactive Swagger Docs: `http://127.0.0.1:8000/docs`

---

## 1. System Endpoints

### `GET /api/health`
Returns system status, active AI provider, and database record metrics.

**Response (200 OK):**
```json
{
  "status": "healthy",
  "app_name": "ODIN Operations",
  "version": "0.1.0",
  "ai_provider": "mock",
  "document_count": 10500,
  "narrative_count": 5,
  "evidence_count": 8
}
```

---

## 2. Ingestion & Document Endpoints

### `GET /api/documents`
List indexed documents with optional filtering.

**Parameters:**
- `limit` (int, default=50): Max items to return.
- `platform` (string, optional): Filter by platform name.
- `author` (string, optional): Filter by author handle.

**Response (200 OK):**
```json
[
  {
    "id": 1,
    "title": "Narrative A Briefing #1",
    "author": "synth_actor_042",
    "platform": "synth_forum",
    "url": "https://synth_forum.synth/item/1",
    "published_at": "2026-09-02T14:32:00+00:00",
    "content_hash": "2af358b6...",
    "text_preview": "Reports from Rotterdam dock terminal indicate severe container backlog..."
  }
]
```

---

## 3. Analytics Endpoints

### `GET /api/narratives`
List all detected narratives with volume, peak dates, and lifecycle phases.

### `GET /api/themes`
Compute emerging themes based on 72-hour volume velocity, acceleration, and cross-platform spread.

### `GET /api/network`
Generate NetworkX graph nodes, edges, betweenness centrality, and community partitions.

### `GET /api/coordination`
Evaluate multi-factor coordination indicators (text similarity, temporal synchronization, shared URLs, common hashtags).

### `GET /api/propagation`
Calculate chronological appearance sequence, time delays from origin platform, and Sankey flow links.

---

## 4. Evidence & AI Endpoints

### `GET /api/evidence/{evidence_id}`
Retrieve full cryptographic provenance for a verified evidence token (`EVID-xxxxxx`).

### `POST /api/ai/query`
Execute controlled tool-calling AI Analyst agent against platform data.

**Request Body:**
```json
{
  "question": "What evidence exists regarding subsea cable disruptions?"
}
```

**Response (200 OK):**
```json
{
  "question": "What evidence exists regarding subsea cable disruptions?",
  "tool_used": "search_documents",
  "synthesis": "### Evidence-Based Analytical Synthesis...",
  "retrieved_evidence_count": 4
}
```

### `POST /api/reports/analyst`
Generate a 19-section structured Analyst Report for an investigation (13 canonical sections + 6 information-integrity sections).

### `POST /api/reports/executive`
Generate an 8-section Executive Brief for an investigation.


---

## 5. Information Integrity Endpoints

All routes are under `/api/integrity`, require a bearer session, and enforce investigation scope.
Full method/path catalogue: [INTEGRITY_ANALYSIS.md](INTEGRITY_ANALYSIS.md) §6.

| Area | Representative routes |
|---|---|
| Coverage | `GET /investigations/{id}/overview` |
| Extraction | `POST /investigations/{id}/analyze`, `POST /investigations/{id}/documents/{doc_id}/analyze` |
| Language | `GET /investigations/{id}/languages`, `POST /investigations/{id}/documents/{doc_id}/language[/correct]` |
| Claims | `GET /investigations/{id}/claims`, `GET /claims/{id}`, `POST /claims/{id}/evidence`, `POST /claims/{id}/review` |
| Framing | `GET /framing/taxonomy`, `GET /investigations/{id}/frames`, `POST /frames/{id}/review`, `GET /investigations/{id}/repetition` |
| Cross-language | `POST /investigations/{id}/clusters/build`, `GET /investigations/{id}/clusters`, `POST /clusters/{id}/review`, `POST /clusters/{id}/promote` |
| Provenance/origin | `POST /investigations/{id}/provenance/build`, `GET /investigations/{id}/provenance`, `POST /origin/compute`, `GET /origin`, `POST /origin/research` |
| Attribution | `GET /attribution/relationship-types`, `POST /investigations/{id}/attribution`, `POST /attribution/{id}/evidence`, `POST /attribution/{id}/reassess`, `POST /attribution/{id}/review` |
| Audience | `GET /investigations/{id}/audience/distribution`, `GET/POST /investigations/{id}/audience` |
| History | `GET /investigations/{id}/revisions` |

Error mapping: 400 validation/business rule; 401 no/invalid bearer session; 403 case access denied; 404 case or object not found; 422 request-shape error.
