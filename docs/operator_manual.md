# Operator & Deployment Manual
### ODIN Operations (Beta v0.1)

---

## 1. Quick Start & Execution

### 1.1 Prerequisites
- **Operating System:** macOS (Apple Silicon M-series recommended) or Linux
- **Python Version:** Python 3.14 (or Python 3.11+)
- **RAM:** Minimum 8 GB (24 GB recommended for 50,000+ documents)
- **External Dependencies:** Zero required. No Docker, no heavy vector DB, no CUDA, no PyTorch.

### 1.2 Installation & Setup
From the repository root:
```bash
# 1. Install dependencies
pip install -e .

# 2. Seed synthetic demonstration dataset (10,500 documents across 5 narratives)
python3 scripts/seed_demo_data.py

# 3. Launch the Streamlit Intelligence Dashboard
streamlit run app/main.py
```
The dashboard will open automatically at `http://localhost:8501`.

### 1.3 Running the FastAPI REST Backend
To run the headless REST API service:
```bash
uvicorn app.api_app:api_app --host 127.0.0.1 --port 8000
```
Interactive OpenAPI documentation is available at `http://127.0.0.1:8000/docs`.

---

## 2. Multi-Provider AI Configuration

The platform supports 5 AI provider modes. When no API keys are provided, the platform automatically defaults to **MockProvider**, operating 100% offline with zero external network dependencies.

### 2.1 Provider Environment Variables
Create or edit a `.env` file in the project root:

```bash
# Global Routing Policy: fallback (default), automatic, specific
AI_ROUTING_MODE=fallback
AI_PROVIDER=mock

# 1. Google Gemini API
GEMINI_ENABLED=false
GEMINI_PRIORITY=1
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.5-flash
GEMINI_TIMEOUT=30.0
GEMINI_TEMPERATURE=0.2
GEMINI_MAX_TOKENS=2048

# 2. OpenRouter API
OPENROUTER_ENABLED=false
OPENROUTER_PRIORITY=2
OPENROUTER_API_KEY=your_openrouter_api_key_here
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
OPENROUTER_MODEL=meta-llama/llama-3.3-70b-instruct
OPENROUTER_TIMEOUT=30.0
OPENROUTER_TEMPERATURE=0.2
OPENROUTER_MAX_TOKENS=2048

# 3. Ollama Cloud / Remote API
OLLAMA_CLOUD_ENABLED=false
OLLAMA_CLOUD_PRIORITY=3
OLLAMA_CLOUD_API_KEY=optional_api_key
OLLAMA_CLOUD_BASE_URL=https://ollama.internal.cloud/v1
OLLAMA_CLOUD_MODEL=llama3.2:latest
OLLAMA_CLOUD_TIMEOUT=30.0
OLLAMA_CLOUD_TEMPERATURE=0.2
OLLAMA_CLOUD_MAX_TOKENS=2048

# 4. Generic OpenAI-Compatible Endpoint (vLLM, Groq, LiteLLM, local)
OPENAI_COMPAT_ENABLED=false
OPENAI_COMPAT_PRIORITY=4
OPENAI_COMPAT_API_KEY=your_api_key
OPENAI_COMPAT_BASE_URL=https://api.groq.com/openai/v1
OPENAI_COMPAT_MODEL=llama-3.3-70b-versatile
OPENAI_COMPAT_TIMEOUT=30.0
OPENAI_COMPAT_TEMPERATURE=0.2
OPENAI_COMPAT_MAX_TOKENS=2048

# 5. Mock Provider (Offline Demo Default)
MOCK_ENABLED=true
MOCK_PRIORITY=99
```

### 2.2 Managing Providers in the Dashboard
Navigate to **⚙️ SETTINGS** in the Streamlit navigation sidebar:
1. **Global Routing Policy**: Select `fallback`, `automatic`, or `specific`.
2. **Provider Cards**: Expand any provider card to configure credentials, model names, endpoints, timeouts, and priority.
3. **Connection Testing**: Click **Test Connection** on any provider card to verify live latency and authentication without saving bad credentials.
4. **Security Notice**: Credentials entered in the UI are kept in memory and never written to unencrypted log files or client telemetry.

---

## 3. Running Verification & Acceptance Suites

Execute the automated test suites to verify system integrity:

```bash
# 1. New AI Gateway & Context Builder Verification Suite (12 tests)
python3 scripts/verify_new_ai_gateway.py

# 2. Ground Truth Verification (Unsupervised vs planted ground truth)
python3 scripts/verify_ground_truth.py

# 3. Database & 12-Model Verification
python3 scripts/verify_database.py

# 4. Multi-Format Ingestion Verification (CSV, JSON, RSS, Text, HTML)
python3 scripts/verify_ingestion.py

# 5. NLP & Network SNA Known-Answer Verification
python3 scripts/verify_nlp_network.py

# 6. Coordination Indicator & Analytical Language Audit
python3 scripts/verify_coordination.py

# 7. Cross-Platform Propagation Verification (All 5 narratives)
python3 scripts/verify_propagation_all.py

# 8. Evidence Provenance & Cryptographic Traceability Audit (25 findings)
python3 scripts/verify_evidence_provenance_20.py

# 9. 20-Question RAG & Hallucination Resistance Verification
python3 scripts/verify_rag_20.py

# 10. AI Analyst Agent & Adversarial Prompt Verification
python3 scripts/verify_ai_analyst.py

# 11. Dashboard State & Export Verification (10 views)
python3 scripts/verify_dashboard.py

# 12. Hardware Performance & Memory Leak Verification (Apple Silicon M4)
python3 scripts/verify_performance.py

# 13. Security Boundaries & Section 2 Compliance Scan
python3 scripts/verify_security_boundaries.py
```

All 13 test suites execute locally and deterministically, exiting with code 0.

---

## 4. Operating Watchlists & Continuous Monitoring (Phase 4B)

### 4.1 Creating and Managing Watchlists
1. Navigate to **📡 PUBLIC COLLECTION** in the left sidebar navigation.
2. Select the **👁️ Watchlists & Monitoring** tab.
3. Review total active watchlists, discovered matches, and execution run counts in the metrics cards.
4. Expand **CREATE NEW PERSISTENT WATCHLIST**:
   - Provide a descriptive name and optionally attach the watchlist to an active Investigation scope.
   - Enter exact target queries (one per line). Queries are preserved verbatim.
   - Select unauthenticated public providers (e.g. Google News, GDELT, Data.gov, Wayback Machine, SEC EDGAR).
   - Set schedule (`manual`, `hourly`, `daily`, `interval_30`). Conservative default: recurring execution is disabled until manually enabled.
5. Click **Save Watchlist**.

### 4.2 Executing and Auditing Runs
- **Manual Trigger**: Click **▶ Run Watchlist Now** on any configured watchlist to execute discovery deterministically across selected providers.
- **Scheduled Trigger**: Use an external scheduler or trigger `CollectionScheduler.process_due_jobs()` via periodic cron.
- **Match Inspector**: Inspect matches categorized as `[NEW]`, `[PREVIOUSLY_SEEN]`, or `[UPDATED]`.
- **Evidence Promotion**: To validate an item into the official investigation dossier, click **Promote to Evidence**. This creates an authoritative `EVID-xxxxxx` token with analyst notes while preserving full cryptographic provenance.

