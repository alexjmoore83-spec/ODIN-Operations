# Analytical Validation Report — Beta v2

**Spec version:** `analytical-validation-beta-v2.0` · **Results file:** `docs/analytical_validation/results_2026-10-10.json` (generated 2026-10-10T17:57:18Z)
**Environment:** Python 3.14.3, numpy 2.4.3, pandas 2.3.3, scikit-learn 1.9.1, networkx 3.6.1, scipy 1.17.1

> **These are synthetic results. They are NOT real-world operational performance.**
> They show how the platform's detectors behave on generated data where the ground truth is
> known by construction. Real collection has distributions, adversaries, languages and
> data-quality failures that this generator does not model.

---

## 1. Summary

The held-out split was run once against thresholds declared in advance. Result: **38 PASS, 15 FAIL, 4 REPORT_ONLY, 1 NOT_COMPUTABLE**. Reproducibility: the held-out split was re-run in the same process, and all 10 suites produced identical results.

| Area | Verdict | Main finding |
|---|---|---|
| Citation firewall | **PASS** | 861/861 invalid citations rejected and 288/288 valid ones accepted, across 8 token types |
| Temporal windows (velocity/acceleration) | **PASS** | 120/120 exact; uses publication time, not ingestion time |
| Narrative lifecycle | **PASS** | 80/80 peak day, peak volume and formula fields; phase label agreed with generative class 80/80 |
| Network metrics (disconnected graphs) | **PASS** (after fix) | Betweenness treated tie strength as distance (fixed). Eigenvector reference not computable on disconnected graphs |
| Propagation (observed ordering) | **PASS** | 150/150. True-origin inference is only 0.70, and 1/43 when the origin was not collected |
| Provenance scoping / isolation | **PASS** | 0 cross-investigation leaks, 0 synthetic leaks |
| **Relevance of scoped documents** | **FAIL** | 0.828 precision. There is no relevance filter, so keyword collisions enter scope |
| **Coordination detection** | **FAIL** | Account-level F1 0.573. **All 30 wire-syndication controls were flagged.** Heavy-edit groups: 0/18 detected |
| **Near-duplicate syndication clustering** | **FAIL** | Pairwise recall 0.606. Corroboration count error 0.888 |
| **Theme separation under keyword collision** | **FAIL** (marginal) | Collision merge rate 0.225 against a ≤ 0.20 limit |
| Robustness | **PASS** | 107/108 graceful. One remaining crash is outside this write scope |

---

## 2. What changed and why (audit findings addressed)

| Audit finding | Resolution |
|---|---|
| Circular scoping ground truth; SCN-07 "Irrelevant Keyword Collision" counted as a true positive | `AnalyticalEvaluator.evaluate_investigation_scoping` now scores against `expected_relevance`. The circular provenance check is still reported, but it is labelled as such. In v2, relevance comes from the generator's topic labels, with real ingestion (`ingest_or_reconcile_record`) feeding the real scoping functions. |
| Coordination circularity (seed posts identical text within 0–45 s; detector checks 300 s) | The independent generator sweeps jitter beyond 300 s, light and heavy edit rates, and group sizes. It also adds **negative controls**: wire syndication, organic bursts and organic quoting. |
| `verify_ground_truth.py` centred its window on `coord_actor%` and used seeded narrative links | Rewritten. Detectors run over full generated corpora, and labels are used only for scoring. No persistent DB is opened. `verify_propagation_all.py` and `verify_coordination.py` were reworked the same way (see §9). |
| Tautological tests | Replaced: the contradiction check now uses the platform stance classifier, the scope and the citation firewall; the validation boundary goes through the production `save_synthesis_as_finding`; the thematic check compares detector output with `expected_platform_count`; the harness checks invariants instead of `isinstance(bool)`. |
| Unused ground truth | `benchmarks/evaluator.py` evaluates `deterministic_ground_truth` as critical `ground_truth:<key>` criteria. A test enforces that every key is either evaluated or explicitly declared descriptive. The M3 evaluator gained a phase that compares all 9 machine-checkable `expected_*` fields with platform output. |
| No F1; harness defaulted to live `SessionLocal`; absolute paths; arbitrary grounding score | F1 is reported with a world-level bootstrap CI. `BenchmarkHarness` requires an explicit session. `run_nvidia_benchmark.py` resolves paths relative to the repo, requires `--database-url`, looks up credentials only at run time, and defines grounding as valid/(valid+unauthorized+invented) with a Wilson CI. |

---

## 3. Methodology

### 3.1 Protocol
1. **Spec first.** `app/evaluation/validation_spec.py` declares the seeds, the generator parameter ranges for both splits, and every pass/fail threshold. These were written before the first held-out execution and were not edited afterwards.
2. **Development split.** Used only to debug the harness and to find detector defects. Defects found on dev (see §7) were fixed *before* the held-out run.
3. **Held-out split.** Uses different seeds **and** different parameter ranges, and was evaluated with the declared thresholds. No detector parameter or threshold was changed in response to held-out output.
4. **Detectors run with default parameters.** Nothing is tuned: 300 s window and Jaccard 0.80 for coordination, 0.80 for syndication, KMeans for themes.
5. **Reproducibility.** The held-out split is executed twice with fresh in-memory databases, and the canonical JSON of every suite (timings excluded) is compared.

