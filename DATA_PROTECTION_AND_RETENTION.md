# Data Protection and Retention (engineering outline)

**This is a factual description of how the software handles data, plus a template for the decisions an owner must make.
It is not legal advice and it does not establish GDPR (or any other) compliance.** A lawful basis, a privacy impact
assessment and a retention schedule must be set by the data controller with legal input.

## 1. What personal data the software can hold

| Data | Where | Origin |
|---|---|---|
| Post/article text, URL, publication time | `documents`, `document_appearances` | collected public sources (when collection is approved) or imports |
| **Author handles / names** | `documents.author`, `document_appearances.author`, entity tables | same; handles of private individuals are personal data in many jurisdictions |
| Names of people mentioned | `entities`, `entity_mentions` | automatic extraction from text |
| Analyst notes, findings, hypotheses | `evidence`, `analytic_findings`, `hypotheses` | written by your analysts |
| Analyst usernames and actions | `audit_events` (append-only), logs | the platform |
| Account password hashes, signing key | `.env` (outside git) | operator |

Account usernames and roles are not stored in the database; they live in `.env`. Sessions are signed tokens; revocations are
stored in `data/revoked_sessions.json`.

## 2. What the software does and does not do today

Does:
* Keeps collection **off by default** (kill switch), caps each run at 10 new documents, uses only public-source providers, and
  records every run in `collection_runs` (counts, no secrets).
* Keeps AI and translation **local (mock)** by default; text is sent to a third party only if you configure a key **and**
  enable it (`TRANSLATION_EXTERNAL_ENABLED`, a non-mock AI route). Nothing in the automated tests does so.
* Restricts case-scoped analysts to their cases; redacts credentials from logs and errors; records privileged actions
  (see `AUDIT_AND_COMPLIANCE.md`).
* Marks synthetic demonstration data as such.

* **Erases personal data by tombstoning on request** (`scripts/erase_personal_data.py`, section 4).

Does **not**:
* Delete documents or purge by age. Erasure replaces content and identifiers but keeps the row, id and SHA-256, because
  evidence rows reference documents and a hard delete would break citations.
* Encrypt data at rest (SQLite file, backups, logs). Use full-disk encryption (FileVault) and restrict file permissions.
* Provide data-subject access/export beyond case bundles and report exports.
* Classify or minimise personal data automatically.
* Record read access (who viewed which document).

## 3. Decisions the owner (data controller) must make

1. **Purpose and lawful basis** for collecting public-source content and handles; whether any special-category or
   children's data may appear; documented in a data protection impact assessment.
2. **Retention schedule**, for example: raw collected documents, derived analytics, evidence and findings, audit trail,
   backups (the daily backup keeps 14 copies on the same disk; older copies are deleted by the tool, which is also an
   implicit retention limit for deleted data).
3. **Erasure / rectification procedure**, owner, and the maximum response time (the tool exists; the procedure around it, the
   approvals, and what happens to backups do not).
4. **Who may access what** (current model: administrator, analysts, per-case scoping from `.env`).
5. **Transfers**: whether any text may leave the machine (AI/translation providers), under what agreement.
6. **Incident response**: who is told, how fast, and how the audit trail and backups are used.
7. **Source terms**: whether each source's terms allow the collection and storage you intend (the platform does not
   bypass access controls, but compliance with terms is not checked by software).

## 4. Erasure (implemented 2026-10-11: `app/core/erasure.py`, `scripts/erase_personal_data.py`)

```
.venv/bin/python scripts/erase_personal_data.py --author somehandle            # DRY RUN: counts + residual references
.venv/bin/python scripts/erase_personal_data.py --doc-id 12 --doc-id 15        # or select by document id
sh scripts/portal.sh stop                                                      # the tool refuses a database that is open
.venv/bin/python scripts/erase_personal_data.py --author somehandle --apply --reason "<ticket>" --confirm operational.db
sh scripts/portal.sh start --beta
```

**What changes** for the selected documents: text becomes `[CONTENT ERASED]`; title, URL and author are removed; appearance
author, URL and headline are removed and metadata is cut down to the case-assignment keys; evidence **excerpts** of those
documents become `[EXCERPT ERASED]`; stored translations are cleared; entity mentions are deleted, and PERSON/ACCOUNT entities that
are no longer mentioned (or are named by the handle) are anonymised; watchlist external ids are cleared. Appearances that merely
*name* the handle on someone else's document are scrubbed, but that document's text is kept.

**What is kept on purpose:** the document row and id, the SHA-256, timestamps, platform, source and case links. Citations keep
resolving; evidence integrity shows "source erased on request" (never "hash mismatch"); reports add a limitation line; the search
index and the coordination detector ignore tombstones; re-collecting the same text is recognised as a duplicate and does **not**
restore it.

**What it does NOT do (it says so after every run):**
1. It never edits analyst-written findings, hypotheses, notes, narrative names or case titles. It prints a **residual references**
   list (table.column and row ids, never content). A person must review those.
2. **Backups still contain the data**, including the verified backup the tool takes first. It never deletes backups. Decide
   whether and when older backups must be destroyed.
3. Logs and a running portal's memory may hold copies; stopping the portal clears memory.
4. It cannot prove the data is unrecoverable from the disk. It sets SQLite `secure_delete`, checkpoints the WAL and runs `VACUUM`
   (tested: text freed earlier is gone from the file afterwards), but file-system snapshots, Time Machine and SSD wear levelling
   are outside its control. FileVault is the compensating control.
5. The audit trail records `data.erase` with your reason, counts and a 12-character hash fingerprint of the handle, never the handle.

**Not decided by engineering:** whether tombstoning satisfies the legal erasure requirement in your jurisdiction. The SHA-256 of
the erased content is kept and could, in principle, confirm a guess about what the text was. If counsel considers that a
problem, the hash can be dropped, at the cost of citation verification for those documents.

`--apply` also requires `--reason` and `--confirm <database file name>`, and takes a verified backup first.

Tested on disposable databases (32 tests; 16 deliberate defects caught). **It has never erased anything from the live database.** The live
audit trail does contain one `data.erase` event (reason `DSR-2026-014`, 0 documents erased) from an accidental run of the documented example
against the empty live database while I was editing this file; it changed no data (the database was empty) and the chain verifies. It is
left in place because the trail is append-only by design.

## 5. Interim handling rules (until a policy exists)

* Use only authorised public sources; do not import private, login-protected or leaked material.
* Do not collect or retain data about private individuals beyond what a case needs; prefer organisations and public figures.
* Keep the machine encrypted and locked; do not copy the operational database or backups to shared drives.
* Do not paste restricted or personal data into any external AI service.
