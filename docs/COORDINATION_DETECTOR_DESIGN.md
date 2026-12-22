# Coordination detector: characterization and redesign proposal (P1-1)

Status: **PARTIALLY IMPLEMENTED, PROVISIONAL (2026-10-11).** Routine defects (scan caps, short-message floor) were fixed. Under the owner's delegation to "apply your recommendations", the policy proposals in §4.1-4.2 were implemented with the **proposed defaults, which are NOT validated**: identical text counts only within a 1 h window, and clusters whose accounts all declare a news/wire `source_type` are reported under `syndication_groups` instead of as indicators. Records with no declared `source_type` keep the old behaviour. The owner has **not** answered Q1-Q5; the delegation is not a validation of these choices and they can be reverted by changing two constants (`EXACT_WINDOW_SECONDS`, `NEWS_SOURCE_TYPES`) in `app/network/coordination.py`.

### Implemented vs still open
| Item | State |
|---|---|
| 4.1 window on exact-text path (1 h, single-linkage) | implemented, provisional |
| 4.2 syndication exclusion for declared news/wire sources, shown separately | implemented, provisional; **no effect on records without a declared type** |
| 4.3 short-text floor on the near path | implemented |
| 4.4 scan caps removed, disclosed budget (`scan_truncated`) | implemented |
| 4.5 no-timestamp records | keep prior behaviour, reported as `identical_text_time_unknown` |
| URL/hashtag windows (4.3) | **not implemented** |
| minimum token count (4.3) | **not implemented** |
| Heavy-rewrite recall | **unchanged (0/19); needs a different mechanism** |

### Evaluation of the provisional policy (fresh seed 4417260111, held-out generator parameters, same data for both detectors, no tuning)
| | Previous | Current |
|---|---|---|
| Account precision | 180/349 = 0.516 | 180/309 = 0.583 [0.527, 0.636] |
| Account recall | 180/421 = 0.428 | 180/421 = 0.428 [0.381, 0.475] |
| Account F1 | 0.468 | 0.493 |
| Account FPR | 169/3357 = 0.050 | 129/3357 = 0.038 [0.032, 0.045] |
| Wire-syndication groups flagged | 32/32 | **28/32 = 0.875 [0.719, 0.950]** |
| Heavy-edit recall | 0/19 | 0/19 |
Interpretation: recall is unchanged and false positives fell. **Wire syndication is still flagged in 28 of 32 control groups**, because the synthetic generator labels outlets with `platform="news"` but no `source_type`, and the detector deliberately does not guess outlet status from a name or platform. The 4 groups that stopped being flagged were spaced more than 1 h apart. This is synthetic data only, from a generator written by the same project; it says nothing about real-world accuracy. The earlier held-out split (seed 7340021) is **not** reused for this result.

Date: 2026-10-11 (UTC). Module: `app/network/coordination.py`. Executable record of current behaviour: `tests/test_coordination_characterization.py`.

Evidence labels: **VERIFIED** = observed by running code in this session. **REPORTED** = taken from an earlier report and not re-derived here. **PROPOSED** = design, untested.

## 1. How the detector works today (VERIFIED by reading the code and probing it)

`detect_coordination_patterns(documents, time_window_seconds=300, similarity_threshold=0.80)` has four indicators. Each is rated LOW/MEDIUM/HIGH and combined by counting HIGH/MEDIUM ratings.

| Indicator | Mechanism | Time-aware? | Scan limit |
|---|---|---|---|
| Text similarity, exact | Group by `clean_text(text)` (only texts longer than 20 chars). A group is an "identical cluster" if it has more than one distinct normalised author | **No** | None |
| Text similarity, near | Token-set Jaccard >= 0.80 between records by different authors, compared only inside the sliding window | Yes (300 s) | First 1,500 time-sorted records; each compared to at most the next 49 |
| Temporal synchronization | The same near-identical pairs counted as `synchronized_pairs` | Yes | Same |
| Shared URLs / hashtags | URL used by 3+ authors; hashtag by 4+ authors. **No time window** | No | First 1,500 records |