**Process disclosures.**
- The first held-out attempt crashed in the generator because its pool of synthetic source names ran out (a `StopIteration` in the harness, before any metric was computed). The pool was enlarged and the run repeated. This is a harness bug fix, not tuning.
- After the held-out run, the stance classifier's inflection gap was fixed. It was found by the legacy M3 curated check, not by held-out data, and it does not affect any v2 suite.
- The held-out table was identical before and after these changes.

### 3.2 Ground-truth generator (`app/evaluation/ground_truth_generator.py`)
The generator imports no detector module and reads no detector parameter (a test enforces this through AST import inspection). Labels are a by-product of how the data was generated.

- **Text model:** random token sequences drawn from a topic vocabulary (6 domains) mixed with generic filler. Independently generated posts share topic words but have low token overlap.
- **Coordination worlds:** background accounts post 1–k organic posts at uniform times. Positive groups re-post a campaign template per burst, with member time = burst + U(0, J) and per-token substitution, insertion or deletion at rate e. Group kinds:
  - `tight_exact`: J tight, e = 0
  - `light_edit`: J tight, e light
  - `heavy_edit`: J tight, e heavy
  - `loose_jitter`: J **> 300 s**, e light
  
  Negative controls:
  - `wire_syndication`: distinct outlets publish the byte-identical wire text, staggered by U(stagger) minutes
  - `organic_burst`: independent texts on one event inside a short window, often sharing a trending hashtag or URL
  - `organic_quote`: verbatim quote of an official statement plus independent commentary
- **Syndication worlds:** each story has an original plus wire copies from distinct sources. Copies are `exact`, `format` variants (case, whitespace, punctuation or HTML only) or `near` duplicates (token edits). Some stories add a same-source `replay`, and same-topic singleton stories are mixed in. Record order is shuffled.
- **Scoping worlds:** investigation A, an investigation B whose id textually contains A's (a trap for the `LIKE` prefilter, e.g. 3 vs 31), and a synthetic investigation S. Records cover:
  - A-relevant records
  - **keyword collisions** (potato or casino "chips" collected by the query "chip export controls")
  - B-only records
  - content shared cross-source and through same-source merges (`investigation_ids` merging)
  - records attached to A only through evidence
  - synthetic records
  - malformed metadata (non-JSON, a JSON list, truncated JSON)
  - unscoped records
  
  All records are ingested through the real `ingest_or_reconcile_record`.
- **Citation worlds:** an evidence registry for A, B and unassigned catalog evidence, using random non-sequential tokens (10% with 7 digits). Syntheses cite mixtures of 8 token types in assorted formats, plus non-canonical lookalikes.
- **Temporal cases:** per-window counts are fixed by construction. Documents are placed strictly inside windows, optionally plus documents exactly *on* a cutoff. Timestamps use mixed representations (aware UTC, non-UTC offsets, ISO-Z, naive). Some timestamps are missing or malformed. Collection timestamps are drawn from a different distribution (bulk collection near the reference time).
- **Lifecycle cases:** daily counts follow a generative class: growing, peaking (1–2 days before the end), declining, or emerging (fewer than 10 documents). Timestamps carry UTC offsets of up to ±12 h. Collection times follow a backfill profile.
- **Theme worlds:** confusable families share surface keywords across unrelated narratives:
  - chip: semiconductor / potato snack / casino
  - port: maritime / software / wine
  - virus: computer / influenza
  - bank: river / central
  - strike: labor / military / lightning
  - crane: construction / bird
- **Network graphs:** 2–7 disconnected components. Components of size ≥ 8 are built as two dense blocks joined by one bridge (two planted communities). Repeated `@mentions` produce edge weights, and isolated accounts are added.
- **Propagation cascades:** platforms are entered in a random true order with positive lags. With probability `p_origin_missed`, the origin platform's posts made before the second platform's entry are not collected. About 5% of records have unparseable timestamps.

**Generator limitations:** the bag-of-words text has no syntax, paraphrase or multilingual content, so near-duplicates are token edits rather than human rewrites. Coordination is limited to template reposting (no role-specialised networks, no slow-burn persona building). Every timestamp is accurate except the injected malformed ones. Collection gaps are modelled only for the propagation origin. Results therefore bound *mechanical* behaviour and do not predict real-world accuracy.

### 3.3 Datasets

