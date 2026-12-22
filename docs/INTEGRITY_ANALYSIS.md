# Information Integrity Analysis

**Status:** implemented, tested, and deliberately **not validated** as an analytical instrument.
This document describes what the feature does, how to use it, what the tests prove, and what they do not.

| | |
|---|---|
| Added | 2026-10-26 |
| Code | `app/integrity/`, `app/ui/integrity.py`, `app/api/integrity_routes.py`, `app/reporting/integrity_section.py` |
| Migration | `alembic/versions/b7e2d4c9a1f0_information_integrity_analysis_tables.py` (head `b7e2d4c9a1f0`) |
| UI | **🧪 INTEGRITY** page, seven tabs, case-scoped |
| API | `GET/POST /api/integrity/...` (34 routes, bearer authentication) |
| Reports | Analyst report sections 14–19 |
| Tests | `tests/test_integrity_service.py`, `tests/test_integrity_api.py`, `tests/test_integrity_ui.py`, plus the existing language/framing/cross-lingual unit suites |

---

## 1. What the capability is for

The Integrity workspace supports a claim-centric, evidence-linked workflow:

1. extract checkworthy statements with exact offsets into the **original** text;
2. record which pieces of stored material support, contradict, or merely contextualise each claim;
3. suggest a verification status from that evidence while leaving the decision to an analyst;
4. detect candidate persuasive-framing techniques without asserting intent or falsity;
5. compare claims across languages and cluster only anchored `likely_same_claim` pairs;
6. record **observed** provenance links and distinguish “earliest observed” from “origin”;
7. test typed attribution hypotheses with supporting and contradicting evidence and a capped confidence ceiling;
8. record intended audience, observed distribution, measured exposure, and demonstrated effect as four separate things.

Everything is **derived analysis**: original documents, evidence excerpts, translations, and publication timestamps are never rewritten. Derived rows carry the method and method version that produced them, are versioned in `analysis_revisions`, and produce tamper-evident audit events.

The short version of the epistemic contract:

> The platform can show what was said, where it was observed, how a sentence tries to persuade, and what evidence an analyst linked to a claim. It cannot establish intent, coordination, foreign direction, ownership, or audience effects from content alone.

---

## 2. Non-negotiable analytical rules

These rules are enforced in `app/integrity/service.py`, `app/integrity/verification.py`, `app/integrity/attribution.py`, `app/integrity/audience.py`, and the cross-language matcher. They are covered by tests.

| Rule | Implementation |
|---|---|
| **No evidence is not falsity** | A claim with no linked support or contradiction is `unverified` / `requires_review`, never `contradicted`. Context-only evidence becomes `insufficient_evidence`. |
| **Automated suggestions are labelled** | Extracted claims start `origin='automated'`, `review_status='unreviewed'`; an analyst decision sets `origin='analyst'`. Reports state that only `origin=analyst` rows are analyst decisions. |
| **Non-factual statements get no truth value** | Opinion, prediction, question, rhetoric, and satire markers are `not_verifiable`, not “false”. |
| **Independence, not link count** | Supporting/contradicting links that share an `independence_key` (same wire item, press release, post, or document) count once. The evidence summary reports duplicate groups. |
| **Framing is candidate detection** | A technique label describes how a sentence tries to persuade. It does not establish falsity, intent, propaganda, coordination, or attribution. Every candidate carries alternatives. |
| **A shared subject is not the same claim** | Cross-language clustering links only pairs labelled `likely_same_claim` above a fixed threshold. `related_topic` and `possible_contradiction` never link. |
| **Earliest observed is not origin** | `compute_origin` returns `earliest_observed_only` with an explicit caveat. “Established” origin requires an analyst reference to an earlier publication. |
| **Attribution is layered and capped** | Publisher, operator, owner, funder, director, and state control are separate relationship types. Confidence is limited by evidence category and independence; content alone cannot demonstrate ownership. |
| **Audience is aggregate only** | No individual profiles, no susceptibility ranking, no inference of sensitive political attributes about identifiable people. |
| **Access control at the service boundary** | Reads use `require_investigation_access`; writes use `require_case_action`. The API maps denial to 403 and absent to 404 without revealing case contents. |
| **Prompt-injection-safe** | The new paths are deterministic and make no model calls. No document text is sent to an external model. |

