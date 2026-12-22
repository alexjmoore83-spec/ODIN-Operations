# Known Issues and Roadmap

- **P0**: blocks the stated acceptance conditions.
- **P1**: needed before any shared or remote use, or before relying on analytic output.
- **P2**: important hardening and tech debt.
- **P3**: polish.

Sources are linked per item.

## P0 — Acceptance conditions

| # | Item | Action | Ref |
|---|---|---|---|
| — | No open acceptance conditions in the community edition | — | — |

## P1 — Analytics, data and deployment

| # | Item | Options | Ref |
|---|---|---|---|
| P1-2 | **Syndication clustering** recall 0.606 (greedy exemplar-only merging) | Transitive/linkage clustering for near-duplicates; corroboration counts from merged clusters | same |
| P1-3 | **Scoping relevance** precision 0.828 (keyword collisions) | Add relevance filtering (topic classifier or analyst triage queue) on top of provenance scoping; keep provenance as the authoritative citable scope | same |
| P1-5 | **Server-side sessions / IdP** (cookie not HttpOnly; no idle timeout; no per-IP rate limit; single-host revocation file) | Authenticating reverse proxy or OIDC/Easy Auth with HttpOnly cookies; proxy rate limiting; shared revocation store (DB/Redis) **[OWNER: hosting choice]** | [SECURITY.md](SECURITY.md) §2 |


## P2 — Hardening and tech debt

| # | Item | Action |
|---|---|---|
| P2-1 | Missing service-level `user=`: `ChangeDetectionService.update_status/evaluate_watchlist/explain_detection`, `WatchlistService.delete/enable/disable_watchlist`, `save_synthesis_as_finding`; `explain_detection` calls the agent without `user` | Add parameters and enforce access at the service boundary |
| P2-2 | Catalog API endpoints (`/documents`, `/narratives`, `/themes`, `/network`, `/coordination`, `/propagation`) and the global catalog are visible to all authenticated analysts | Policy decision, then implement (e.g. restrict to unscoped users) |
| P2-3 | **Postgres + Alembic-only schema** | Use Alembic as the only schema source (no `create_all` path) and move multi-user deployments to Postgres. Test migrations on copies (`alembic -x db_url=... upgrade head`) |

| P2-5 | `get_investigation_documents` loads all in-scope rows, then slices | Push `limit` and count into SQL |
| P2-6 | Settings changes are in-memory only | Persist with an audit trail, or document as session-only |

| P2-8 | Detector smaller issues: eigenvector silent degree fallback (add explicit flag), recent window unbounded above `reference_time`, `analyze_narrative_profile` fixed `0.85`, integer-pair coordinates in `COORDINATE_REGEX` | Fix in the respective modules (UI already discloses) |
| P2-9 | Lockout state per process, in memory | Shared store with the revocation store (P1-5) |
| P2-10 | Run IDs minted in local time while timestamps are UTC (INFERRED) | Mint run IDs from UTC |
| P2-11 | **Entity extraction false positives**: acronym organisations match case-insensitively (for example Romanian "un" → `ORG:UN`), and capitalised phrases are typed as PERSON (for example "Countering Disinformation") | Match all-caps acronyms case-sensitively; add language-aware stoplists; keep entity counts labelled descriptive (`docs/ANALYTICAL_VALIDATION_REPORT.md` §8) |

| P2-13 | **Flaky-test watch**: `tests/test_evidence_integrity.py::test_validation_audit_log_names_actor` failed once in an order-dependent way. It did not reproduce in the final runs (latest: 1109 passed) | If it recurs, run with `-p randomly`/reordering to isolate shared state (likely a log handler or audit fixture) |


## P3 — Polish

| # | Item | Action |
|---|---|---|
| P3-1 | Light-mode `st.dataframe` uses a CSS invert filter (base theme is dark) | Native light theming when Streamlit supports per-session themes, or a dual config |
| P3-2 | **Safari verification** not done by automation (2026-10-11: the user viewed the portal in Safari manually; that is an observation, not a test) | Enable Safari automation (`safaridriver --enable`) or work through a manual checklist |
| P3-3 | Focus outline remains on HOME nav row after programmatic navigation | Blur the active element after navigation callbacks |