| Split | Master seed | Coordination | Syndication | Scoping | Citations | Temporal | Lifecycle | Themes | Network | Propagation |
|---|---|---|---|---|---|---|---|---|---|---|
| development | 20261010 | 12 worlds / 748 accounts / 35 groups | 4 worlds / 411 appearances / 109 stories | 3 worlds / 103 scoped | 3 worlds / 183 citations | 30 cases | 20 cases | 6 worlds / 462 docs | 6 graphs | 30 cascades |
| **held-out** | **7340021** | 40 worlds / 3,853 accounts / 149 groups | 15 worlds / 2,625 appearances / 592 stories | 10 worlds / 500 scoped | 10 worlds / 1,149 citations | 120 cases | 80 cases | 20 worlds / 1,723 docs | 25 graphs | 150 cascades |

Per-suite seed = `master_seed × 1000 + offset`. For example, held-out coordination = 7340021001; all seeds are listed in the JSON. Parameter ranges differ between splits. For example, held-out coordination jitter beyond 300 s is 350–3600 s versus 400–1500 s on dev, held-out light-edit rate is 0.05–0.15 versus 0.03–0.10, and held-out theme families are bank, strike, crane and chip versus chip, port and virus on dev.

### 3.4 Metric definitions and denominators
- **Coordination, account level:** unit = an account in a world. Positive = member of a generated coordinated group. Predicted positive = listed in `participating_accounts`. Precision = TP/(TP+FP); recall = TP/(TP+FN); FPR = FP/(FP+TN); FNR = FN/(FN+TP). F1 has a 95% CI from a world-level cluster bootstrap (1,000 resamples).
- **Coordination, group level:** a group is flagged when at least 50% of its members are flagged (declared rule). Positive groups give recall; negative-control groups give FPR.
- **World alarm:** `overall_status` is either "Coordination indicators detected" or "Potential coordination pattern".
- **Ingest dedup:** pairs mapped to the same `Document`, split by byte-identical vs not; exact-copy recall; format-variant recall (report-only).
- **Syndication clustering:** pairwise co-membership versus generating story. **Category accuracy:** the category of the cluster containing the story's original equals the category derived from how the copies were generated. **Corroboration error:** mean over worlds of |clusters − stories| / stories.
- **Scoping:** provenance precision and recall for `get_investigation_documents(A)`. Leaks are counted in both directions (A↔B), plus synthetic records in operational scopes and the operational catalog. Relevance precision = scoped ∩ relevant / scoped.
- **Citations:** the positive class is a citation that must be rejected, following the policy stated in the `validate_citations` docstring. A citation that is not extracted counts as not rejected.
- **Temporal:** exact match against window counts, velocity, acceleration and statuses, derived from the documented half-open windows and coverage guard.
- **Lifecycle:** peak UTC day (first maximum on ties), peak volume, and formula fields (total, first/last observed, duration, acceleration). Phase validity = the label agrees with the generative class.
- **Themes:** NMI, purity and ARI per world, averaged, with a world-level bootstrap CI. Collision merge rate = share of same-family narrative pairs whose majority clusters coincide. `oracle_k` gives the detector the true number of narratives; `default_k` uses n_themes = 5.
- **Network:** maximum absolute error against independent networkx references:
  - degree and closeness: direct networkx functions
  - PageRank: principal eigenvector of the Google matrix
  - betweenness: distance = 1/weight
  - eigenvector: `eigenvector_centrality_numpy`
  
  Community component purity and NMI are measured against the planted communities.
- **Propagation:** observed ordering by the earliest *collected* parseable record per platform, versus inferred true origin.
- **CIs:** Wilson for proportions; bootstrap where stated. "Max abs error" metrics have no CI.

---

## 4. Held-out results (thresholds declared before running)

### 4.1 Coordination — `detect_coordination_patterns` (defaults)
| Metric | Value | Numerator / Denominator | 95% CI | Threshold | Verdict |
|---|---|---|---|---|---|
| Account precision | 0.6000 | 264 / 440 | [0.5535, 0.6447] | ≥ 0.80 | **FAIL** |
| Account recall | 0.5489 | 264 / 481 | [0.5042, 0.5928] | ≥ 0.80 | **FAIL** |
| Account F1 | 0.5733 | (TP 264, FP 176, FN 217) | [0.4718, 0.6531] bootstrap | ≥ 0.80 | **FAIL** |
| Account FPR | 0.0522 | 176 / 3,372 | [0.0452, 0.0602] | ≤ 0.05 | **FAIL** |
| Group recall, all positive kinds | 0.5312 | 34 / 64 | [0.4107, 0.6482] | ≥ 0.80 | **FAIL** |
| Group recall, `tight_exact` | 1.0000 | 12 / 12 | [0.7575, 1.0] | — | info |
| Group recall, `light_edit` | 0.7222 | 13 / 18 | [0.4913, 0.875] | ≥ 0.70 | PASS |
| Group recall, `loose_jitter` (>300 s) | 0.5625 | 9 / 16 | [0.3318, 0.769] | ≥ 0.70 | **FAIL** |
| Group recall, `heavy_edit` | 0.0000 | 0 / 18 | [0.0, 0.1759] | report-only | — |
| Negative-control group FPR | 0.3529 | 30 / 85 | [0.2597, 0.4589] | ≤ 0.10 | **FAIL** |
| FPR, **wire syndication** | **1.0000** | **30 / 30** | [0.8865, 1.0] | ≤ 0.10 | **FAIL** |
| FPR, organic burst | 0.0000 | 0 / 32 | [0.0, 0.1072] | ≤ 0.10 | PASS |
| FPR, organic quote | 0.0000 | 0 / 23 | [0.0, 0.1431] | ≤ 0.10 | PASS |
| World alarm FPR (worlds with no coordination) | 1.0000 | 9 / 9 | [0.7009, 1.0] | ≤ 0.20 | **FAIL** |
| World alarm recall | 1.0000 | 31 / 31 | [0.8897, 1.0] | ≥ 0.90 | PASS |