---

## 3. Architecture

```
original documents / evidence / translations      (existing tables, never rewritten)
                 │
                 ▼
app/integrity/extraction.py  ── language profile, claim spans, framing candidates
                 │
                 ▼
app/integrity/service.py     ── access checks, persistence, revisions, audit
      │            │
      │            ├── app/integrity/verification.py   status taxonomy + evidence summary
      │            ├── app/integrity/statements.py     statement typing / checkworthiness
      │            ├── app/integrity/frames.py         framing lexicon + repetition
      │            ├── app/integrity/crosslingual.py   concept/claim matching + clustering
      │            ├── app/integrity/attribution.py    relationship types + confidence ceiling
      │            └── app/integrity/audience.py       four-kind separation
      ▼
derived tables ──► UI (7 tabs) / REST API (34 routes) / analyst report §§14–19
```

### 3.1 Supported languages

Built-in language identification and language-specific normalisation cover:

`en`, `fr`, `es`, `pt`, `de`, `tr`, `ru`, `uk`, `ar`, `fa`, `ur`, `hi`, `zh-Hans`, `zh-Hant`, plus Arabizi (`ar-Latn`) and romanised Russian (`ru-Latn`).

The registry is pluggable: `register_language(...)` adds a language with its own script and function-word cues. Limitations are explicit: Arabic dialect is reported only as a marker-word note; Dari is not separated from Iranian Persian; other Cyrillic and Devanagari languages are not registered; simplified/traditional Chinese uses a small built-in table, not OpenCC.

### 3.2 Tables added by the migration

`claims`, `claim_evidence_links`, `frame_observations`, `claim_clusters`, `claim_cluster_members`, `provenance_links`, `origin_assessments`, `attribution_hypotheses`, `attribution_evidence`, `audience_assessments`, `language_annotations`, `analysis_revisions`, `translation_revisions`.

The metadata now has **36 tables**. `tests/test_database_compatibility.py` asserts the count and the presence of the integrity tables. The migration upgrades from the previous head, supports `downgrade -1`, and re-upgrades; a fresh `Base.metadata.create_all()` creates the same schema.

---

## 4. Workflows

### 4.1 Analysis and coverage

- **Analyze case** runs extraction over up to 200 in-scope documents, then optionally rebuilds cross-language clusters.
- **Analyze document** is restricted to documents in the investigation's authoritative scope.
- Re-running analysis is idempotent for unchanged text: existing derived rows are not duplicated, and analyst reviews are preserved.
- The Overview tab reports documents in scope/analyzed, claim counts, verifiable counts, framing counts, cluster counts, provenance links, attribution hypotheses, audience assessments, and the review backlog. Every number is derived from stored rows.

### 4.2 Claims and verification

Claim extraction retains:

- factual claims and attribution reports (always retained when checkworthy);
- other statement types above the checkworthiness threshold, marked downstream as `not_verifiable` when appropriate;
- exact `passage_start` / `passage_end` offsets and a SHA-256 of the passage.

Verification statuses: `supported`, `contradicted`, `partly_supported`, `misleading_context`, `outdated`, `disputed`, `unverified`, `insufficient_evidence`, `not_verifiable`, `requires_review`.

`partly_supported`, `misleading_context`, and `outdated` are **analyst-only**. Automation never suggests them. “High” confidence is never suggested automatically.

Evidence links use the relations `supports`, `contradicts`, `context`, and `mentions`. A link may point to a document, an evidence token, or an external reference. Linking a document outside the case scope is rejected.

