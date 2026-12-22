# Intelligence Analyst User Guide
### ODIN Operations (Beta v0.1)

---

## 1. Introduction & Methodology

This platform is an analyst-support system designed to augment human research capabilities. It does not replace human judgment, make autonomous operational decisions, or label individuals pejoratively.

All analytical synthesis follows structured intelligence analysis doctrines, distinguishing empirical facts from computed metrics, analytical inferences, and collection limitations.

---

## 2. Standard Analytical Workflow

```
1. Situational Awareness (HOME)
   ↓ Inspect emerging themes, volume velocity, and cross-platform presence
2. Narrative Deep Dive (NARRATIVES)
   ↓ Trace lifecycle phase (Emergence → Growth → Peak → Decline) and inspect supporting vs debunking records
3. Network & Link Analysis (NETWORKS)
   ↓ Identify bridging nodes and community partitions without pejorative labeling
4. Propagation Tracking (PROPAGATION)
   ↓ Map chronological sequence, transition time lags, and Sankey flow volume
5. Structured Investigation (INVESTIGATIONS)
   ↓ Formulate research hypothesis, mint EVID tokens, record validated findings
6. AI Analyst Assistant (AI ANALYST)
   ↓ Query evidence-grounded assistant; verify citations and review 4-part taxonomy synthesis
7. Intelligence Production (REPORTS)
   ↓ Generate and export 13-section Analyst Report or 8-section Executive Brief
```

---

## 3. Interpreting Core Metrics

### 3.1 Emerging Theme Score
Computed from 4 measurable components:
$$\text{Emerging Score} = 0.35 \times \text{NormVelocity} + 0.25 \times \text{Novelty} + 0.25 \times \text{CrossPlatform} + 0.15 \times \text{NormVolume}$$
- **Velocity**: Rate of volume change over the past 72 hours compared to prior baseline.
- **Novelty Ratio**: Percentage of documents in the cluster published in the recent monitoring window.
- **Cross-Platform Count**: Number of distinct monitored platforms where the theme was registered.

### 3.2 Narrative Lifecycle Stages
- **Emergence**: Low initial volume; narrative is localized to early-adopter platforms.
- **Growth**: Consistent positive velocity; cross-platform transition observed.
- **Amplification**: Rapid acceleration; highest daily volume spikes.
- **Peak**: Turning point of maximum volume; saturation across platforms.
- **Decline**: Negative velocity; message frequency diminishes.

### 3.3 Network Centrality & Bridging Nodes
- **Degree Centrality**: Measure of direct interactions (mentions, replies, co-occurrences). High degree denotes a hub.
- **Betweenness Centrality**: Frequency with which a node falls on the shortest path between other pairs of nodes. High betweenness denotes an information conduit or **bridging node** connecting distinct communities.
- **PageRank**: Probability-based importance measure.

> [!IMPORTANT]
> **Neutral Analytical Governance**: High network centrality or bridging position does not imply malicious intent or technical coordination. Nodes may represent legitimate aggregators, journalists, or popular community members.

### 3.4 Coordination Indicators
Evaluated across 4 transparent observable dimensions:
1. **Text Similarity (Jaccard Index $\ge 0.80$)**: Near-identical or copy-pasted text across accounts.
2. **Temporal Synchronization ($\le 300\text{s}$)**: Bursts of synchronized posting within narrow time windows.
3. **Shared URLs & Domains**: Multiple accounts distributing identical external links.
4. **Common Hashtags**: Repeated co-adoption of uncommon or targeted hashtags.

> [!WARNING]
> Status output `Coordination indicators detected` denotes behavioral correlation. It does **not** prove technical botnet control. Always conduct manual inspection of account creation dates, client user-agents, and conversational context before operational attribution.

---

## 4. Evidence Grounding & The 4-Part Analytical Taxonomy

When interacting with the **AI Analyst Assistant** or reading generated intelligence briefs, every assessment is structured into 4 distinct evidentiary categories:

### Part 1: OBSERVED (Primary Evidence Records)
- Represents direct, empirical statements grounded in monitored source data.
- **Mandatory Evidentiary Citations**: Every substantive assertion must cite a verifiable evidence token (e.g. `[EVID-xxxxxx]`).
- Includes platform metadata, author identifiers, publication timestamps, and verbatim or excerpted quotes.

### Part 2: COMPUTED (Deterministic Platform Metrics)
- Represents mathematically verified metrics calculated by the local analytical engine:
  - Network graph metrics: active nodes, edge counts, Louvain modularity clusters, bridging nodes.
  - Lifecycle dynamics: topic velocity percentage, volume acceleration, estimated peak timestamp.
  - Cross-platform diffusion: originating platform, downstream platform sequence, time lags (hours).
  - Coordination ratings: Jaccard text similarity index, temporal synchronization rating.

### Part 3: INTERPRETED (Analytical Deductions & Alternative Explanations)
- Represents the analyst's or AI's probabilistic deductions based on observed and computed findings.
- **Mandatory Alternative Explanations**: In accordance with structured analytic techniques (e.g. Analysis of Competing Hypotheses), this section must present at least one plausible alternative explanation (such as coincidental organic virality, authentic breaking news reaction, or uncoordinated sharing).

### Part 4: NOT ESTABLISHED (Limitations & Human Validation)
- Delineates what the data **cannot** prove:
  - Technical attribution (attribution to specific nation-states or command structures cannot be established from public OSINT metadata alone).
  - Intent or covert coordination (behavioral similarities cannot definitively distinguish automated botnets from coordinated organic activism or news syndication).
  - Data gaps: collection archive scope, unindexed private/encrypted channels.
  - Requirement for human analyst corroboration before operational dissemination.

---

## 5. AI Assistant Telemetry & Provenance Badges

In the **🤖 AI ANALYST** view, each assistant response displays a live metadata badge row:
- **🤖 Provider**: Active AI provider utilized (e.g. `Mock Provider`, `Google Gemini`, `OpenRouter`).
- **Model**: Specific model architecture executed (e.g. `gemini-2.5-flash`, `llama-3.3-70b-instruct`).
- **⏱️ Latency**: End-to-end response generation time in milliseconds.
- **Route**: `Direct` when the primary provider responded successfully, or `⚠️ Fallback: Active` when an upstream provider timed out or returned an error and the system automatically failed over to the local mock provider.
- **📦 Evidence**: Count of primary source records retrieved by the Context Builder.
- **🔖 Citations**: Count of cryptographically verified `[EVID-xxxxxx]` tokens anchored to database records.

### Citation Auditing Alerts
If a synthesis references a token not found in the platform database (e.g. `[EVID-999999]`), the interface immediately displays a warning banner:
> ⚠️ **Citation Alert: Model referenced unverified token(s): `EVID-999999`**
Analysts should reject unverified claims and inspect the primary document archive in **📁 EVIDENCE**.

---

## 6. Intelligence Reporting

The platform supports two formal reporting standards:
1. **Analyst Report (13 Sections)**: Complete technical assessment covering Research Question, Scope, Collection, Methodology, Key Findings, Narrative Analysis, Network Analysis, Propagation Analysis, Evidence, Alternative Explanations, Confidence, Limitations, and Further Research.
2. **Executive Brief (8 Sections)**: Concise decision-support summary covering Executive Summary, Key Findings, What Changed, Why It Matters, Evidence, Confidence, Known Limitations, and Questions for Further Investigation.