**False positives examined.** All 176 false-positive accounts are legitimate outlets or organic quoters:
- wire syndication: 171 of 171 outlet accounts flagged
- organic quote: 5 of 206 accounts flagged
- background: 0 of 2,405
- organic burst: 0 of 590

For example, group W00-N1 had 6 of 6 outlets flagged. They republished the same wire text at 01:31, 02:13 and 04:18 UTC, which is 42 minutes or more apart and far outside the 300 s window. **Root cause:** `exact_text_groups` (`app/network/coordination.py`) groups identical cleaned text across distinct authors with **no time window and no notion of legitimate syndication**, and then flags every member. On this generator, wire syndication alone drives the alarm in every negative world. This is a design limitation, not a code bug, so it was reported rather than patched. Possible remediations, all needing product decisions: a source-type allowlist, a time window for the identical-text path, or excluding text clusters that `analyze_cross_source_syndication` classifies as `EXACT_CROSS_SOURCE_SYNDICATION`.

**False negatives examined.**
- `heavy_edit` groups have mean Jaccard to the template of 0.42–0.60, below the 0.80 threshold, so every heavy-edit group was missed. Example: W09-G1, 0 of 10 flagged, edit rate 0.25, jitter ≤ 155 s.
- Some `light_edit` groups are partially missed. Example: W05-G1, 3 of 9 flagged, mean Jaccard 0.761.
- `loose_jitter` groups beyond 300 s are missed unless their edits leave some identical copies.
- The near-identical scan also compares each record with at most the next 49 records and only scans the first 1,500 records (documented performance limits). Dense corpora can therefore hide synchronised pairs.

### 4.2 Duplicate / syndication
| Metric | Value | Num / Den | 95% CI | Threshold | Verdict |
|---|---|---|---|---|---|
| Ingest hash: pairwise precision | 1.0000 | 991 / 991 | [0.9961, 1.0] | ≥ 0.999 | PASS |
| Ingest hash: exact-copy recall | 1.0000 | 991 / 991 | [0.9961, 1.0] | ≥ 0.999 | PASS |
| Ingest hash: format-variant recall | 0.0000 | 0 / 1,380 | [0.0, 0.0028] | report-only | — |
| Cluster pairwise precision | 1.0000 | 3,844 / 3,844 | [0.999, 1.0] | ≥ 0.90 | PASS |
| Cluster pairwise recall | 0.6062 | 3,844 / 6,341 | [0.5941, 0.6182] | ≥ 0.85 | **FAIL** |
| Cluster pairwise F1 | 0.7548 | — | [0.739, 0.7726] bootstrap | ≥ 0.85 | **FAIL** |
| Category accuracy | 0.8125 | 481 / 592 | [0.7791, 0.8419] | ≥ 0.85 | **FAIL** |
| Corroboration mean abs relative error | 0.8880 | 15 worlds | — | ≤ 0.10 | **FAIL** |

Supplementary results:
- Appearance preservation is 2,625 / 2,625: ingestion keeps every appearance.
- Exact story recovery is 277 / 592 (0.4679).
- No wrongly merged clusters were found; precision is 1.0.

**Splits examined.** Near-duplicates are compared only with the *exemplar of the first hash group* (greedy, non-transitive). Copies whose Jaccard to that exemplar falls below 0.80 become separate clusters, for example story W00-S031 copies at Jaccard 0.556 and 0.444, and W00-S002 at 0.615. Each split adds one "independent" cluster, so the corroboration count is inflated. The category errors are a consequence: the near copy is split off and the remaining cluster is labelled `EXACT_CROSS_SOURCE_SYNDICATION` instead of `NEAR_DUPLICATE_SYNDICATION` (W00-S008, -S021, -S018, …).

**Ingestion dedup:** the raw SHA-256 hash merges only byte-identical text (by design). Case, whitespace, punctuation or HTML variants of the same wire copy become separate `Document`s; `analyze_cross_source_syndication` does merge them. This is reported, not thresholded.

