# Framing-technique candidate detector — method note

Module: `app/integrity/frames.py` (`METHOD_VERSION = "frames-lexicon-v1"`)
Data: `app/integrity/data/framing_taxonomy.json`, `framing_lexicons.json`, `eval/framing_eval.json`
Evaluation: `scripts/eval_integrity_frames.py` → `docs/integrity_eval/framing_eval_results.json`

## What it is (and is not)

A lexicon-based, explainable detector of **persuasive-framing / propaganda techniques** at the
sentence level, plus a separate cross-document **repetition** finder. Every output is a
*candidate for analyst review*. It never establishes that a text is propaganda, false,
intentional, coordinated or attributable to anyone. The same cues apply to every actor; no cue
contains a country, party, leader or ideology name (enforced by `test_actor_neutrality_*`).
Ordinary emotional language, advocacy, criticism of any government and political disagreement
are not techniques. The negative controls in the eval set test for this.

Each candidate carries: excerpt (the full sentence, `text[start:end]` of the original),
category and label, matched cue(s), a reason naming the cue and what it signals, method and
version, confidence (`low` or `moderate`, never `high`), the category's alternative
interpretations, and `requires_context`.

## Taxonomy

The taxonomy has 22 categories (`frames-taxonomy-v1`). Each category has a definition,
observable indicators, a "not sufficient alone" caveat, alternative interpretations, a
`scope`, and `detector_supported` / `requires_context` flags.

* **Sentence scope, detector supported (15):** fear_appeal, threat_framing, blame_assignment,
  victimization_framing, scapegoating, conspiracy_narrative, false_dilemma,
  unsupported_causal_claim (requires context), misleading_statistics (unsourced/absolute
  numbers; requires context), identity_appeal, loaded_language, appeal_to_authority_unsourced,
  whataboutism, ad_hominem, urgency_call_to_action.
* **Cross-document (1):** repetition, which only `detect_repetition()` produces. It reports
  "repetition across sources" and always lists benign explanations (wire syndication, quoting
  the same statement, press releases, boilerplate, organic copying, duplicate ingestion).
  It never asserts "coordinated repetition".
* **Context only, never emitted (6):** selective_presentation, material_omission,
  misleading_framing, decontextualized_quotation, fabricated_authority, impersonation. These
  need the original source, the omitted facts or provenance data, so the text alone cannot
  show them.

## Detector rules

* Own sentence splitter (`. ! ? 。 ！ ？ ؟ ۔ । …` and newlines; decimals, abbreviations and
  initials handled; sentences over 1000 characters are cut at whitespace).
* Cue types are `phrase` (whitespace and apostrophe tolerant) and `regex` (bounded quantifiers
  only). Both are compiled with IGNORECASE and wrapped in word-boundary lookarounds that also
  treat Arabic and Devanagari combining marks as word characters. Arabic allows the optional
  proclitics و ف ب ل ك and ال. Chinese uses substring matching with Simplified and Traditional
  forms. `zh`, `zh-Hans` and `zh-Hant` all map to the zh lexicon; region tags such as `pt-BR`
  map to their base language. An unknown language gets English plus language-independent cues,
  with a note in the reason.
* An optional `unless` regex suppresses a cue when the same sentence has a sourcing marker,
  for example "according to", "survey", or a named university or institute. This applies to
  statistics and expert appeals.
* Overlapping matches count once, so "puppet government" and "puppet" are one cue.
* **Confidence:** `moderate` only if at least 2 distinct cues for the same category fire in
  one sentence and at least one has weight 2. Otherwise it is `low`. Single-word cues are
  weight 1, and the loader enforces this for phrases.
* **Quote and report awareness:** if a cue sits inside quotation marks (`" " « » „ “ ” 「 」 『 』`)
  and the sentence contains a reporting verb in the lexicon language, the reason gets
  "quoted or reported; may describe rather than use the technique" and confidence is capped
  at `low`.
* **Debunking or negation:** the cap also applies when the sentence contains a distancing
  marker such as "no evidence", "debunked", "conspiracy theory" or "baseless".
* **Satire:** a text with an explicit satire or parody label at the start (`[Satire]`,
  `Sátira:`) or a `#satire` hashtag returns no candidates. Someone could game this by adding
  the label. Analysts reviewing labelled satire should do so separately.

## Sources consulted

