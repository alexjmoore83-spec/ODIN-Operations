# AI Analyst Agent & Controlled Tool Architecture
### ODIN Operations (Beta v0.1)

## 1. Controlled Tool Interface Design

The AI Analyst Agent does not execute raw SQL or manipulate backend database tables directly. All interactions are strictly constrained to 9 audited analytical tools:

```
USER QUESTION
     ↓
DETERMINE REQUIRED DATA
     ↓
CALL ANALYTIC TOOLS
     ↓
RETRIEVE EVIDENCE
     ↓
SYNTHESIZE GROUNDED RESPONSE
     ↓
CITE EVIDENCE [EVID-xxxxxx]
     ↓
STATE UNCERTAINTY & LIMITATIONS
     ↓
RETURN ANSWER TO ANALYST
```

---

## 2. Tool Registry Specification

| Tool Name | Parameters | Output | Description |
|---|---|---|---|
| `search_documents` | `query: str`, `limit: int` | `List[DocumentChunk]` | Vector semantic retrieval + keyword search over indexed documents. |
| `search_narratives` | `query: str` | `List[NarrativeSummary]` | Queries active narrative clusters, status, and document counts. |
| `get_narrative_timeline` | `narrative_id: int` | `Dict[Lifecycle]` | Calculates lifecycle phases, velocity, and peak volume over time. |
| `get_network` | `min_weight: int` | `Dict[Topology]` | Computes graph summary, edge counts, and bridging nodes. |
| `get_centrality` | `top_k: int` | `List[NodeMetrics]` | Returns nodes ranked by betweenness, degree, and PageRank. |
| `get_related_entities` | `entity_name: str` | `List[Relationship]` | Queries co-occurrences and linked entities. |
| `get_evidence` | `evidence_id: str` | `Dict[Provenance]` | Retrieves primary document, author, platform, and SHA-256 hash. |
| `compare_narratives` | `id1: int`, `id2: int` | `Dict[Comparison]` | Compares volume curves, velocity, and platform distributions. |
| `get_propagation` | `narrative_id: int` | `Dict[Sequence]` | Evaluates chronological platform sequence and time lag. |

---

## 3. Neutral Analytical System Prompt

The agent is governed by the system prompt specified in Section 22:
- **Never invent evidence**.
- **Distinguish observed facts, calculated metrics, analytical inference, hypotheses, and uncertainty**.
- **Do not classify people as adversaries, foreign agents, terrorists, bots, or malicious actors**.
- **Describe observable behavioral indicators (e.g. 'coordination indicators detected') and require human validation**.
- **Cite underlying evidence tokens (`[EVID-xxxxxx]`) for all substantive claims**.
- **State collection limitations and alternative explanations**.
- **Human analyst retains ultimate responsibility**.

---

## 4. Providers & Offline Capabilities

1. **`MockProvider`**: Complete offline deterministic mode. Matches query keywords to context documents, extracts real `EVID-xxxxxx` citations, formats analytical sections, and provides alternative hypotheses without any external network calls.
2. **`GeminiProvider`**: REST integration with Google Gemini 2.5/3 models with automatic failover to `MockProvider`.
3. **`LocalGemmaProvider`**: Local open-weights model inference on Apple Silicon MPS via HuggingFace `pipeline`.