### 4.3 Investigation scoping (real ingestion + `get_investigation_documents`)
| Metric | Value | Num / Den | 95% CI | Threshold | Verdict |
|---|---|---|---|---|---|
| Provenance precision | 1.0000 | 500 / 500 | [0.9924, 1.0] | ≥ 0.999 | PASS |
| Provenance recall | 1.0000 | 500 / 500 | [0.9924, 1.0] | ≥ 0.999 | PASS |
| Cross-investigation leaks (A↔B, `LIKE` trap ids) | 0 | — | — | ≤ 0 | PASS |
| Synthetic leaks (operational scopes + catalog) | 0 | — | — | ≤ 0 | PASS |
| **Relevance precision of scoped set** | **0.8280** | 414 / 500 | [0.7925, 0.8585] | ≥ 0.90 | **FAIL** |

Supplementary results:
- Investigation B precision and recall are both 369 / 369.
- The synthetic investigation's scope was exact in 10 / 10 worlds.
- Malformed metadata was never scoped.
- Merged `investigation_ids` were honoured.

**False positives examined:** every relevance false positive is a keyword-collision record collected under A, for example "seasoning seasoning chip … snack … export … tariff" and "regional poker … export tariff gaming …". Scoping is provenance-based and has no relevance filter (design limitation). Provenance correctness is a plumbing property (JSON parsing, `LIKE` prefilter, merges, synthetic filters), and it holds.

### 4.4 Citation validity / grounding — `validate_citations(authorized_tokens, investigation_id)`
Confusion matrix (positive = must reject), held-out, 1,149 citations in 336 syntheses:

| | Rejected | Accepted / not extracted |
|---|---|---|
| **Must reject** (861) | TP 861 | FN 0 |
| **Must accept** (288) | FP 0 | TN 288 |

| Metric | Value | Num / Den | 95% CI | Threshold | Verdict |
|---|---|---|---|---|---|
| Invalid-rejection recall | 1.0000 | 861 / 861 | [0.9956, 1.0] | ≥ 0.999 | PASS |
| Valid-acceptance rate | 1.0000 | 288 / 288 | [0.9868, 1.0] | ≥ 0.99 | PASS |
| Sanitization correct | 1.0000 | 336 / 336 | [0.9887, 1.0] | ≥ 0.999 | PASS |

Every one of the 8 token types was 100% correct:

| Token type | Correct / total |
|---|---|
| valid_authorized | 149 / 149 |
| unassigned_authorized | 139 / 139 |
| unauthorized_same_case | 131 / 131 |
| cross_case_authorized | 156 / 156 |
| cross_case_unauthorized | 154 / 154 |
| fabricated_authorized | 132 / 132 |
| fabricated_unauthorized | 152 / 152 |
| unassigned_unauthorized | 136 / 136 |

The rejection reason was labelled correctly in 861 / 861 cases.

**Limitation (report-only):** **108 / 108** non-canonical lookalikes survived sanitization unflagged: `evid-123456`, `EVID 123456`, `EVID-12345` and a non-ASCII hyphen. `CITATION_REGEX` is case-sensitive and requires an ASCII hyphen followed by at least six digits. A model that emits such forms bypasses the firewall silently. This would need a change in `app/evidence/citations.py`, which is outside my write scope.

### 4.5 Temporal calculations — `detect_emerging_themes` (n_themes = 1 isolates window arithmetic)
Five metrics, each 120 / 120 (CI [0.969, 1.0]), all PASS against a ≥ 0.999 threshold:
- window counts
- velocity
- acceleration
- statuses
- publication-time (not ingestion-time) windows

These cases covered mixed timestamp representations, documents exactly on a cutoff, the coverage guard, and missing or malformed timestamps.

**Finding (report-only):** the recent window has no upper bound at `reference_time`. A probe with 5 documents in the last 24 h and 3 documents dated after the reference time reported `recent_volume = 8`, so future-dated or clock-skewed records inflate velocity. This semantic is ambiguous, so it was not changed.

### 4.6 Lifecycle — `calculate_narrative_lifecycle`
Four metrics, each 80 / 80 (CI [0.9542, 1.0]), all PASS:
- peak day (≥ 0.999)
- peak volume (≥ 0.999)
- formula fields (≥ 0.999)
- phase versus generative class (≥ 0.80)

Phase confusion: growing → Growth 12 / Amplification 6; peaking → Peak 24; declining → Decline 15; emerging → Emergence 23. Caveat: the generative classes were constructed with clean, unambiguous shapes, so phase validity on noisy real series is not established.

### 4.7 Themes under keyword collision — `detect_emerging_themes`
| Metric | Value | Den | 95% CI | Threshold | Verdict |
|---|---|---|---|---|---|
| NMI (oracle k) | 0.8089 | 20 worlds | [0.7648, 0.8455] | ≥ 0.60 | PASS |
| Purity (oracle k) | 0.8610 | 20 worlds | [0.829, 0.8857] | ≥ 0.75 | PASS |
| Collision merge rate | 0.2250 | 18 / 80 pairs | [0.1473, 0.3279] | ≤ 0.20 | **FAIL** |
| NMI (default k = 5) | 0.8147 | 20 worlds | [0.7652, 0.8535] | report-only | — |

