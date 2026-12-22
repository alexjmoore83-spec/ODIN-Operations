# Audit Trail and Compliance Notes

Status: implemented and tested on **2026-10-11** (`tests/test_audit_trail.py`, `tests/test_audit_api.py`,
`tests/test_auth_idle_and_ip_throttle.py`; 20/20 deliberate-defect mutations caught by `scripts/_mutation_check_audit.py`).
This document describes what the code does. It is not legal or compliance advice and not a certification.

## 1. What is recorded

One row per event in table `audit_events`, appended through `app/core/audit.py`.

| Action | When | Actor | Notes |
|---|---|---|---|
| `auth.login` | success, failure, lockout start, refused-while-locked, address lockout | username as typed (lower-cased) | Never the password, hash or token. Refused-while-locked is written at most once a minute per account/address. |
| `auth.logout` | sign-out | user | First 8 characters of the session id only. |
| `auth.session_idle_expired` | session unused longer than the idle timeout | user | |
| `authz.denied` | any service-layer refusal by `authorize_case_action` | user or `anonymous` | `reason` is one of `unauthenticated`, `role_or_inactive`, `not_admin`, `global_item_scoped_analyst`, `no_case_access`. |
| `evidence.mint` / `evidence.attach` / `evidence.detach` | evidence lifecycle | user or `system:<id>` | Document and investigation ids. |
| `finding.create` / `finding.validate` / `finding.revoke_validation` | finding lifecycle, including **denied** validation attempts | user | `origin` is `analyst` or `ai_synthesis`. |
| `investigation.create` | new case | user | |
| `report.generate` | analyst report or executive brief | user | **SHA-256 of the generated Markdown**, so an exported file can be matched to the entry that produced it. |
| `collection.start` / `collection.finish` / `collection.refused` | collection runs, watchlist runs, kill-switch refusals | operator | Counts only; no query secrets. |
| `source.set_type` | `scripts/set_source_type.py --apply` | `system:set_source_type.py` | old and new value |
| `backup.create` | `scripts/backup_operational_db.py` | `system:backup_operational_db.py` | backup SHA-256 |
| `audit.view` | an administrator reads the trail via the API | admin | Denied attempts by non-admins are recorded too. |
| `data.erase` | `scripts/erase_personal_data.py --apply` | `system:erase_personal_data.py` | Reason/ticket, counts and a 12-character hash fingerprint of the handle; **never the handle**. |

Not recorded: read access to documents, searches, page views, AI Analyst prompts/answers. If your policy requires
read-access logging, that is a gap (see section 6).

## 2. How tamper evidence works

```
entry_hash = SHA256( prev_hash | seq | ts | actor | action | target | outcome | details_json )
```

Each row embeds the previous row's hash, so editing, deleting, inserting or reordering any row breaks every later hash.
`audit.verify()` recomputes the chain and reports the first bad sequence number.

* SQLite triggers (`audit_events_no_update`, `audit_events_no_delete`) make casual `UPDATE`/`DELETE` fail.
* The API offers no way to change or remove a row.
* Details are passed through the platform redactor and capped at 2,000 characters per value.
* A failed audit write is logged, counted (`audit.audit_failures()`), and does **not** break the business operation,
  except where a caller asks for `strict=True`.

### What it does NOT protect against (read this)

* **Tamper-evident, not tamper-proof.** Anyone with write access to the database file can drop the triggers and rebuild the
  entire chain with valid hashes. `verify` cannot detect that by itself.
* **Tail truncation** (deleting the newest rows) leaves a valid shorter chain.
* The defence for both is an **anchor stored somewhere the database owner cannot edit**: a printout, a ticketing system,
  another host, or a signed timestamp. Without that, treat the trail as a strong consistency check, not as evidence
  that would withstand a hostile administrator.
* Timestamps come from the host clock.
* Audit rows are not encrypted at rest (nor is the rest of the SQLite file).

## 3. Operating procedure

```
# verify the live database (read-only)
.venv/bin/python scripts/audit_verify.py --tail 20

# record the current head OFF this machine, e.g. weekly: append the line to a file that is mailed / ticketed / printed
.venv/bin/python scripts/audit_verify.py --save-anchor ~/audit_anchors.jsonl

# later: prove the database still contains everything up to the last anchor
.venv/bin/python scripts/audit_verify.py --anchor-file ~/audit_anchors.jsonl
```

Exit codes: `0` intact, `1` tampering or anchor mismatch, `2` cannot verify. Administrators can also read
`GET /api/audit?limit=100&action=...` (admin bearer token required).

Backups contain the trail. Verify a backup with `--db <backup>/operational.db`.

**Automatic local anchors.** Every run of `scripts/backup_operational_db.py` (including the daily 18:00 job) appends the current chain
head to a file in your backups folder and prints whether the chain verified. That file is on the **same disk**, so it exposes
edits to the database file and tail truncation, but not a rewrite of the whole disk. **Copy `audit_anchors.jsonl` off this Mac
(email it to yourself, a ticket, a USB stick) at least weekly**; that off-host copy is what makes the trail worth relying on.

## 4. Session and sign-in controls (related)

| Control | Setting (default) | Behaviour |
|---|---|---|
| Absolute session lifetime | `AUTH_SESSION_LIFETIME_MINUTES` (480) | token expires regardless of use |
| Idle timeout | `AUTH_IDLE_TIMEOUT_MINUTES` (60; `0` disables) | unused session is revoked and stays revoked across processes |
| Per-account lockout | `AUTH_MAX_FAILED_ATTEMPTS` (5) / `AUTH_LOCKOUT_MINUTES` (15) | sliding window |
| Per-address throttle (REST API only) | `AUTH_IP_MAX_FAILED_ATTEMPTS` (20; `0` disables) | counts failures from the socket address across all usernames; a success does **not** reset it. `X-Forwarded-For` is ignored on purpose. |

Limitations: the idle clock is per process (a session first seen by another process starts its idle clock there; the
absolute lifetime still bounds it). The Streamlit sign-in form does not pass a client address, so only the per-account
lockout protects it. Behind a reverse proxy every client shares the proxy's address; do not enable the address
throttle there without first configuring trusted-proxy handling (not implemented).

## 5. Retention

The trail is append-only and is never pruned by the application. Decide a retention period with your records-management
owner; archive by copying a verified backup and recording its anchor. There is no purge tool by design.

## 6. Known gaps against typical workplace audit requirements

1. No read-access / search logging.
2. Anchors are written automatically but only to the same disk; copying them off-host is manual.
3. No signed timestamps.
4. No SIEM export. Rows can be read with the API or the CLI.
5. **PostgreSQL (verified 2026-10-11 on PostgreSQL 16, a disposable local container):** the migration's triggers refuse UPDATE, DELETE and
   **TRUNCATE**, 50 concurrent writes across 5 threads do not fork the chain, and tampering by a user who disables the triggers is detected
   by `verify` (`scripts/postgres_audit_check.py`, `tests/test_postgres_integration.py`). Two defects were found and fixed by that run:
   TRUNCATE was not blocked, and concurrent writers could have forked the chain (now serialised with a transaction-scoped advisory lock).
   Not verified on managed cloud PostgreSQL services. A database owner or administrator can still disable the triggers; `verify` then
   exposes edits, but an off-host anchor is still needed against a full rewrite.
