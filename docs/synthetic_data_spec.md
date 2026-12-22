# Synthetic Demonstration Dataset Specification
### ODIN Operations (Beta v0.1)

---

## 1. Overview & Ethical Boundaries

To support rigorous testing, demonstration, and algorithm verification without handling sensitive, restricted, or unauthorized personal data, the platform includes a built-in synthetic dataset generator (`scripts/seed_demo_data.py`).

All generated data is strictly synthetic and explicitly tagged:
`[SYNTHETIC / DEMONSTRATION DATA]`

---

## 2. Dataset Dimensions & Topography

| Parameter | Ground-Truth Specification | Verified in DB |
|---|---|---|
| **Total Documents** | 10,500 documents | 10,500 |
| **Monitored Platforms** | 6 distinct synthetic platforms | 6 (`synth_x`, `synth_telegram`, `synth_bluesky`, `synth_mastodon`, `synth_forum`, `synth_news_rss`) |
| **Monitored Accounts** | 400 simulated open accounts | 400 (`synth_actor_001` to `synth_actor_400`) |
| **Temporal Span** | 30 contiguous days | 30 days ($T-30$ to $T_0$) |
| **Narrative Clusters** | 5 distinct operational scenarios | 5 |
| **Narrative Volume** | 6,500 documents (1,300 per narrative) | 6,500 |
| **Coordinated Cluster** | 10 puppet accounts (`coord_actor_01` to `coord_actor_10`) | 10 accounts, 400 synchronized posts |
| **Organic Chatter** | 3,600 non-coordinated background posts | 3,600 |

---

## 3. Ground-Truth Narrative Specifications

### Narrative A: Critical Port Logistics Breakdown
- **Description:** Claims alleging intentional paralysis, dock strikes, and cyber sabotage targeting Rotterdam container terminals.
- **Keywords:** `port`, `logistics`, `container backlog`, `dock strike`, `harbor authority`, `supply chain`
- **Planted Lifecycle:**
  - Origin: Day 1 (Planted Origin Platform: `synth_forum`)
  - Growth: Day 7
  - Peak: Day 14
  - Decline: Day 24
- **Propagation Path:** `synth_forum` → `synth_telegram` (+2.5h) → `synth_x` (+6.0h)

### Narrative B: Subsea Telecom Infrastructure Disruption
- **Description:** Claims alleging dual subsea fiber optic cables severed in the Baltic Sea corridor with attribution debates.
- **Keywords:** `subsea cable`, `fiber optic`, `telemetry outage`, `baltic sea`, `undersea link`, `fishing gear`
- **Planted Lifecycle:**
  - Origin: Day 4 (Planted Origin Platform: `synth_telegram`)
  - Growth: Day 10
  - Peak: Day 17
  - Decline: Day 26
- **Propagation Path:** `synth_telegram` → `synth_bluesky` (+3.0h) → `synth_x` (+7.5h)

### Narrative C: Electrical Substation SCADA Desynchronization
- **Description:** Claims asserting satellite RF interference inducing desynchronization in high-voltage electrical substations.
- **Keywords:** `power grid`, `substation`, `scada`, `rf interference`, `grid frequency`, `low earth orbit`
- **Planted Lifecycle:**
  - Origin: Day 6 (Planted Origin Platform: `synth_forum`)
  - Growth: Day 12
  - Peak: Day 19
  - Decline: Day 27
- **Propagation Path:** `synth_forum` → `synth_x` (+4.0h) → `synth_mastodon` (+9.0h)

### Narrative D: Maritime Chokepoint Rerouting & War-Risk Insurance
- **Description:** Claims reporting canal transit paralysis, war-risk insurance surcharges, and Cape of Good Hope rerouting.
- **Keywords:** `canal transit`, `shipping bottleneck`, `chokepoint`, `war risk insurance`, `cape route`, `carrier surcharge`
- **Planted Lifecycle:**
  - Origin: Day 9 (Planted Origin Platform: `synth_news_rss`)
  - Growth: Day 15
  - Peak: Day 22
  - Decline: Day 29
- **Propagation Path:** `synth_news_rss` → `synth_telegram` (+1.5h) → `synth_x` (+5.0h)

### Narrative E: Multi-Currency Settlement Gateway Latency
- **Description:** Claims alleging liquidity freezes and systemic software outages across international currency clearing gateways.
- **Keywords:** `clearing house`, `settlement gateway`, `cross border payment`, `liquidity freeze`, `currency exchange`, `interbank delay`
- **Planted Lifecycle:**
  - Origin: Day 12 (Planted Origin Platform: `synth_forum`)
  - Growth: Day 18
  - Peak: Day 25
  - Decline: Day 30
- **Propagation Path:** `synth_forum` → `synth_bluesky` (+3.5h) → `synth_x` (+8.0h)

---

## 4. Planted Coordinated Puppet Cluster

- **Accounts:** 10 accounts (`coord_actor_01` through `coord_actor_10`).
- **Behaviors Planted:**
  - **Identical Verbatim Text:** Injected 20 identical copy-paste text blocks repeated 20 times across the 10 accounts (Jaccard similarity = 1.0).
  - **Temporal Synchronization:** All 10 accounts post identical text blocks within a 45-second sliding window.
  - **Shared URL Amplification:** Identical short URL `https://news-wire-digest.org/alerts/breaking-bulletin` shared across all 10 actors.
- **Benchmark Goal:** The coordination detection algorithm must detect all 10 accounts with 100% recall without pejoratively designating them as "bots".

---

## 5. Provenance & Cryptographic Verification

Every document generated receives:
- Cryptographic SHA-256 content hash: `hashlib.sha256(text.encode()).hexdigest()`
- Unique document ID
- Publication timestamp with timezone awareness (UTC)
- Explicit Source attribution record