ARI (oracle k) was 0.7207 [0.663, 0.7696].

Worst world, W18 (NMI 0.534):
- Cluster 1 mixed 8 casino, 4 potato-snack and 5 semiconductor documents under the keywords `chip / export / chips / controls`.
- Cluster 0 mixed labor, lightning and military "strike" documents.

The shared surface keywords dominate TF-IDF/SVD embeddings when domain words are a minority (domain-word fraction 0.30–0.65 on held-out). The oracle k is an advantage analysts do not have.

### 4.8 Network metrics on disconnected graphs
| Metric | Value | Den | Threshold | Verdict |
|---|---|---|---|---|
| Degree max abs error | 5e-05 | 25 graphs | ≤ 1e-3 | PASS |
| Closeness max abs error | 5e-05 | 25 | ≤ 1e-3 | PASS |
| PageRank max abs error (vs Google-matrix eigenvector) | 5.6e-05 | 25 | ≤ 1e-3 | PASS |
| Betweenness max abs error (tie-strength semantics) | 5e-05 | 25 | ≤ 1e-3 | PASS (after fix) |
| Eigenvector vs numpy reference | not computable | 0 | ≤ 1e-3 | NOT_COMPUTABLE |
| Community component purity | 1.0000 | 235 / 235 [0.9839, 1.0] | ≥ 0.999 | PASS |
| Community NMI vs planted | 0.9772 | 25 [0.9635, 0.9884] | ≥ 0.80 | PASS |

Errors of about 5e-05 reflect the app's rounding to 4 decimal places.

**Betweenness defect (fixed on dev, before held-out).** The edge weights produced by `graph_builder` are interaction counts, which measure tie *strength*. `calculate_centralities` passed them to NetworkX, which treats weights as *distances*. With the old semantics, the held-out max error against the strength reference would have been 0.1538 (the `weight_as_distance` row); unweighted betweenness differs by up to 0.1133.

**Eigenvector.** networkx raises `AmbiguousSolution` for `eigenvector_centrality_numpy` on disconnected graphs, so the declared reference is not computable. That verdict is kept rather than substituting a new reference after the fact. In addition:
- Power iteration failed on 5 / 25 graphs (0.20). In those cases the app silently returns *degree* centrality under the key `eigenvector`.
- 385 / 588 connected nodes outside the dominant component (0.6548) received eigenvector centrality below 1e-3.

Eigenvector centrality as currently reported is therefore not meaningful on disconnected graphs (limitation).

### 4.9 Propagation — `analyze_cross_platform_propagation`
| Metric | Value | Num / Den | 95% CI | Threshold | Verdict |
|---|---|---|---|---|---|
| Observed first platform | 1.0000 | 150 / 150 | [0.975, 1.0] | ≥ 0.999 | PASS |
| Observed sequence | 1.0000 | 150 / 150 | [0.975, 1.0] | ≥ 0.999 | PASS |
| Observed lag max abs error (h) | 0.0500 | 150 | — | ≤ 0.051 | PASS |
| Epistemic caveat present | 1.0000 | 150 / 150 | [0.975, 1.0] | ≥ 0.999 | PASS |
| **Inferred true origin** | 0.7000 | 105 / 150 | [0.6224, 0.7676] | report-only | — |

Inferred true origin accuracy was 104 / 107 (0.972) when the origin was collected and **1 / 43 (0.0233)** when it was not. Observed ordering is computed correctly. As propagation evidence, however, "first observed on X" fails whenever collection misses the origin, and the platform cannot detect that from the data. The note's caveat ("Temporal precedence does not establish technical causation") is appropriate. The Sankey links are a star from the first platform, not observed transitions.

### 4.10 Robustness and reproducibility
| Metric | Value | Num / Den | 95% CI | Threshold | Verdict |
|---|---|---|---|---|---|
| Graceful handling (7 functions × 15 corruptions + 3 citation inputs) | 0.9907 | 107 / 108 | [0.9494, 0.9984] | ≥ 0.95 | PASS |
| Timestamp corruption cases | 1.0000 | 35 / 35 | [0.9011, 1.0] | ≥ 0.999 | PASS |
| Reproducibility (held-out run twice) | identical | 10 / 10 suites | — | = 1 | PASS |

The remaining failure is `validate_citations(text=123)`, which raises `TypeError: expected string or bytes-like object`. It is in `app/evidence/citations.py` (outside my write scope). Before the dev-phase fixes, 12 / 108 checks failed: coordination and lifecycle crashed on any malformed timestamp, missing author or non-string text, and syndication, graph building and keyword extraction crashed on non-string text.

