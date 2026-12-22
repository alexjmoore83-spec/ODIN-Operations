# Known Limitations

Plain-language list of what this platform does **not** do or has **not** been shown to do. The tracked, prioritized backlog is `KNOWN_ISSUES_AND_ROADMAP.md`; this file is the short version an analyst should read before relying on any output.

## Analytical
- **Coordination indicators are indicators, not findings.** Identical or similar text, shared URLs/hashtags and timing are shown as indicators for human review. They do not establish shared control, intent, or attribution.
- **The detector can still mistake legitimate syndication for coordination.** (Q3 applied: identical text with no usable timestamp is listed as "time unknown" and is not an indicator.) Provisional measures (implemented 2026-10-11, **not validated**): identical text counts only within 1 hour, and accounts whose source **declares** a news/wire type are shown as syndication instead of indicators. Sources with **no declared type are not exempted** (the detector will not guess), so wire copies from such sources inside an hour are still flagged (1 strict expected-failure test documents it). On a fresh synthetic split 28 of 32 wire-control groups were still flagged. These settings are a delegated policy choice, not an owner-validated definition (`docs/COORDINATION_DETECTOR_DESIGN.md`).
- **Measured performance is synthetic only.** Original held-out synthetic split (previous detector): precision 0.600 [0.554, 0.645], recall 0.549 [0.504, 0.593], F1 0.573; wire controls flagged 30/30; heavy-rewrite recall 0/18. That split was scored more than once, so it is **not untouched**. Fresh-seed split for the current detector: precision 0.583 [0.527, 0.636], recall 0.428 [0.381, 0.475], F1 0.493, wire controls flagged 28/32, heavy-rewrite recall 0/19 (Wilson 95% intervals; synthetic only). No real-world labelled coordination data exists, so real-world accuracy is unknown.
- **Heavily rewritten copies are invisible** to the token-overlap method.
- **Information-integrity analysis is implemented but not analytically validated.** The claim/verification, framing, cross-language, provenance, attribution and audience workflow (2026-10-26) enforces its epistemic rules in code and is covered by automated tests, but no independent real-world labels exist. Developer-authored synthetic evaluations in `docs/integrity_eval/` are regression aids, not validation (cross-language test recall is 0.481; framing negative-control FPR is 0.073; language ID test accuracy is 0.972 on synthetic sentences). See `docs/INTEGRITY_ANALYSIS.md` §8.
- **Claim evidence candidates are token-overlap leads, not evidence.** They miss paraphrase and can surface topically related but irrelevant material. No live web retrieval is performed; only stored records are compared.
- **Framing labels are cue-based candidates.** They describe how a sentence may try to persuade and never establish intent, falsity, propaganda, coordination or attribution. Quotation, reported speech, sarcasm and translation can look like use.
- **Cross-language clustering has low measured recall** and is limited to anchored `likely_same_claim` pairs. A missing cluster is not evidence that a narrative is language-specific. Translation-assisted comparison only uses pre-existing `DocumentTranslation` rows.
- **Provenance is observational.** Timestamp order is not proof of copying; a hyperlink is not proof of influence. “Earliest observed” is a fact about the collection, not the origin of the claim.
- **Attribution evidence is analyst-supplied.** The platform caps confidence by evidence category and independence, but cannot authenticate a registry extract, filing or testimony. Content similarity alone cannot establish ownership or state control.
- **Audience records are aggregate and sparse.** Availability is not exposure, and engagement is not effect. Demonstrated effects require an external research design.
- **Scale caps:** default analysis covers up to 200 in-scope documents per run, with separate caps for clustering and provenance. Large cases remain partial after one run.
- **Language:** Romanian and Lithuanian text is labelled English; themes then cluster by language. Entity extraction produces acronym false positives (Romanian "un" → UN) and types some phrases as PERSON.
- **Scoping relevance:** keyword-based scoping has about 83% precision; treat unregistered in-scope documents as context, not evidence.
- **No event-date concept.** Day-precision dates sort before timed items; times without an offset carry up to ±3 h of uncertainty; undated sources are excluded from temporal views.