`text_rating` is HIGH when there is at least 1 identical cluster **or** at least 3 near-identical events. Overall status is "Coordination indicators detected" when at least 2 factors are HIGH, and "Potential coordination pattern" when 1 is HIGH or at least 2 are MEDIUM. Records with no valid timestamp are counted and excluded from the window scan only.

Callers (VERIFIED by grep): `app/api/routes.py` (latest 1,000 documents), `app/ai/context_builder.py` and `app/reporting/data_scope.py` (documents with a timestamp, capped by `COORDINATION_DOCUMENT_CAP`), `app/ui/chart_kit.py`, `app/evaluation/validation_v2.py`. No caller passes syndication information.

## 2. Current behaviour on constructed inputs (VERIFIED; synthetic, hand-built)

| # | Scenario | Result today | Desired? |
|---|---|---|---|
| 1 | Wire text, 3 outlets, 0 / 1 h / 3 h | text HIGH, 3 accounts flagged, status "Potential coordination pattern" | **No** (defect; strict xfail) |
| 1b | Wire text, 2 outlets, 60 s apart | text HIGH + sync MEDIUM, both flagged | Owner decision (Q1) |
| 2 | One word changed, 2 outlets, 60 s | near-identical event, both flagged | Plausibly yes |
| 2b | Same, 3,600 s apart | not flagged | Yes |
| 2c | Near-identical, same author | not flagged | Yes |
| 3 | Identical text, 2 accounts, **30 days** apart | text HIGH, both flagged; sync LOW | **No** (defect; strict xfail) |
| 4 | 5 accounts, identical text + hashtag + URL, 10 s apart | "Coordination indicators detected" | Yes |
| 4b | Same with small per-account edits | detected through the near-identical path | Yes |
| 5 | Identical text, **no timestamps** | text HIGH, accounts flagged, sync LOW | Owner decision (Q3) |
| 5b | One unparseable timestamp | counted in `records_without_valid_timestamp`; a/b pair still synchronized | Yes |
| 6 | Missing or null author | never flagged (collapses to one account) | Yes |
| 6c | Identical 13-char messages, 2 accounts | exact path ignores them; near path flags them | **No** (defect; strict xfail) |
| 7 | `@Acct_X` vs `acct_x` | treated as one account, not flagged | Yes |
| 8 | Identical pair after 1,600 other records | found (exact path has no cap) | Yes |
| 8c | **Near-identical** pair after 1,600 other records | **missed** (cap is exactly 1,500 rows, boundary pinned by a test) | **No** (defect; strict xfail) |
| 8e | Near-identical pair with 60 other records inside the window between them | **missed** (49-neighbour cap) | **No** (defect; strict xfail) |
| 9 | Heavy rewrite sharing few tokens | not flagged | Known recall limit, not a defect to tune away |

## 3. Metrics on the existing synthetic suite (REPORTED earlier, RE-RUN this session)

`scripts/run_analytical_evaluation.py --no-write --no-legacy --no-repro` was re-run with detector defaults. Nothing was written to the repository and no threshold was changed. The held-out figures reproduce the earlier report exactly.

| Split | Account precision | Account recall | Account F1 | Account FPR | Wire-syndication groups flagged | Heavy-edit groups recalled |
|---|---|---|---|---|---|---|
| Development | 0.681 (64/94) | 0.628 (64/102) | 0.653 | 0.046 (30/646) | 7/7 | 0/6 |
| Held-out | 0.600 (264/440) | 0.549 (264/481) | 0.573 | 0.052 (176/3,372) | 30/30 | 0/18 |

The synthetic labels come from the project's own generator (`app/evaluation/`); I did not create or alter any label. They measure behaviour on synthetic worlds only and say nothing about real-world performance. REPORTED, unchanged: no real-data scenario contains document-level coordination ground truth.

## 4. Proposed design (PROPOSED, nothing implemented)