**Evidence candidates** are token-overlap leads, not evidence. Each is returned with `status='lead_only'` and a caveat.

### 4.3 Framing

Framing observations are sentence-level candidates from a multilingual lexicon with a configurable taxonomy (15 categories, DISARM cross-references). Every row records the reason, alternatives, confidence, language, method, and version. Analysts can accept, dispute, or reject a candidate with a mandatory note. Disputing requires a note.

There is also a **repetition report**: repeated sentences across sources with benign explanations attached (wire syndication, quoted official statements, press releases, boilerplate, translation, organic copying, collection artefacts). Repetition is never a coordination verdict.

### 4.4 Cross-language claims

Clustering uses concept keys, anchors (numbers, dates, names), and weighted similarity. Only `likely_same_claim` edges above `0.55` are linked. Clusters store pairwise scores and verdicts so an analyst can inspect why two passages were grouped. Reviewed clusters survive a rebuild; only unreviewed clusters are replaced.

A cluster can be promoted to a `Narrative` with `confidence=0.0` and a description stating that promotion does not validate the narrative. Re-promotion is idempotent.

Translation-assisted comparison is used only when an existing `DocumentTranslation` row is present. The platform does not translate live during this workflow.

### 4.5 Provenance and origin

Provenance links distinguish:

- `basis='observed'`: shared text or an explicit hyperlink in the records;
- `basis='inferred'`: weaker similarity-based suggestions.

Direction is recorded only when supported. A near-duplicate link ordered by publication timestamp uses `direction_basis='timestamp'`; an explicit hyperlink uses `direction_basis='explicit'`. Links carry alternative explanations (syndication, quotation, translation, collection artefacts).

`compute_origin` creates or refreshes an `OriginAssessment` with status `unresolved` or `earliest_observed_only`. Recording an “established” origin requires an analyst reference and basis, and is versioned.

### 4.6 Attribution

Relationship types are separate and typed: `publisher`, `operator`, `ownership`, `funding`, `direction`, `state_control`, `affiliation`, `personnel`, and related categories. The relationship-type catalogue includes warnings that a technical or content relationship does not imply control.

Each hypothesis records:

- subject, actor, relationship type, statement, methodology;
- supporting and contradicting evidence by category (`documentary`, `financial`, `technical`, `content`, `testimony`, `circumstantial`, ...);
- unproven links and alternative explanations;
- an `assessment_json` snapshot of the rule-based assessment (max confidence, independent items, categories, contradictions).

Confidence rules cap the analyst’s choice: content similarity alone cannot support ownership; “high” requires multiple independent items, at least two evidence categories, and a methodology. An accepted hypothesis keeps the analyst’s confidence until the analyst changes it. Adding contradicting evidence lowers the cap but does not silently rewrite an accepted decision.

### 4.7 Audience

Four kinds are stored separately and validated:

| Kind | Requires |
|---|---|
| `intended_audience` | A qualified hypothesis; cannot be “high” confidence, cannot name an individual subject |
| `observed_distribution` | Aggregate platform/language/date counts; no exposure or effect metrics |
| `measured_exposure` | A named metric, value, definition, and source |
| `demonstrated_effect` | A research method; effects are never inferred from engagement |

The distribution summary reports availability, **not exposure**, and exposes “intended audience signals” only as `hypothesis_inputs_only` with alternatives. No user- or profile-level fields are returned.

---

## 5. UI

The **🧪 INTEGRITY** page is case-scoped and appears in the sidebar navigation. It renders seven tabs:

1. **Overview** — coverage, review backlog, validation status, run-extraction action.
2. **Claims** — filter, inspect offsets/evidence/revisions, link evidence, record an analyst decision.
3. **Framing** — candidate observations, taxonomy, alternatives, review actions, repetition report.
4. **Cross-language** — clusters, pairwise scores, member claims in original text, accept/reject, promote to narrative.
5. **Provenance** — observed/inferred links, direction basis, alternative explanations, origin computation/research.
6. **Attribution** — typed hypotheses, evidence, assessment, review.
7. **Audience** — the four kinds, aggregate distribution, exposure/effect fields.