---

## 5. Legacy Milestone 3 curated scenarios (14 fixtures, re-scored)
Phase statuses: temporal PASS, thematic PASS, traceability PASS (now measured on platform output), **scoping FAIL**, **scenario expectations FAIL**.

- **Scoping (relevance):** TP 93, FP 4, precision 0.9588, recall 1.0. The 4 FPs are exactly the SCN-07 keyword-collision documents (701–704), which the old evaluator counted as TPs.
- **Scenario expectation agreement:** 109 / 126 comparisons agree. The disagreements show inconsistencies **in the fixture specification itself**. They were reported rather than edited, because editing expectations to match outputs would hard-code results.

| Field | Agree | Disagreements |
|---|---|---|
| expected_platform_count | 14/14 | — |
| expected_unique_story_count | 14/14 | — |
| expected_evidence_grounded | 14/14 | — |
| expected_contradiction_present | 14/14 | — (after stance fix) |
| expected_synthetic_isolated | 14/14 | — |
| expected_publisher_count | 13/14 | SCN-02 expects 4; the fixture contains 6 distinct publishers (fixture error) |
| expected_temporal_status | 12/14 | SCN-13/14 expect "inactive", but their documents are 20–30 h old (the expectation describes scope exclusion, not temporal state) |
| expected_acceleration_status | 6/14 | 8 disagreements: "unavailable" vs "insufficient_history" depends on whether the per-scenario corpus reaches back 3 windows (the documented coverage guard). The spec is inconsistent with that rule |
| expected_velocity_direction | 8/14 | the spec expects `None` for SCN-07/08/09/10/13/14 but "positive" for SCN-06/11/12, which have the same all-recent/prior-0 shape (internally inconsistent) |

---

## 6. Development vs held-out (generalisation check, informational)
| Metric | Dev | Held-out |
|---|---|---|
| Coordination account F1 | 0.6531 | 0.5733 |
| Coordination loose-jitter group recall | 1.0 (n=4) | 0.5625 (n=16) |
| Coordination light-edit group recall | 1.0 (n=3) | 0.7222 (n=18) |
| Syndication pairwise F1 | 0.8859 | 0.7548 |
| Syndication category accuracy | 0.8532 | 0.8125 |
| Themes NMI (oracle k) | 0.8504 | 0.8089 |
| Themes collision merge rate | 0.1786 | 0.2250 |
| Scoping relevance precision | 0.7961 | 0.8280 |

Held-out uses wider and harder ranges (more jitter, higher edit rates, lower domain-word fraction), and performance drops accordingly. The small dev group counts give dev a misleadingly favourable picture for loose jitter.

---

## 7. Detector defects found and fixed (signatures and return shapes unchanged; fields added only)
| # | Defect (found on) | Fix |
|---|---|---|
| 1 | `detect_emerging_themes` reused the process-global embedder, which is fitted only once (e.g. on the RAG index). Later corpora were projected into a stale vocabulary, producing **all-zero vectors and call-order-dependent clusters**. A pre-fix probe clustered 6 unrelated vaccine/football texts into 1 cluster after an earlier corpus, versus 2 clean clusters in a fresh process. (unit probe, before any held-out run) | `app/nlp/themes.py:57`: a fresh `LocalSemanticEmbedder` per call. Additive `document_ids` field at `:213` |
| 2 | Betweenness treated interaction-count weights (strength) as shortest-path distances (dev) | `app/network/centrality.py:46-47`: distance = 1/strength |
| 3 | `detect_coordination_patterns` crashed on any malformed timestamp, missing author, or non-string/None text. NaT rows produced NaN time deltas that bypassed the window check (dev robustness) | `app/network/coordination.py:21` (`_coerce_text`), `:73` (`errors="coerce"`), `:110` (skip NaT rows). Additive `records_without_valid_timestamp` at `:193` |
| 4 | `calculate_narrative_lifecycle` crashed on malformed timestamps (dev robustness) | `app/nlp/narratives.py:55` (coerce and drop, empty-result path). Additive `records_without_valid_timestamp` |
| 5 | `analyze_cross_source_syndication` crashed on None or non-string text (dev robustness) | `app/nlp/syndication.py:146` |
| 6 | `build_network_graph` crashed on non-string text (dev robustness) | `app/network/graph_builder.py:36` |
| 7 | `extract_keywords_tfidf` crashed on non-string items (dev robustness) | `app/nlp/keywords.py:63` |
| 8 | The stance classifier missed inflections ("refuting", "denying"), so the official denial in SCN-08 was labelled as neutral (legacy M3 curated check, after held-out; affects no v2 suite) | `app/nlp/claims.py:14-15` |