## Evidence and reports
- Evidence integrity is checked against the **excerpt the platform ingested**, not the live web page. Pages can change or vanish; manifests store no full-page snapshot or page hash.
- Sources that could not be fetched (blocked, paywalled) are not represented as evidence; claims that depend on them appear only via relays.
- Evidence tokens restart at `EVID-000001` in a new database, so tokens quoted in old reports will **not** resolve in a different database.

## Security and access
- **Open access by default.** The community edition has no login page: whoever can reach the app can use every feature, including Settings. The desktop app only listens on `127.0.0.1`, so that means the person using the Mac. **Do not expose it to a network as-is.** For a shared server, set `AUTH_ENABLED=true` and configure accounts (see `.env.example`).
- With sign-in turned on, the design is still **one trusted workstation, loopback only.** Session cookie is not HttpOnly; lockout state is per process; revocation is a local file. Since 2026-10-11 there is a 60-minute idle timeout and a per-address failure throttle on the REST API only (not on the Streamlit sign-in form; not safe behind a reverse proxy without trusted-proxy handling, which is not implemented). The idle clock is per process.
- **Catalog visibility (P2-2, option B applied 2026-10-11):** a case-**restricted** analyst sees only documents, narratives and evidence in their authorized cases, in the REST API, AI context, evidence minting/search and the UI. Documents that belong to **no** investigation are visible to administrators and **unrestricted** analysts only. `UNASSIGNED_CATALOG_VISIBLE_TO_SCOPED=true` restores the earlier behaviour. Restricted accounts cannot browse the global corpus; this is a deliberate consequence of the policy. Verified by tests, a mutation check (6/6 caught) and a browser pass with a canary document; **not** penetration-tested.
- Optional sign-in has no MFA and no self-service password reset.
- The kill switch governs **collection**, not AI or translation traffic (those have their own opt-ins).
- A live-HTTP regression (`scripts/live_api_security_check.py`, 50 checks against a real server on a disposable database) passes. **No external penetration test was performed.**
- **Audit trail** (`AUDIT_AND_COMPLIANCE.md`): tamper-*evident*, not tamper-*proof*. Someone who can write the database file can rebuild the whole chain; without an off-host anchor that is undetectable. No read-access logging. PostgreSQL append-only triggers are untested.

## Operations
- SQLite, single writer; not for concurrent multi-user use. There is no automatic backup: copy your data folder (or use `scripts/backup_operational_db.py`) to another disk regularly. No log rotation; logs go to stdout.
- Erasure by tombstoning keeps the content SHA-256, leaves analyst-written text and backups untouched, and cannot prove disk-level unrecoverability (see `DATA_PROTECTION_AND_RETENTION.md` §4).
- A `-wal`/`-shm` sidecar appears while the portal runs; back up with SQLite's `.backup` or with the portal stopped.
- No cancellation control for an in-flight collection run (runs are synchronous and capped at 10 new documents).
- Settings changes in the UI are in-memory only.
- Dependencies are pinned in `requirements.lock` (audited 2026-10-11) and verified on **Python 3.14.3 only**; 3.11 to 3.13 are untested. The lock has no per-file hashes. `.github/workflows/ci.yml` is a draft that has not yet run on GitHub.

## Testing and browsers
- Chrome (headless) verified. **Safari not tested** (`safaridriver` exits as soon as a session is requested; probable cause is Safari's Remote Automation setting, unconfirmed and not changed). Firefox/Edge not tested.
- Browser coverage is page rendering, not a scripted end-to-end analyst session. The 10-workflow acceptance and the unit/integration suite cover the logic.
- Real provider behaviour (network errors, rate limits, odd payloads) is covered only with mocked transports.

## Not claimed
Production readiness; commercial readiness; suitability for restricted or personal data; deployment beyond localhost; analytical decision support without human review; "zero defects" (no software can honestly claim it).

## Before using it at work or commercially
Not provided by this project: a legal review of collecting public-source content (terms of service, copyright, personal data), a privacy impact assessment, an independent penetration test, independent validation of the analytic methods on real labelled data, support or an SLA, and an accessibility audit. Get these if your use needs them.