The page does not write rows on render. Actions rerun the page after writing; success banners are transient, so the authoritative result is the persisted row and audit event.

---

## 6. REST API

Base path: `/api/integrity`. All routes require a bearer session. Investigation-scoped routes enforce case access.

| Method | Path | Purpose |
|---|---|---|
| GET | `/investigations/{id}/overview` | Coverage and review backlog |
| POST | `/investigations/{id}/analyze` | Analyze in-scope documents + optional clustering |
| POST | `/investigations/{id}/documents/{doc_id}/analyze` | Analyze one in-scope document |
| GET | `/investigations/{id}/languages` | Language distribution |
| POST | `/investigations/{id}/documents/{doc_id}/language` | Annotate detected language |
| POST | `/investigations/{id}/documents/{doc_id}/language/correct` | Record analyst correction |
| GET | `/investigations/{id}/claims` | List claims |
| GET | `/claims/{claim_id}?investigation_id=` | Claim detail + evidence + suggestion |
| GET | `/claims/{claim_id}/evidence-candidates` | Token-overlap leads |
| POST | `/claims/{claim_id}/evidence` | Link evidence |
| POST | `/claims/{claim_id}/review` | Record analyst decision (rationale required) |
| GET | `/framing/taxonomy` | Framing taxonomy |
| GET | `/investigations/{id}/frames` | Framing observations |
| POST | `/frames/{frame_id}/review` | Review a framing candidate |
| GET | `/investigations/{id}/repetition` | Repetition with alternatives |
| POST | `/investigations/{id}/clusters/build` | Rebuild unreviewed clusters |
| GET | `/investigations/{id}/clusters` | List clusters |
| POST | `/clusters/{cluster_id}/review` | Accept/reject a cluster |
| POST | `/clusters/{cluster_id}/promote` | Promote to a reviewable narrative |
| POST | `/investigations/{id}/provenance/build` | Build observed provenance links |
| GET | `/investigations/{id}/provenance` | List provenance links |
| POST | `/origin/compute` | Earliest-observed assessment |
| GET | `/origin?investigation_id=` | Read origin assessment |
| POST | `/origin/research` | Record earlier-publication research |
| GET | `/attribution/relationship-types` | Typed catalogue + warnings |
| GET | `/investigations/{id}/attribution` | List hypotheses |
| POST | `/investigations/{id}/attribution` | Create hypothesis |
| POST | `/attribution/{id}/evidence` | Add supporting/contradicting evidence |
| POST | `/attribution/{id}/reassess` | Recompute assessment |
| POST | `/attribution/{id}/review` | Accept/modify/dispute/reject |
| GET | `/investigations/{id}/audience/distribution` | Aggregate distribution |
| GET | `/investigations/{id}/audience` | List audience assessments |
| POST | `/investigations/{id}/audience` | Record assessment |
| GET | `/investigations/{id}/revisions` | Version history, optionally by object type |

Validation errors return 400; request-shape errors return 422; unauthorized case access returns 403; a nonexistent case returns 404.

---

## 7. Reports

`generate_analyst_report` now appends six sections after the original thirteen:

| Section | Content |
|---|---|
| 14. Claims and Verification | Claim table with status, confidence, origin/review status, evidence-link count, excerpt |
| 15. Framing Observations | Candidate counts, category counts, per-observation reason and alternatives |
| 16. Cross-Language Relationships | Cluster members, languages, pairwise scores, review status |
| 17. Provenance and Narrative Origin | Observed vs inferred links, direction basis, origin status and caveat |
| 18. Attribution Assessment | Typed hypotheses, evidence, cap, contradictions, alternatives, status |
| 19. Audience, Distribution and Effects | Four kinds kept separate; availability is not exposure |