### 4.1 Time window on the exact-text path
- Replace "all identical text, ever" with: records in an identical-text group count only if at least 2 distinct accounts posted within `exact_window_seconds`.
- **Default proposal: 3,600 s (1 h).** This is deliberately wider than the 300 s near-duplicate window, since byte-identical copy-paste is a stronger signal than near matches. It is a **starting hypothesis, not a tuned value**. It must be justified in writing by the owner (Q2) before it ships.
- Groups are windowed by single-linkage over time-sorted members, so a long sequential chain is one group only if each consecutive gap is within the window.

### 4.2 Syndication exclusion
- Before scoring, classify identical or near-identical groups with the existing `analyze_cross_source_syndication` (`app/nlp/syndication.py`).
- Groups labelled `EXACT_CROSS_SOURCE_SYNDICATION` or `NEAR_DUPLICATE_SYNDICATION` **and** whose authors are all of `source_type` news/wire (not social accounts) are reported under a separate `syndication_groups` output key. They do not contribute to `text_similarity` or to `participating_accounts`.
- This needs a way to tell a news outlet from a social account. Records currently carry no `source_type` through the callers (§1). Callers would have to pass it (`Source.source_type` exists in the model). **Records with unknown type keep today's behaviour**, which is the conservative option, and the output must say so.
- Syndication exclusion is a labelling decision, not noise removal: excluded groups stay visible and reviewable.

### 4.3 Thresholds
- Keep `similarity_threshold=0.80` and `time_window_seconds=300` unchanged initially. No evidence in this session supports changing them.
- Apply the existing "trivial text" floor (more than 20 characters) to the near-identical path as well, so it matches the module's documented intent (§2 row 6c).
- Add a minimum token count (PROPOSED: at least 5 tokens) in addition to the character floor. Hypothesis only.
- Shared URLs / hashtags: add the same window as 4.1 (PROPOSED: 24 h, hypothesis only). Today they have none.

### 4.4 Scan limits
- Replace the "first 1,500 rows, next 49 neighbours" scan with a sliding-window pointer that compares each record to every record inside the window. Cost is then proportional to the number of in-window pairs.
- Where a cap is still needed for responsiveness, **disclose it** instead of truncating silently: return `scan_truncated: true`, `records_scanned`, `records_total`. Callers that already cap input (`COORDINATION_DOCUMENT_CAP`) should surface this.
- Alternative for scale: bucket by MinHash/LSH on the token sets first. Not needed until real corpus sizes demand it.

### 4.5 Missing or unreliable timestamps
- Keep: excluded from window checks and counted.
- PROPOSED: records without a valid timestamp must not contribute to the exact-text path either, because a time window cannot be evaluated for them. They are reported as "text-identical, time unknown". Whether to surface that is Q3.
- Undated sources in this platform carry a collection-time placeholder (`undated_document_ids`); callers must pass `published_at=None` for them. This is already done on the UI and report paths, and the redesign must not undo it.

### 4.6 Output contract
Existing keys stay, so no caller breaks: `indicator_ratings`, `raw_counts`, `participating_accounts`, `records_without_valid_timestamp`. New keys are additive: `syndication_groups`, `scan_truncated`, `records_scanned`, `exclusions` (counts per rule), `parameters_used`.

## 5. Consequences to expect (PROPOSED; to be measured, not assumed)

- Wire syndication stops being flagged, so the synthetic wire-syndication FPR should fall. The size of the fall must be measured and not quoted from this document.
- Heavy-edit recall stays at zero (token overlap cannot see it). Fixing it needs a different mechanism (semantic similarity or shared-claim extraction) and is out of scope.
- Recall may fall for real campaigns that republish at long intervals, which is the trade-off behind the window choice (Q2).
- Account-level F1 may rise or fall. Do not promise a figure.
- For analysts, coordination output that today shows a wire story as "Potential coordination pattern" would instead show it as syndication. That is a visible UI and report change and needs a changelog line.

## 6. Owner decisions (still unanswered; see the status note above for the provisional choices made)