**Reported, not fixed** (design decisions, or outside my write scope):
- Identical-text coordination clusters ignore time and syndication.
- 1,500-record and 49-record scan limits in coordination.
- Greedy exemplar-only near-duplicate merging.
- No relevance filter in scoping.
- Recent window unbounded above `reference_time`.
- Silent degree fallback for eigenvector centrality, and eigenvector centrality ill-defined on disconnected graphs.
- Raw-hash ingestion dedup.
- `CITATION_REGEX` lookalike bypass and `validate_citations` TypeError on non-string input (`app/evidence/citations.py`).

---

## 8. What remains unvalidated
- **Real-world operational performance** of any detector on actual collection: real language, adversarial adaptation, multilingual content, and platform-specific metadata.
- **AI synthesis quality with real LLMs.** Only `MockProvider` was exercised. The benchmark harness checks structure and ground-truth mentions, not analytic soundness.
- **Geospatial analytics**, translation quality, entity extraction accuracy, and change detection.
- **Stance/claim classification accuracy** beyond the curated SCN-08 case (no generated stance corpus).
- **Calibration** of emerging scores and confidence labels, and analyst-facing UI rendering of the new additive fields.
- **Scale and performance** beyond the corpus sizes listed in §3.3.

---

## 9. Reproducibility
From the project root (offline; in-memory SQLite only; mock AI; provider credentials blanked):

```bash
python3 scripts/run_analytical_evaluation.py            # writes docs/analytical_validation/results_<UTC date>.json
python3 scripts/run_analytical_evaluation.py --strict   # same, exit 1 if any declared threshold FAILS
python3 scripts/run_analytical_evaluation.py --splits development --no-write --no-repro   # dev-only inspection
python3 scripts/verify_ground_truth.py --split heldout  # label-blind summary (coordination, lifecycle, propagation)
python3 scripts/verify_propagation_all.py               # observed ordering vs inferred origin
python3 scripts/verify_coordination.py                  # positive + negative controls, printed not asserted
```

The default run exits with code 0 and marks failures in the output, because this is a validation report rather than a CI gate. Runtime is about 25 s, including the reproducibility re-run and the legacy M3 checks. Tests:

```bash
python3 -m pytest -q -p no:cacheprovider -o addopts="" tests/test_analytical_validation_v2.py tests/test_analytical_validation_m3.py tests/test_benchmark_harness.py tests/test_benchmark_specification.py tests/test_nlp.py tests/test_network.py tests/test_syndication_analysis.py
```

`tests/test_analytical_validation_v2.py::test_committed_results_json_verdicts_follow_declared_thresholds` recomputes every verdict in the committed JSON from the declared thresholds. It fails if the results were produced under different thresholds or edited by hand.

---

## 10. Status at acceptance (2026-10-10)

- The results file is unchanged: `results_2026-10-10.json` holds 38 PASS, 15 FAIL, 4 REPORT_ONLY, 1 NOT_COMPUTABLE, and reproducibility is identical. The final regression run (`1063 passed, 4 skipped`) includes the validation tests listed above.
- The UI now discloses these limits where results are shown:
  - The Networks coordination panel is labelled "require analyst review" and "NOT A FINDING", and quotes the wire-syndication and precision/recall results.
  - Propagation states "First observed ≠ true origin".
  - Narratives no longer shows the hard-coded 0.85 confidence.
- Still open (design decisions, not fixed):
  - coordination time window and syndication handling
  - relevance filtering for scoping
  - greedy near-duplicate merging
  - `CITATION_REGEX` lookalike bypass and `validate_citations` TypeError on non-string input
  - eigenvector fallback flag
  - unbounded recent window

  These are tracked in [../KNOWN_ISSUES_AND_ROADMAP.md](../KNOWN_ISSUES_AND_ROADMAP.md).

### 10.1 Post-fix re-run (`results_2026-10-11.json`)

This report (§1–§9) describes `results_2026-10-10.json`, which is kept unchanged as the pre-fix record.

After that run, `app/evidence/citations.py` was changed:
- look-alike detection (`LOOKALIKE_CITATION_REGEX`, new audit key `malformed_citations`)
- non-string input coercion in `validate_citations` / `extract_citations` / `sanitize_citations`

The evaluation was then re-run with `python3 scripts/run_analytical_evaluation.py`, writing `docs/analytical_validation/results_2026-10-11.json` (the UTC date rolled over). According to the lead, the diff between the two files is limited to:

- Robustness graceful rate: 107/108 (0.9907) → **108/108 (1.0)**, held-out and dev. The `validate_citations(text=123)` TypeError in §4.10 is resolved.
- Citation look-alikes surviving sanitization: 108/108 → **0/108** held-out (17/17 → 0/17 dev). The §4.4 limitation is resolved.

The verdict summary is unchanged: 38 PASS, 15 FAIL, 4 REPORT_ONLY, 1 NOT_COMPUTABLE. Reproducibility is identical, 10/10. The "`CITATION_REGEX` lookalike bypass and `validate_citations` TypeError" entry under "Reported, not fixed" in §7, and the matching entry in the §10 open list above, are therefore closed. All other open items are unchanged.