Report generation reads via the audited `system_context=True` path. If integrity analysis cannot be read, sections 14–19 state that the analysis is unavailable rather than failing the report.

The executive brief and the original 13 sections are unchanged.

---

## 8. Validation status: what is proven and what is not

### 8.1 Proven by the automated suite

On 2026-10-26 the full suite produced:

```
1814 passed, 7 skipped, 1 xfailed
```

The integrity tests specifically verify:

- offsets index the original text, which is not rewritten;
- re-analysis is idempotent and preserves analyst review;
- non-factual statements are `not_verifiable`;
- no-evidence and context-only claims are never `contradicted`;
- syndicated copies count once as independent corroboration;
- a shared subject (Aleppo) does not merge a different claim;
- reviewed clusters survive a rebuild;
- promotion creates a reviewable narrative with zero confidence;
- provenance direction is recorded only with a timestamp or explicit link;
- “earliest observed” is never called the origin;
- content evidence cannot demonstrate ownership, and high attribution confidence requires multiple categories;
- contradicting evidence lowers the ceiling without silently rewriting an accepted decision;
- audience kinds are separated and individual subjects are rejected;
- access control is enforced at the service boundary and at the API;
- the 19-section report contains the expected integrity sections;
- the UI persists extraction and review and writes audit events;
- every page renders on an empty database without writing rows;
- HTML interpolation in the new page is escaped or justified.

These are **engineering** properties. They do not establish analytical accuracy on real-world material.

### 8.2 Developer-authored synthetic evaluations

`docs/integrity_eval/` contains evaluations written by the same developer who wrote the methods. They are useful for regression testing and rough orientation, **not independent validation**. They were not annotated by multiple coders, not sampled from real media, and some positives were written with the lexicon in mind.

| Evaluation | Test-split result | Caveat |
|---|---|---|
| Language identification | accuracy 0.972 (105/108; Wilson 95% 0.921–0.991) | Parallel synthetic sentences; written after the rules |
| Statement typing | accuracy 0.941 (96/102; Wilson 95% 0.878–0.973) | Single author's labels; no inter-annotator agreement |
| Framing candidates | micro precision 0.973, recall 0.807, F1 0.883; macro F1 0.879; negative-control FPR 0.073 (3/41) | Same author wrote the lexicons; recall is optimistic |
| Cross-language matching | `likely_same_claim` precision 1.000 (13/13), recall 0.481 (13/27), F1 0.650; 4-way accuracy 0.581; false-merge rate 0.000 on related/unrelated and hard negatives | Developer-authored pairs; test split used once here |
| Multilingual coordination pairs | see `coordination_multilingual_results.json` | Separate pre-existing detector; synthetic, unvalidated for real data |

The cross-language test set contains **zero false merges** in this synthetic sample, but recall is only 0.48. Translation-assisted comparison changed 4/13 correct to 4/13 correct on its small subset: no measured improvement.

Do **not** cite these numbers as evidence of real-world performance.

### 8.3 Not validated

- Real-world claim extraction coverage and precision.
- Real-world framing detection; lexicon recall on unseen rhetoric is unknown.
- Real-world cross-language matching, especially paraphrase, dialect, and low-resource languages.
- Any causal claim about audience exposure or effects.
- Any attribution conclusion drawn from content alone.
- The coordination detector remains provisional and unvalidated; see `docs/COORDINATION_DETECTOR_DESIGN.md`.

---

## 9. Known limitations