- **Q1.** Is byte-identical text from two different **news outlets** within a few minutes legitimate syndication, or a coordination indicator? (Proposed: syndication, shown separately.)
- **Q2.** What is the defensible window for identical-text coordination? Proposed starting point 1 h; owner to justify or replace.
- **Q3.** Should identical text with **no usable timestamp** surface as an indicator (today's behaviour), as "time unknown", or not at all?
- **Q4.** Does the platform get a reliable `source_type` for every record passed to the detector (needed for 4.2)?
- **Q5.** Should the 1,500 / 49 caps be removed or kept with disclosure (4.4)?

## 7. Evaluation protocol for the eventual change (PROPOSED)

1. The development split is the **only** split that may be used while choosing parameters. Record every parameter tried and its development result.
2. The held-out split is run **once**, after parameters are frozen, with `--no-write` first. Disclose that the held-out split was already scored against the **current** detector (§3), so it is no longer untouched for this detector family. State this limitation alongside any held-out number.
3. Re-run `scripts/evaluate_scenarios.py` unchanged. The real-data scenarios have no coordination ground truth and so cannot measure recall.
4. Convert each `xfail(strict=True)` in `tests/test_coordination_characterization.py` into a normal test as its defect is fixed (a strict XPASS fails the suite and forces that edit). Do not weaken a test to obtain a pass.
5. The tests added with this proposal were written from the module's documented intent and from arithmetic on its constants. None was derived from held-out records, and none is a tuning target.

## 8. Limitations of this work

- Constructed inputs are tiny and hand-written. They show mechanisms, not rates.
- Nothing here measures real-world performance.
- Detector indicators remain indicators for analyst review, not findings of coordinated behaviour.

## Multilingual tokenization (2026-10-12)

Measurements in this section were run on 2026-10-23 (UTC). Evidence labels as above; everything below is **VERIFIED** by running code unless marked otherwise. **The detector remains UNVALIDATED on real data**; nothing in this section changes that.

### Defect
- Near-identical matching and `calculate_jaccard_similarity` tokenised with `clean_text(text).lower().split()`. Chinese/Japanese text has no spaces, so a whole sentence was one or two tokens: a one-character or punctuation change made the Jaccard 0, so Chinese near-duplicates were caught only when byte-identical.
- Exact-text clustering keyed on `clean_text(text)`, so Arabic-script orthographic variants (tashkeel, hamza-seated alef vs bare alef, tatweel, ي/ی, ك/ک, ة/ه) and Traditional vs Simplified characters were different "texts".
- The trivial-message floor `len(clean_text(text)) > 20` counted characters, treating a 21-character Chinese sentence like 21 Latin characters.

### Fix (`app/network/coordination.py`)
- `_match_key(text, language=None)`: `clean_text`, language from `app.integrity.language.identify` when not given (a record's own `language` field is used if present), `app.integrity.normalize.normalize_for_matching`, then a language-independent Arabic-script fold (`_ARABIC_SCRIPT_CANON`). The extra fold is needed because `normalize_for_matching` folds ي/ی towards the detected language, and the variant letter itself can flip the ar/fa decision; with it, the key no longer depends on the ar/fa/ur decision (so, today, the detected language has no effect on the key).
- `_tokens(text, language=None)`: keys without Han/Kana/Thai keep whitespace tokens (the legacy tokenisation applied to the folded key); keys with Han/Kana/Thai use character bigrams of each run (punctuation and whitespace skipped) plus punctuation-stripped word tokens for other letters/digits.
- `calculate_jaccard_similarity(text1, text2, language1=None, language2=None)`: same positional signature, uses `_tokens`.
- Exact-text clusters are grouped by the matching key; reported rows, ids and text samples are the ORIGINAL input values.
- Floor `_is_substantive`: Han/Kana-dominant keys need >= 8 letters/digits (`MIN_SUBSTANTIVE_CHARS_HAN_KANA`); all other keys need >= 20 characters (`MIN_SUBSTANTIVE_CHARS`). Note this is `>= 20`, previously `> 20`: a text of exactly 20 characters is now eligible.
- Additive output keys (no existing key changed): `identical_text_cluster_records` (per cluster: original `id`, `author`, `text_sample`), `near_identical_pairs` (ids, authors, similarity; capped at `MAX_REPORTED_NEAR_PAIRS` = 1,000), `near_identical_pairs_truncated`; `parameters_used` gains the floors and a tokenisation note.
- No threshold or window was changed or tuned.

### English: analytical evaluation before / after
Command (both times): `.venv/bin/python scripts/run_analytical_evaluation.py --no-write --no-legacy --no-repro --json` (in-memory SQLite, the script sets its own temporary `DATABASE_URL`; nothing written to the repository). The held-out split (seed 7340021, already burned) was run only as a regression check; no decision was taken from it.

| Split | | Account precision | Account recall | Account F1 | Account FPR | Group positive recall | Wire-syndication groups flagged | Negative-control group FPR |
|---|---|---|---|---|---|---|---|---|
| Development | before | 0.7033 (64/91) | 0.6275 (64/102) | 0.6632 | 0.0418 (27/646) | 0.6471 (11/17) | 7/7 | 0.3889 (7/18) |
| Development | after | 0.7033 (64/91) | 0.6275 (64/102) | 0.6632 | 0.0418 (27/646) | 0.6471 (11/17) | 7/7 | 0.3889 (7/18) |
| Held-out | before | 0.6256 (264/422) | 0.5489 (264/481) | 0.5847 | 0.0469 (158/3372) | 0.5312 (34/64) | 29/30 | 0.3412 (29/85) |
| Held-out | after | 0.6256 (264/422) | 0.5489 (264/481) | 0.5847 | 0.0469 (158/3372) | 0.5312 (34/64) | 29/30 | 0.3412 (29/85) |

All 14 coordination headline metrics, the account confusion matrices and the false-positive-by-role counts are identical before and after on both splits. (These baseline figures differ from §3 because §3 predates the provisional 1 h window / syndication policy.)

English behaviour that DID change by design, not visible in the analytical suite (its generator produces no case or diacritic variants): exact-text clustering now uses the casefolded, diacritic-stripped key, so copies that differ only in letter case or Latin diacritics form one identical-text cluster within the 1 h window instead of being linkable only by the 300 s near-identical path; and the floor boundary moved from `> 20` to `>= 20` characters. In the multilingual set below this is why the `en` dev world goes from 4/10 to 6/10 positive pairs.

### Per-language pairwise evaluation (synthetic)
Data: `app/integrity/data/eval/coordination_multilingual_eval.json`, developer-authored synthetic posts (12 languages x {dev, test} worlds, 13 posts each; provenance and design in the file). Script: `.venv/bin/python scripts/eval_coordination_multilingual.py --verify-legacy <saved copy of the pre-fix module>`; results in `docs/integrity_eval/coordination_multilingual_results.json`. BEFORE is a private copy of the pre-fix pair-linking logic inside the script; it was checked against a saved copy of the original module on all 24 worlds (identical accounts and raw counts: `faithful=True`). Unit = pair of posts in a world; positive = both coordinated copies; predicted = directly linked. The detector is called without the `language` field. Output as printed:

```
=== split: test (pairwise; value k/n [Wilson 95%]) ===
lang            precision              recall                 F1    FPR syndication        FPR independent
-----------------------------------------------------------------------------------------------------------------
en       before 1.00 4/4 [0.51,1.00]   0.40 4/10 [0.17,0.69]  0.57  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 4/4 [0.51,1.00]   0.40 4/10 [0.17,0.69]  0.57  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
fr       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
es       before 1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
tr       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 4/4 [0.51,1.00]   0.40 4/10 [0.17,0.69]  0.57  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
ru       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
uk       before 1.00 4/4 [0.51,1.00]   0.40 4/10 [0.17,0.69]  0.57  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 4/4 [0.51,1.00]   0.40 4/10 [0.17,0.69]  0.57  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
ar       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 8/8 [0.68,1.00]   0.80 8/10 [0.49,0.94]  0.89  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
fa       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 8/8 [0.68,1.00]   0.80 8/10 [0.49,0.94]  0.89  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
ur       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 8/8 [0.68,1.00]   0.80 8/10 [0.49,0.94]  0.89  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
hi       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
zh-Hans  before 1.00 1/1 [0.21,1.00]   0.10 1/10 [0.02,0.40]  0.18  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
zh-Hant  before 1.00 1/1 [0.21,1.00]   0.10 1/10 [0.02,0.40]  0.18  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
ALL      before 1.00 29/29 [0.88,1.00] 0.24 29/120 [0.17,0.33] 0.39  0.00 0/36 [0.00,0.10]  0.00 0/324 [0.00,0.01]
         after  1.00 60/60 [0.94,1.00] 0.50 60/120 [0.41,0.59] 0.67  0.00 0/36 [0.00,0.10]  0.00 0/324 [0.00,0.01]

=== split: dev (pairwise; value k/n [Wilson 95%]) ===
lang            precision              recall                 F1    FPR syndication        FPR independent
-----------------------------------------------------------------------------------------------------------------
en       before 1.00 4/4 [0.51,1.00]   0.40 4/10 [0.17,0.69]  0.57  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 6/6 [0.61,1.00]   0.60 6/10 [0.31,0.83]  0.75  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
fr       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 8/8 [0.68,1.00]   0.80 8/10 [0.49,0.94]  0.89  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
es       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
tr       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 8/8 [0.68,1.00]   0.80 8/10 [0.49,0.94]  0.89  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
ru       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
uk       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
ar       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 8/8 [0.68,1.00]   0.80 8/10 [0.49,0.94]  0.89  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
fa       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
ur       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 8/8 [0.68,1.00]   0.80 8/10 [0.49,0.94]  0.89  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
hi       before 1.00 2/2 [0.34,1.00]   0.20 2/10 [0.06,0.51]  0.33  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 8/8 [0.68,1.00]   0.80 8/10 [0.49,0.94]  0.89  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
zh-Hans  before 1.00 1/1 [0.21,1.00]   0.10 1/10 [0.02,0.40]  0.18  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
zh-Hant  before 1.00 1/1 [0.21,1.00]   0.10 1/10 [0.02,0.40]  0.18  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
         after  1.00 5/5 [0.57,1.00]   0.50 5/10 [0.24,0.76]  0.67  0.00 0/3 [0.00,0.56]   0.00 0/27 [0.00,0.12]
ALL      before 1.00 24/24 [0.86,1.00] 0.20 24/120 [0.14,0.28] 0.33  0.00 0/36 [0.00,0.10]  0.00 0/324 [0.00,0.01]
         after  1.00 73/73 [0.95,1.00] 0.61 73/120 [0.52,0.69] 0.76  0.00 0/36 [0.00,0.10]  0.00 0/324 [0.00,0.01]
```

Interpretation (limited): recall on these synthetic copies roughly doubles (test 29/120 -> 60/120), with no new false positive on the easy negative controls. Precision of 1.00 and FPR of 0.00 say little: the negative controls use different wording or declared news sources, and no hard negatives were authored. Remaining misses are mostly (a) light edits posted more than 300 s from the other copies (near-identical window, by design), (b) variants the normaliser does not fold (Ukrainian U+2019 apostrophe, Persian joined `میکند`, Hindi `गयीं`/`गईं`, Chinese characters outside the ~184-character Traditional->Simplified table), and (c) punctuation-only variants in alphabetic scripts, whose word tokens still carry attached punctuation (kept deliberately so English results do not move). The full limitations list is in the results JSON.

### Still open
- Real-data validation: none. The detector remains **UNVALIDATED**; the numbers above are synthetic, developer-authored, small, and written by the same agent that wrote the fix.
- Traditional/Simplified coverage depends on the small table in `app/integrity/normalize.py` (not OpenCC).
- Bigram Jaccard at 0.80 only tolerates a one-character edit in Chinese sentences of roughly 20+ characters; this threshold was not re-examined for CJK.
- Thai uses bigrams but the 20-character floor and was not evaluated; Japanese and Korean were not evaluated.
- `identify()` is called per record (~0.19 ms each measured on English text) even though, with the current normaliser, its result does not change the key.
