# Analyst User Guide (controlled local beta)

For analysts using the portal on the local workstation. Methodology and how to read each metric are in [docs/analyst_guide.md](docs/analyst_guide.md); this guide covers *using* the 13 pages safely. Limits you must know are in [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md).

## Ground rules
1. **Everything the platform computes is an indicator for your judgement.** Similar text, timing, shared links or network position do not prove coordination, shared control, intent or attribution.
2. **A finding is a draft until it is validated** (a separate, audited step). AI-drafted text is always saved as *REQUIRES VALIDATION*.
3. **Only cite `EVID-` tokens.** Anything else the AI writes is removed and flagged.
4. **Use only authorized public-source material.** Do not enter private, personal, or restricted data.
5. **Collection is off by default** (kill switch engaged). Release it only deliberately, for a specific collection run.

## Getting started
Open the **ODIN Operations** app (or `http://127.0.0.1:8501` when running from source). There is no login: you work as the owner of this workstation. Create a case under **Investigations → New investigation**, then pick it in the sidebar. The sidebar shows the active case, the theme and the database environment.

*Shared server with sign-in turned on (`AUTH_ENABLED=true`):* sign in first. Administrators see everything; case-scoped analysts see only their authorized cases. Sign Out ends the session.

## The 13 pages
| Page | Use it to | Notes |
|---|---|---|
| **Home** | See case status, evidence/finding counts, integrity check, theme frequency, last collection run | A clean install shows "Welcome · clean workspace". Counts say what is *validated* vs *requires validation* |
| **Workspace** | Multi-panel analysis: documents, AI, evidence, findings side by side | Saving AI output creates an unvalidated draft |
| **Narratives** | Clusters and lifecycle of narratives in scope | Themes are descriptive; non-English text clusters by language |
| **Networks** | Accounts/mentions/hashtags/domains graph, centrality, coordination indicators | Indicator ratings need human review; read the limitations panel |
| **Propagation** | First appearance per platform, spread over time | Undated sources are excluded, and the page says how many |
| **Geospatial** | Place references and map | Heuristic aid, not verification |
| **Investigations** | Create/open cases, hypotheses, findings, attach/detach evidence | With sign-in on, a case-scoped analyst cannot create a case |
| **Evidence** | Registry of tokens with full SHA-256 and excerpt; mint evidence from a document; integrity re-check | Tokens are never truncated; "hash MISMATCH" means the source text changed since ingestion |
| **Collection** | Audited public-source runs, jobs, watchlists, run audit | **Disabled while the kill switch is engaged.** Hard cap 10 new documents per run |
| **OSINT Tools** | Geolocation clues, file metadata, local archive snapshots, source categories | Writes only to the local archive directory |
| **AI Analyst** | Ask a question scoped to your case; every citation is audited | Provider badge shows mock vs live and any fallback. A failed request shows an error, never an invented answer |
| **Reports** | Analyst report (13 sections) and executive brief (8), with data-scope disclosure | Validated and draft findings are listed separately; integrity and limitations are computed |
| **Settings** | Provider status, routing, kill-switch display | Key values are never shown. Changes are in-memory for the session |

## A typical session (the 12 steps)
1. Open an investigation (sidebar). 2. Inspect source documents (Evidence → Source documents). 3. Review narratives. 4. Inspect Networks and Propagation. 5. Check Geospatial where relevant. 6. Open supporting evidence and run the integrity check. 7. Ask the AI Analyst a question grounded in the case. 8. Check the citation panel: kept vs excluded citations. 9. Save useful answers as a *draft finding*, or write your own; validate it once you have checked it. 10. Generate a report. 11. Verify citations in the report's Evidence table (token, document, hash prefix, integrity column). 12. Record what you did; the platform logs access decisions.

## Reading the warnings
- **REQUIRES VALIDATION** — draft; do not treat as a conclusion.
- **SYNTHETIC** — generated test data; never describe it as real.
- **NOT ESTABLISHED** — the evidence does not support the claim.
- **KILL SWITCH ENGAGED** — collection is deliberately off.
- **hash MISMATCH / EXCERPT NOT FOUND** — the cited source no longer matches what was stored; do not rely on that evidence until investigated.
- **(not attached to this investigation) / (NOT IN REGISTRY)** — a finding cites a token from another case or one that does not exist.

## If something looks wrong
Take a screenshot, note the page and time, and report it. Do not retry a failed AI request repeatedly. Do not edit files under `data/`.