1. **Evidence candidates are token-overlap leads.** They can miss paraphrases and can suggest topically related but evidentially irrelevant material.
2. **No live retrieval.** The system evaluates stored records. It does not search the web or fetch a cited page during review.
3. **Translation-assisted comparison is opportunistic.** It uses existing `DocumentTranslation` rows only; it does not translate on demand.
4. **Language identification is heuristic.** Short texts, mixed scripts, dialects, and closely related languages are error-prone. Analyst correction is preserved separately from the detected value.
5. **Framing is a lexicon.** It detects cue patterns, not rhetorical intent. Sarcasm, quotation, and reported speech can look like use.
6. **Cross-language clustering has low measured recall.** Absence of a cluster is not evidence that narratives are language-specific.
7. **Provenance is observational.** A timestamp ordering is not proof of copying; a hyperlink is not proof of influence.
8. **Origin is usually unresolved.** “Earliest observed” is a statement about the collection, not the world.
9. **Attribution evidence categories are analyst-supplied.** The platform caps confidence but cannot verify that a registry extract or filing is authentic.
10. **Audience data is sparse.** Distribution is availability, not exposure; effects require external research.
11. **Scale caps.** Analysis processes at most 200 documents per run by default; clustering and provenance have their own caps. Large cases require repeated runs and remain partial.
12. **No independent validation.** All accuracy figures above come from synthetic, developer-authored data.

---

## 10. Running it

### 10.1 Apply the migration to a disposable database

Never point this at a protected operational database. Use a temporary SQLite file:

```bash
TMP=$(mktemp -d)
python3 -m alembic -x db_url="sqlite:///$TMP/integrity.db" upgrade head
python3 -m alembic -x db_url="sqlite:///$TMP/integrity.db" downgrade -1
python3 -m alembic -x db_url="sqlite:///$TMP/integrity.db" upgrade head
```

A fresh schema can also be created directly with `Base.metadata.create_all()`; it produces the same 36 tables.

### 10.2 Use the UI

1. Sign in as an administrator or an analyst authorized for the case.
2. Select the case in the sidebar.
3. Open **🧪 INTEGRITY**.
4. Use **Overview → Run extraction**.
5. Review claims, framing, clusters, provenance, attribution, and audience in their tabs.
6. Record analyst decisions with a rationale. Decisions are versioned and audited.

### 10.3 Use the API

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"...","password":"..."}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')

curl -s -X POST "http://127.0.0.1:8000/api/integrity/investigations/1/analyze" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"limit":50,"only_unanalyzed":false,"include_frames":true,"cluster":true}'

curl -s "http://127.0.0.1:8000/api/integrity/investigations/1/claims" \
  -H "Authorization: Bearer $TOKEN"
```

### 10.4 Run the tests

```bash
python3 -m pytest -p no:cacheprovider -o addopts="" -q \
  tests/test_integrity_service.py tests/test_integrity_api.py tests/test_integrity_ui.py
```

The full suite is hermetic and never touches `data/`.

---

## 11. Research and data needed before operational use

To turn this from a tested workflow into a validated instrument, the following are required:

1. **Independently labelled claim corpora** in each supported language, with adjudicated verification statuses and source-quality judgements.
2. **A framing corpus** annotated by multiple trained coders, including quotation, reported speech, sarcasm, and benign urgency, with inter-annotator agreement reported.
3. **A cross-language claim corpus** sampled from real media, including hard negatives (same event, different claim; contradiction; paraphrase), with native-speaker review.
4. **Provenance ground truth** for syndication and republication chains, so precision and direction accuracy can be measured rather than assumed.
5. **Attribution case files** with documentary, financial, and technical evidence, plus negative controls where content similarity exists without control.
6. **Audience research designs** (surveys, panels, platform aggregates with documented definitions) before any effect claim is made.
7. **A red-team review** of prompt-injection and data-poisoning paths before any model-assisted extension is enabled.
8. **A decision on coordination definitions** (the unresolved Q1–Q5 policy questions) and real labelled coordination data.

Until those exist, the correct description is:

> A working, tested, evidence-linked analysis workflow with clearly labelled machine suggestions and analyst decisions. Its analytical accuracy on real-world material is unknown.
