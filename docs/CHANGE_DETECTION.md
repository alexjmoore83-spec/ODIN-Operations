# Deterministic Change Detection Specification
### ODIN Operations (Beta v0.1 — Phase 4C)

---

## 1. Overview & Architecture

Phase 4C implements a deterministic, transparent Change Detection Engine that evaluates observable changes in Watchlist monitoring streams against historical baselines.

$$\text{WATCHLIST} \longrightarrow \text{COLLECTION} \longrightarrow \text{WATCHLIST MATCHES} \longrightarrow \text{BASELINE COMPARISON} \longrightarrow \text{CHANGE DETECTION} \longrightarrow \text{ANALYST REVIEW} \longrightarrow \text{OPTIONAL AI EXPLANATION}$$

### Core Design Principles:
1. **Analyst Sovereignty & Epistemic Boundaries**: Detections are strictly **COMPUTED** platform signals. The engine **never** infers adversarial intent, coordination, attribution, maliciousness, bot activity, responsibility, or causality.
2. **Transparent, Simple Thresholds**: Every detection explains exactly how its metrics were calculated and compared to the baseline.
3. **No Autonomous Alert Decision-Making**: AI does not create, trigger, or decide alerts. Detections are computed deterministically. AI is used solely as an optional explanation layer upon explicit analyst request.
4. **No Automatic Evidence Promotion**: Detections may cross-reference existing evidence tokens (`EVID-xxxxxx`) for context, but never automatically promote unvalidated documents to evidence.
5. **Investigation Isolation**: Detections inherit the investigation scope of their parent watchlist. Listings and analytics are isolated per investigation.
6. **Deterministic Replay**: Re-evaluating the engine against identical data streams yields identical results with zero duplicate detection records.

---

## 2. Core Detection Signals & Threshold Logic

| Signal Type | Deterministic Logic | Thresholds | Epistemic Description Example |
| :--- | :--- | :--- | :--- |
| **`VOLUME_SPIKE`** | Compares collected volume in current run against historical mean of prior runs. | Current $\ge 2.0 \times$ Baseline AND Diff $\ge 3$ items. Requires $\ge 1$ prior run (no false spike on first run). | `Current run volume (45 items) exceeded historical baseline (12.0 items/run) by +275.0% (ratio 3.75x >= 2.0x, diff 33.0 >= 3.0). Classification: COMPUTED.` |
| **`NEW_SOURCE`** | Identifies source domains/publishers appearing in current matches that were absent from all prior matches. | $S_{\text{current}} \setminus S_{\text{prior}} \ne \emptyset$. | `Source domain/publisher 'Maritime Herald' was observed for the first time in Watchlist #1. Historical baseline contained 4 sources. Classification: COMPUTED.` |
| **`NEW_ENTITY`** | Identifies named entities (accounts, hashtags, locations, organizations) in current matches absent from prior baseline. | $E_{\text{current}} \setminus E_{\text{prior}} \ne \emptyset$ using deterministic gazetteer & regex extraction. | `Entity 'Nord Stream AG' (ORGANIZATION) was observed for the first time in Watchlist #1. Historical baseline contained 12 distinct entities. Classification: COMPUTED.` |
| **`PLATFORM_SHIFT`** | Detects a substantial percentage point shift in platform distribution. | Shift in platform share $|P_{\text{current}} - P_{\text{prior}}| \ge 25.0\%$ pp, min 3 items in both windows. | `Platform/source 'Bluesky' shifted from 10.0% of baseline matches to 80.0% of current run matches (+70.0 percentage points; threshold +/-25.0%). Classification: COMPUTED.` |
| **`NARRATIVE_ACTIVITY`** | Detects a surge in documents associated with an established narrative. | Current docs $\ge 2$ AND (Prior docs $= 0$ OR Current $\ge 2.0 \times$ Prior). | `Activity for narrative 'Baltic Cable Sabotage' increased to 3 documents in current run (baseline: 0 documents). Threshold: >=2 docs and >=2.0x baseline. Classification: COMPUTED.` |
| **`CONTENT_UPDATE`** | Detects document appearance updates or wire syndication republications. | Matched items with `match_state == 'UPDATED'`. | `Document #401 ('Wire report initial publication...') recorded an appearance update or syndication reprint (seen count: 2, hash: 186de8e13c6e...). Classification: COMPUTED.` |

---

## 3. Relational Data Model

The `Detection` entity is defined in `app/database/models.py`:

```mermaid
erDiagram
    Investigation ||--o{ Detection : scopes
    Watchlist ||--o{ Detection : generates
    Detection {
        int id PK
        int watchlist_id FK
        int investigation_id FK
        string detection_type
        string title
        text description
        string baseline_value
        string current_value
        string change_value
        float change_percent
        datetime window_start
        datetime window_end
        datetime created_at
        string status
        text evidence_ids_json
        text metadata_json
    }
```

### Lifecycle Statuses:
- **`NEW`**: Initial unreviewed detection.
- **`REVIEWED`**: Analyst has reviewed and acknowledged the computed change.
- **`DISMISSED`**: Analyst has dismissed the signal as routine or non-actionable.

---

## 4. Grounded AI Explanation

Analysts can optionally request an AI explanation for any detection via `ChangeDetectionService.explain_detection(detection_id)`:
- Prompts the existing `AnalystAgent` to explain the observable change using only verified evidence records.
- Strictly adheres to the 4-part analytical format:
  1. `OBSERVED`: Primary empirical evidence and verified document records.
  2. `COMPUTED`: The exact mathematical metric and baseline comparison.
  3. `INTERPRETED`: Plausible analytical hypotheses (e.g. organic media cycle vs syndication timing).
  4. `NOT ESTABLISHED`: Gaps, caveats, and explicit disclaimer that adversarial intent or attribution is not established.
- Strictly prohibits hallucinating or inventing `EVID-xxxxxx` tokens.

---

## 5. UI Integration & Analyst Controls

The Change Detection section is integrated into the frozen Watchlist interface in `app/ui/collection_view.py`:
- **Evaluate Signals Button**: Evaluates active watchlists deterministically on demand.
- **Filter Controls**: Filter by signal type (`ALL`, `VOLUME_SPIKE`, `NEW_SOURCE`, `NEW_ENTITY`, `PLATFORM_SHIFT`, `NARRATIVE_ACTIVITY`, `CONTENT_UPDATE`) and status (`ALL`, `NEW`, `REVIEWED`, `DISMISSED`).
- **Detection Card**: Displays computed metric baseline, current value, delta, and exact computation description using theme tokens (`var(--bg-panel)`, `var(--border-subtle)`).
- **Interactive Actions**:
  - `Mark Reviewed`: Moves signal to `REVIEWED` status.
  - `Dismiss`: Moves signal to `DISMISSED` status.
  - `Explain Detection (AI)`: Synthesizes a grounded 4-part assessment inline.
