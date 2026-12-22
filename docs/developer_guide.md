# Developer & Engineering Guide
### ODIN Operations (Beta v0.1)

## 1. Development Environment Setup

### 1.1 Requirements
- macOS on Apple Silicon (M1/M2/M3/M4)
- Python 3.11+ (Python 3.14.3 verified)
- `pip` or `uv` package manager

### 1.2 Installation
```bash
git clone <repository_url>
cd odin_operations

python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

---

## 2. Codebase Organization

```
odin_operations/
├── app/
│   ├── api/                    # FastAPI routes and Pydantic schemas
│   ├── core/                   # Settings, logging, and security
│   ├── database/               # SQLAlchemy models and SQLite connection
│   ├── ingestion/              # Data loaders (CSV, JSON, RSS, Document)
│   ├── normalization/          # Text cleaning and timestamp normalization
│   ├── nlp/                    # Embeddings, clustering, keywords, themes
│   ├── network/                # Graph builder, centrality, coordination
│   ├── osint/                  # Metadata, archives, geolocation, validation
│   ├── evidence/               # Provenance, citations, local vector search
│   ├── ai/                     # AI providers and controlled agent
│   ├── reporting/              # Analyst Report and Executive Brief generators
│   └── ui/                     # Streamlit frontend views
├── scripts/                    # Seeding and batch analysis scripts
├── tests/                      # Automated test suite
└── docs/                       # Architectural documentation
```

---

## 3. Extending the Platform

### 3.1 Adding a New Ingestion Connector
Implement a loader module in `app/ingestion/` that returns standardized record dictionaries:
```python
{
    "source_name": "MySource",
    "platform": "my_platform",
    "title": "Article Title",
    "text": "Cleaned article text...",
    "author": "author_handle",
    "url": "https://source.com/item/1",
    "published_at": datetime_utc_object,
    "metadata": {},
}
```
Compute `content_hash = compute_sha256(text)` to enforce deduplication against `Document.content_hash`.

### 3.2 Adding a New AI Provider
Subclass `AIProvider` in `app/ai/base.py`:
```python
from app.ai.base import AIProvider

class EnterpriseAIProvider(AIProvider):
    def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        # Connect to enterprise endpoint
        ...
    def embed(self, texts: List[str]) -> np.ndarray:
        ...
    def analyze(self, query: str, context_documents: List[Dict[str, Any]]) -> str:
        ...
```
Update `get_ai_provider()` in `app/ai/analyst_agent.py` to route to the new provider when selected in `.env`.

---

## 4. Code Standards & Linting
- Formatting: Follow PEP 8 and Black standards.
- Type Hints: Use standard Python typing throughout.
- Neutral Language Audit: Run `app.core.security.audit_analytical_language(text)` on any generated or transformed text to ensure adherence to safety rules.
