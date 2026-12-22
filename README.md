<p align="center"><img src="packaging/macos/icon_1024.png" width="180" alt="ODIN Operations icon"></p>

# ODIN Operations™
### Open-source OSINT analytics workstation · Community Edition v0.1.1

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+%20(tested%203.14)-blue.svg)](https://python.org)
[![Platform](https://img.shields.io/badge/macOS-Apple%20Silicon-black.svg)](DESKTOP_APP.md)

A free, modular, evidence-based research workstation for analysing public-source information:

- narrative lifecycles, network topology and cross-platform propagation
- structured hypothesis testing (ACH)
- capped and audited public collection, watchlists and change detection
- multilingual translation
- portable case bundles
- AI drafting under a citation firewall (offline mock by default; bring your own provider if you want)

**Ready to use out of the box:** no login, no account, no internet, no sample projects. Open it and create your first investigation.

## Screenshots

<p align="center"><img src="docs/screenshots/01-home.png" alt="Home: evidence-first workflow and active investigation summary" width="100%"></p>

| | |
|---|---|
| <img src="docs/screenshots/02-workspace.png" alt="Investigation workspace"><br>**Workspace:** evidence dossier, analytical canvas and inspector for one case | <img src="docs/screenshots/04-networks.png" alt="Network analysis"><br>**Networks:** accounts, hashtags and domains linked by co-occurrence, with communities |
| <img src="docs/screenshots/03-narratives.png" alt="Narrative lifecycle"><br>**Narratives:** lifecycle by publication date, platform mix and stance | <img src="docs/screenshots/05-propagation.png" alt="Cross-platform propagation"><br>**Propagation:** first-observed platform and inferred cross-platform links |
| <img src="docs/screenshots/06-integrity.png" alt="Information integrity analysis"><br>**Integrity:** claims, framing, cross-language, provenance, attribution, audience | <img src="docs/screenshots/07-evidence.png" alt="Evidence registry"><br>**Evidence:** tokens bound to verbatim excerpts and SHA-256 content hashes |
| <img src="docs/screenshots/08-reports.png" alt="Reports"><br>**Reports:** analyst report and executive brief with data-scope disclosure | <img src="docs/screenshots/09-investigations-light.png" alt="Investigations in light theme"><br>**Investigations** (light theme): findings, validation and hypotheses |

<sub>Screenshots use the built-in synthetic demo dataset (`scripts/seed_demo_data.py`). All names, accounts and events are generated, not real.</sub>

> **Status:** community beta. Not production software. Analytic indicators are **not validated on real data**; read [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) before relying on any output.

---

## Install on a Mac (easiest)

1. Download `ODIN-Operations-0.1.1-arm64.dmg` from the Releases page.
2. Open it and drag **ODIN Operations** into **Applications**.
3. First launch only: right-click the app, choose **Open**, then **Open** again. The app is free, so it isn't signed with a paid Apple Developer ID.

Needs an Apple Silicon Mac (M1 or newer) with macOS 12+. Everything runs locally on `127.0.0.1`; nothing is sent anywhere. Your work is stored in `~/Library/Application Support/ODIN Operations/`. Details: [DESKTOP_APP.md](DESKTOP_APP.md).

---

## Design principles

1. **Analyst support, not autonomous decisions.** AI drafts are labelled "AI-generated · not validated". Findings are stored as *requires validation*, and validating them is a separate, deliberate step recorded in the audit log.
2. **Traceable provenance.** Findings cite evidence tokens (`EVID-nnnnnn`). These are **sequence identifiers**, minted by a single service (`create_evidence_item`). Each token is bound to a source document whose **SHA-256 content hash** is stored. Integrity (hash and excerpt-in-source) can be re-verified on demand. The tokens themselves are not cryptographic.
3. **Neutral language.** The platform reports observable indicators ("coordination indicators — require analyst review"). It never labels accounts as bots or adversaries. Coordination and syndication detectors fail several held-out synthetic thresholds; see [docs/ANALYTICAL_VALIDATION_REPORT.md](docs/ANALYTICAL_VALIDATION_REPORT.md).
4. **Offline by default.** The deterministic `MockProvider` answers unless you configure an external AI provider. Live collection is opt-in, capped at 10 new documents per run, and can be blocked globally with `COLLECTION_KILL_SWITCH`.
5. **Open by default, lockable when shared.** No login on a single workstation. Optional sign-in with investigation-level access control (`AUTH_ENABLED=true`) for shared servers, enforced in services and used by both the UI and the REST API.

---

## Architecture (summary)

```
odin_operations/
├── app/
│   ├── main.py            # Streamlit workstation entry point (14 pages)
│   ├── api_app.py         # FastAPI REST API (bearer auth)
│   ├── api/               # Routes, schemas, security
│   ├── auth/              # Optional sign-in: sessions, lockout, RBAC; open-access identity
│   ├── core/              # Settings, credentials, production guard, logging
│   ├── database/          # SQLAlchemy models (36 tables, incl. the audit trail and integrity analysis) and session
│   ├── investigations/    # Access control, scoping, workflow, ACH
│   ├── evidence/          # Token minting, integrity, citation firewall
│   ├── ai/                # Gateway, routing, providers, context builder, agent
│   ├── collection/        # Orchestrator, scheduler, safe HTTP, providers, metrics
│   ├── ingestion/         # Loaders, reconciler (SHA-256 dedup, first-seen provenance)
│   ├── watchlists/ change_detection/ nlp/ network/ normalization/ translation/ osint/
│   ├── reporting/         # Analyst report (19 sections: 13 canonical + 6 integrity), executive brief (8 sections)
│   ├── cases/             # .odin-case bundles
│   ├── evaluation/        # Analytical validation spec and generator
│   └── ui/                # Pages + design system (tokens, theme, components)
├── alembic/               # Migrations (head b7e2d4c9a1f0)
├── packaging/macos/       # Desktop app + DMG build, app icon
├── scripts/               # Optional demo data, audits, validation tools
├── tests/                 # Hermetic test suite (tests/conftest.py)
└── docs/                  # Method and design guides
```

Details: [docs/architecture.md](docs/architecture.md).

**SQLite note:** the app sets `PRAGMA journal_mode=WAL` on every connection (`app/database/session.py`). Back up with `sqlite3 <db> ".backup <dest>"` rather than copying the file while the app is running.

---

## Run from source

Requirements: Python 3.11+ (tested on 3.14).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock && pip install -e . --no-deps
cp .env.example .env                 # open access, offline mock AI, collection kill switch ON

streamlit run app/main.py            # http://127.0.0.1:8501 (no login)

# Optional
python3 scripts/seed_demo_data.py    # synthetic demo data, into an EMPTY database only
uvicorn app.api_app:api_app --host 127.0.0.1 --port 8000   # REST API (needs AUTH_ENABLED=true and an account)
```

**Running on a shared server?** Turn sign-in on: set `AUTH_ENABLED=true`, an `AUTH_SECRET_KEY` (`python3 -c "import secrets; print(secrets.token_hex(32))"`) and an admin password hash (`python3 scripts/generate_password_hash.py`) in `.env`. Never expose the open-access default to a network.

## Build the Mac app yourself

```bash
sh packaging/macos/build_app.sh      # -> dist/ODIN Operations.app and dist/ODIN-Operations-<version>-arm64.dmg
```

Needs Apple Silicon, Xcode command-line tools and [`uv`](https://docs.astral.sh/uv/). The build downloads Python and the pinned dependencies once; the finished app needs no internet.

---

## The 14 pages

| Page | Purpose |
|---|---|
| 🏠 Home | Scoped KPIs with epistemic labels, on-demand integrity check, last-run reconciliation, theme sample |
| 🔬 Workspace | Multi-panel case workspace: dossier, network/propagation/geo/findings canvases, inspector, case AI |
| 🧪 Integrity | Claims, evidence-linked verification, framing candidates, cross-language clusters, provenance/origin, attribution, audience |
| 📢 Narratives | Narrative lifecycle by publication date, platform mix, heuristic stance |
| 🕸️ Networks | Centralities, communities, coordination *indicators* (not findings) |
| 🌊 Propagation | Observed vs inferred cross-platform sequence ("first observed ≠ true origin") |
| 🗺️ Geospatial | Explicit coordinates vs gazetteer approximations, method-labelled |
| 🔎 Investigations | Cases, evidence attachment, findings review and validation |
| 📁 Evidence | Case or unassigned-catalog registry, integrity badges, excerpt-verified minting |
| 📡 Collection | Capped, audited public collection, jobs, watchlists, detections, run reconciliation |
| 🛰️ OSINT Tools | File metadata, heuristic geolocation, archive records, source reliability |
| 🤖 AI Analyst | Evidence-grounded drafting with a visible citation audit |
| 📑 Reports | Analyst report, executive brief, data-scope disclosure, exports, case-bundle export |
| ⚙️ Settings | AI gateway (keys never sent to the browser), DB telemetry, design system, guardrails |

---

## Tests

```bash
python3 -m pytest -p no:cacheprovider -q
python3 scripts/check_static_integrity.py
python3 scripts/run_analytical_evaluation.py     # synthetic held-out validation
```

The suite is hermetic: it uses a temporary database and mock providers, and never contacts the network.

---

## Documentation

| Document | Content |
|---|---|
| [ANALYST_USER_GUIDE.md](ANALYST_USER_GUIDE.md) | How to work a case in the app |
| [DESKTOP_APP.md](DESKTOP_APP.md) | The macOS app: install, data folder, safety settings, uninstall |
| [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) | What it does not do; read this first |
| [KNOWN_ISSUES_AND_ROADMAP.md](KNOWN_ISSUES_AND_ROADMAP.md) | Prioritised backlog: good first contributions |
| [AUDIT_AND_COMPLIANCE.md](AUDIT_AND_COMPLIANCE.md) | Tamper-evident audit trail |
| [DATA_PROTECTION_AND_RETENTION.md](DATA_PROTECTION_AND_RETENTION.md) | Retention and erasure tooling |
| [docs/INTEGRITY_ANALYSIS.md](docs/INTEGRITY_ANALYSIS.md) | Claims, framing, cross-language, provenance, attribution, audience |
| [docs/ANALYTICAL_VALIDATION_REPORT.md](docs/ANALYTICAL_VALIDATION_REPORT.md) | Detector validation (synthetic) |

Topic guides in `docs/`: [Case bundle format](docs/CASE_BUNDLE_FORMAT.md), [Collection layer](docs/COLLECTION_LAYER.md), [Watchlists](docs/WATCHLISTS.md), [Change detection](docs/CHANGE_DETECTION.md), [Multilingual](docs/MULTILINGUAL.md), [Syndication data model](docs/SYNDICATION_DATA_MODEL_DESIGN.md), [Architecture](docs/architecture.md), [API](docs/api.md).

## Licence and trademark

© 2026 Alex. Code released under the [MIT licence](LICENSE): use it, change it, share it. **ODIN Operations™** and the ODIN Operations logo are trademarks of Alex; forks are welcome under a different name ([NOTICE.md](NOTICE.md)).

Report security problems privately as described in [SECURITY.md](SECURITY.md). Contributions: [CONTRIBUTING.md](CONTRIBUTING.md).
