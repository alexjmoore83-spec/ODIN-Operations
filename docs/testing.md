# Testing & Verification Guide
### ODIN Operations (Beta v0.1)

## 1. Test Strategy & Architecture

The platform includes a comprehensive, automated test suite built with `pytest`.
All 39 tests run locally in approximately 1.3 seconds without external network dependencies.

```
tests/
├── test_core.py                # Config, logging redaction, SHA-256, safety language audit
├── test_database.py            # SQLAlchemy models, SQLite WAL session, relationship cascades
├── test_ingestion.py           # Normalization, CSV, JSON, and RSS loaders with deduplication
├── test_nlp.py                 # LSA embeddings, keywords, entity extraction, themes, lifecycles
├── test_network.py             # Graph building, centrality, communities, coordination engine
├── test_osint_propagation.py   # Propagation time lags, metadata EXIF, geolocation, archives
├── test_evidence_rag.py        # EVID token provenance, citation audits, local vector search
├── test_ai_agent.py            # MockProvider, Gemini fallback, controlled agent tools
├── test_reporting.py           # 13-section Analyst Report, 8-section Executive Brief, exports
├── test_api.py                 # FastAPI REST API endpoints
└── test_integration.py         # Full 15-step end-to-end workflow verification
```

---

## 2. Running Tests

### 2.1 Complete Test Suite
```bash
python3 -m pytest tests/ -v
```

### 2.2 Running Specific Test Suites
```bash
# Core & Security Tests
pytest tests/test_core.py

# Database & Ingestion Tests
pytest tests/test_database.py tests/test_ingestion.py

# NLP & Lifecycle Tests
pytest tests/test_nlp.py

# Network & Coordination Tests
pytest tests/test_network.py

# End-to-End 15-Step Workflow Integration Test
pytest tests/test_integration.py
```

---

## 3. 15-Step End-to-End Self-Test Execution

The integration test in `tests/test_integration.py` programmatically executes the 15-step workflow specified in Section 43:
1. Initialize test database
2. Ingest multi-platform synthetic records
3. Compute SHA-256 content deduplication
4. Detect emerging themes with measurable velocity
5. Cluster documents into narratives
6. Calculate narrative lifecycle trajectories
7. Construct multi-relational NetworkX graph
8. Calculate centrality measures (Degree, Betweenness, PageRank)
9. Evaluate multi-factor coordination indicators (Text similarity, temporal sync)
10. Generate cross-platform propagation sequence and Sankey structure
11. Mint verified `EVID-xxxxxx` token and inspect provenance
12. Execute AI Analyst Agent question answering with evidence citations
13. Generate 13-section structured Analyst Report
14. Generate 8-section Executive Decision Brief
15. Export results to Markdown, HTML, JSON, and CSV.