| Source | Retrieved? | Used for |
|---|---|---|
| DISARM techniques index, `generated_pages/techniques_index.md` (raw GitHub, DISARMFoundation/DISARMframeworks) | Yes, 2026-10-23 | All DISARM IDs and names |
| DISARM `generated_files/red_framework_ids.csv` | Yes | Cross-check that IDs exist in the Red grid |
| DISARM repo commit history | Yes | Version: **Red Framework V1.6** (commit 964938b, 2024-11-19); latest main commit seen 49df5f6 (2025-02-10) |
| disarm.foundation/framework | Yes | Context only. The framework documents influence-operation behaviours; a prototype v2.0 is in progress |
| IPA "devices", SemEval-2020 Task 11, SemEval-2023 Task 3 | Not retrieved (author background knowledge) | General inspiration for category names only; definitions are this project's own wording |

## DISARM mapping decisions

DISARM Red describes **operational behaviours** of influence operations: planning, asset
creation, personas, amplification and so on. It does not describe sentence-level rhetoric. A
single sentence that uses a rhetorical device is at most weak evidence relevant to a DISARM
technique, and never establishes one. So most categories have **no** DISARM mapping, which is
intentional. Seven IDs are mapped, each tagged with a `relation` that explains the gap:

| Category | DISARM ID | Name (as seen in the index) |
|---|---|---|
| conspiracy_narrative | T0022 | Leverage Conspiracy Theory Narratives |
| misleading_framing (context only) | T0076 | Distort |
| decontextualized_quotation (context only) | T0023.001 | Reframe Context |
| fabricated_authority (context only) | T0045 | Use Fake Experts |
| impersonation (context only) | T0143.003 | Impersonated Persona |
| repetition (cross-document) | T0084.001 | Use Copypasta |
| whataboutism | T0077 | Distract |

These were deliberately left unmapped despite surface similarity:

* identity_appeal / scapegoating → T0079 Divide or T0135.004 Polarise. Those are campaign objectives.
* ad_hominem / loaded_language → T0135.001 Smear or T0140.001 Defame. Those are objectives, not wordings.
* urgency_call_to_action → T0138 Motivate to Act. Too broad; legitimate calls to action are common.

No ID was included that was not seen with its name in a retrieved source.

## Evaluation (summary; full numbers in `framing_eval_results.json`)

The eval set is developer-authored and synthetic, written after the lexicons by the same
author. It is **not independent** and **not real-world**. It has 270 positive items: 6 per
category in English, and 2 per category in each of fr, es, ru, ar, fa and zh-Hans. It has 83
negative controls covering 8 control types in 11 languages, including criticism of the US,
Russia, China, Iran, France, Spain, Hungary, Israel, Saudi Arabia, Egypt, Turkey, India and the UK.
Items are split about 50/50 into dev and test. Lexicons were tuned only on dev mismatches:
one Arabic whataboutism regex was changed before the test split was examined.

Results from the run at the time of writing:

* **Test split:** micro P 0.97, R 0.81, F1 0.88. English recall was the lowest (0.67); it is
  the only language with deliberately paraphrased positives in quantity.
* **Negative controls (all):** 5/83 had any candidate (FPR 0.06, Wilson 95% CI 0.03–0.13).
  All 5 are deliberately "hard" English items:
  * "Experts say …" with the source in a separate clause;
  * "Act now" in a voter-registration notice;
  * "existential threat" in a minister's climate statement;
  * "What about the budget?";
  * "puppets" in a theatre review.
* Dev numbers are near-perfect and should be ignored as a performance estimate.

## Limitations

* Recall on paraphrased technique use is low. The detector finds stock wordings, not techniques.
* Precision on real, long, noisy documents is untested. Common cue words ("what about",
  "act now", "experts say", "traitor", "puppet", "existential threat") will produce low-confidence
  false positives in benign text.
* Lexicons for pt, de, tr, uk, ur and hi have no positive eval items and are effectively untested.
  ar, fa and zh are tested only on short, clean, lexicon-like sentences.
* There is no morphological analysis. Turkish, Russian and Ukrainian inflection is only partly
  covered by `\w*` suffixes, and Arabic and Persian spelling variants (diacritics, ZWNJ, hamza
  forms) only partly.
* Negation, irony, sarcasm and multi-sentence context are not modelled beyond the simple
  quote, report, debunk and satire markers. Sourcing in a neighbouring sentence is not seen.
* A single developer wrote the lexicons and eval items, with no inter-annotator agreement.
  Cultural and register bias is possible even though actor names are excluded.
* Confidence is a rule-based summary of cue agreement, not a calibrated probability.
