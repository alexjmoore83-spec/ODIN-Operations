# Security & Analytical Language Governance
### ODIN Operations (Beta v0.1)

## 1. Safety & Data Boundaries

In compliance with Section 2 of the specification:
- **Public & Synthetic Data Only**: Strictly designed for public web sources, open feeds, and synthetic demonstration datasets.
- **Prohibited Data**: The system must NOT ingest or store restricted or non-public information, private communications, scraped authentication-protected channels, leaked credentials, or private Telegram/social accounts.
- **No Targeting or Harassment**: The platform does NOT provide functionality to identify, target, harass, manipulate, surveil, or influence specific individuals.

---

## 2. Analytical Language Standards

The platform enforces neutral analytical terminology through an automated audit utility (`app.core.security.audit_analytical_language`):

| Prohibited Definitive Term | Mandatory Analytical Framing |
|---|---|
| "bot" / "botnet" | "account exhibiting automated behavior indicators" / "coordinated cluster" |
| "propagandist" | "account repeatedly amplifying specific narrative claims" |
| "adversary" / "enemy" | "interest-aligned external messaging source" |
| "malicious actor" | "source exhibiting anomalous or synchronized behavioral patterns" |
| "definitely proves" | "evidence is consistent with..." / "observable metrics indicate..." |

---

## 3. Local Operational Security

- **Zero Hardcoded Secrets**: Secrets and API keys are managed exclusively via `.env` and environment variables.
- **Sensitive Data Redaction**: The structured logging subsystem (`app.core.logging.SensitiveDataFilter`) filters and replaces all API keys, bearer tokens, passwords, and authorization headers with `[REDACTED]` prior to console or file emission.
- **Path Traversal Protection**: File inputs and archival paths are validated using `validate_safe_path` to prevent directory traversal outside the project directory.
- **Cryptographic Provenance**: Every document and archive snapshot computes a SHA-256 hash immediately upon arrival to guarantee content integrity.