| P3-7 | Navigation map duplicated in `app/ui/home_widgets.py` and `app/main.py` | Move to an importable `app/ui/nav.py` |
| P3-8 | Older docs in `docs/` (architecture, testing, operator manual, PHASE_* reports) predate the takeover | Review and refresh or mark historical |

## Resolved after the first documentation pass (VERIFIED by the lead with tests)

IDs are kept so that earlier references still resolve.

| # | Item | Resolution |
|---|---|---|
| P1-6 | Citation look-alike bypass | `LOOKALIKE_CITATION_REGEX`. Look-alikes are reported in `malformed_citations`, counted invalid and neutralized (S-35; `tests/test_takeover_regressions.py::test_citation_lookalikes_are_rejected_and_neutralized`). Validation re-run: 0/108 survive |
| P2-4 | `alembic`/`urllib3` undeclared; minimums below tested versions | `alembic>=1.13.0`, `urllib3>=2.0.0` and a `streamlit>=1.65.0` floor added to `requirements.txt` and `pyproject.toml`. Optional follow-up: a lock file |
| P2-7 | `validate_citations` `TypeError` on non-string input | Non-string input is coerced (S-36; `test_validate_citations_tolerates_non_string_input`). Robustness re-run: 108/108 |
| P3-4 | Light `accent_amber` 4.31:1 on `bg_sunken` | `#B45309` → `#A34B07`, now ≥ 5.06:1 on every light surface. `tests/test_theme.py` covers all six surfaces and 12 inks in both modes |
| P3-5 | Empty-DB Evidence warning | Now an `st.info`: "No document with ID #… exists in this database (the corpus may be empty)." |
| P3-6 | Harness `loginVisible` false positive | Heuristic fixed. Final re-captures report 0 `loginVisible` |


| Item | Resolution |
|---|---|
| **Undated sources presented as published at collection time** (the temporal views read `published_at` only) | `app/investigations/scoping.undated_document_ids`. The scope summary `publication_range` excludes collection-time placeholders and reports `documents_publication_date_unknown`. UI records set `published_at=None` for undated documents. Home KPIs, report propagation/volume sections and the AI context ("NOT STATED BY SOURCE"; excluded from propagation) all honour it. Tests: `tests/test_undated_sources.py` (6) |
| **P2-14** `portal.sh start --real` banner always said "using data/odin.db" | It now prints "REAL MODE: using DATABASE_URL from .env (default: data/odin.db)". The usage comment at the top of the script still says "uses data/odin.db" (cosmetic) |
| Light-mode hero globe rendered with the dark asset / CSS filter artefact | `app/ui/assets/hero_globe_light.svg`, theme-aware selection in `components.render_hero`, CSS filter fix (`docs/screenshots/light_globe_fix/`) |
| Empty install showed an unexplained blank Home | "Welcome · clean workspace" getting-started panel (`app/ui/dashboard.py`); covered by an empty-DB Home test |
| `portal.sh` could only serve `data/odin.db` | `sh scripts/portal.sh start --db PATH` (safe mode on a disposable copy of any DB) |
| Capture harness could not prove a run left the DB untouched | Row counts recorded before/after; `db_mutations` reported |

## Owner decision checklist

1. Operational reset: Option 1 (switch `DATABASE_URL` to a clean DB) or Option 2 (approval-gated in-place cleanup) (P1-4, P1-8a).
3. Coordination semantics: what counts as legitimate syndication (P1-1).
4. Relevance filtering approach (P1-3).
5. Hosting and identity provider for any non-local use (P1-5).
6. Catalog visibility policy for scoped analysts (P2-2).
8. Rotate the local admin password (P0-3).
9. Git cleanup of tracked archives, then the commit (P0-1, P0-2).
