# Multilingual OSINT & Machine Translation Specification
### ODIN Operations (Beta v0.1)

---

## 1. Overview & Core Evidentiary Principle

The Multilingual OSINT layer enables cross-lingual open-source intelligence collection, analysis, and AI synthesis across high-priority foreign information environments.

### The Authoritative Evidentiary Principle
> **Original-Language Text is Authoritative Primary Ground Truth.**
> **Machine Translation is COMPUTED / DERIVED.**

1. **Never Replace Source Material**: Original source text is preserved verbatim and immutable in `Document.text`. It is never overwritten, truncated, or replaced by machine translation.
2. **Derived Representation**: Machine translation is stored in a separate relational entity (`DocumentTranslation`) and tagged as `COMPUTED` under the platform's 4-part analytical taxonomy (`OBSERVED`, `COMPUTED`, `INTERPRETED`, `NOT ESTABLISHED`).
3. **Evidence Boundary**: Machine translation does not create independent evidence records or mint new `EVID` tokens. Evidentiary citations must always anchor to the original source document and appearance provenance.

```
PUBLIC SOURCE
     │
     ▼
ORIGINAL SOURCE TEXT (Immutable)
     │
     ├─────────────────────────────────┐
     ▼                                 ▼
LANGUAGE DETECTION             CANONICAL DOCUMENT
(Deterministic Script Analysis)        (Document.text)
     │                                 │
     ▼                                 │
TRANSLATION LAYER                      │
(Provider-Agnostic Interface)          │
     │                                 │
     ▼                                 │
DOCUMENT TRANSLATION                   │
(DocumentTranslation)                 │
     │                                 │
     └──────────────┬──────────────────┘
                    ▼
          EVIDENCE & RAG LAYER
(Original Text + English Translation)
                    │
                    ▼
          AI SYNTHESIS CONTEXT
(Clearly labeled as derived machine translation)
                    │
                    ▼
              HUMAN ANALYST
```

---

## 2. Supported Intelligence Languages

The platform explicitly supports the following six non-English intelligence languages, with English (`en`) as the target pivot language:

| Language | ISO-639-1 | Script | Text Direction | Description |
| :--- | :--- | :--- | :--- | :--- |
| **Russian** | `ru` | Cyrillic | Left-to-Right (LTR) | Official news feeds, state media, Telegram channels, forum disclosures |
| **Simplified Chinese** | `zh` | Han (CJK) | Left-to-Right (LTR) | Diplomatic briefs, government white papers, official releases |
| **Arabic** | `ar` | Arabic | Right-to-Left (RTL) | Pan-Arab news agencies, regional bulletins, ministry declarations |
| **Persian / Farsi** | `fa` | Perso-Arabic | Right-to-Left (RTL) | Iranian media, official portals, domestic state releases |
| **Dari** | `prs` | Perso-Arabic | Right-to-Left (RTL) | Afghan official statements, provincial reports, regional administration |
| **Persian / Dari Undifferentiated** | `fa/prs` | Perso-Arabic | Right-to-Left (RTL) | Perso-Arabic script when regional lexical markers are absent |
| **Turkish** | `tr` | Latin | Left-to-Right (LTR) | Regional diplomatic statements, press announcements, maritime notices |
| **English** | `en` | Latin | Left-to-Right (LTR) | Target pivot language; no translation required |

---

## 3. Lightweight Deterministic Language Detection

The platform provides a lightweight, zero-dependency language detector (`app.translation.detector.detect_language`) requiring no neural weight files, heavy tokenizers, or external API calls:

- **Cyrillic Script Analysis**: Unicode range `[\u0400-\u04FF]` detecting Russian orthography.
- **Han Ideograph Analysis**: Unicode range `[\u4E00-\u9FFF]` detecting Simplified Chinese.
- **Arabic Script Analysis**: Unicode range `[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]` distinguishing Arabic from Perso-Arabic scripts.
- **Turkish Diacritic Analysis**: Distinctive Turkish characters (`ğ`, `Ğ`, `ı`, `İ`, `ş`, `Ş`) and functional vocabulary.
- **Latin Fallback**: Distinguishing standard English vocabulary and Latin text.

### Epistemic Boundary: Dari vs. Persian (Farsi)
> [!IMPORTANT]
> **Dari / Persian Boundary Safeguard**: Dari (Afghan Persian) and Western Persian (Farsi) share the Perso-Arabic alphabet and formal grammar.
> - When distinct Afghan administrative or geographic markers are observed (`پوهنتون`, `ولسوالی`, `افغانی`, `کابل`, `شاروالی`), the text is labelled as `prs`.
> - When distinct Iranian national or currency markers are observed (`ایران`, `تهران`, `تومان`, `ریال`, `سپاه`), the text is labelled as `fa`.
> - When text contains general Perso-Arabic orthography without decisive regional markers, the platform classifies it as **`fa/prs` (Persian-script / Dari-Persian undifferentiated)**.
> 
> The system strictly avoids inventing speculative dialect classifications.

---

## 4. Provider-Agnostic Translation Architecture

The translation layer decouples language translation from specific vendors through an abstract interface (`BaseTranslationProvider`):

```
app/translation/
├── __init__.py           # Package exports
├── base.py               # BaseTranslationProvider ABC & SHA-256 helpers
├── detector.py           # Deterministic language detector
├── models.py             # Data models, enums & detection results
├── registry.py           # TranslationRegistry managing provider lifecycle
├── service.py            # TranslationService orchestration
└── providers/
    ├── __init__.py
    ├── mock.py           # 100% offline air-gapped MockTranslationProvider
    ├── gemini.py         # Google Gemini API translation provider
    ├── openai_compatible.py # OpenRouter / Generic OpenAI-compatible provider
    └── ollama.py         # Local / Cloud Ollama translation provider
```

### Supported Engines
1. **Google Gemini (`GeminiTranslationProvider`)**: Reuses configured `GEMINI_API_KEY` and model settings (`gemini-2.5-flash`).
2. **OpenRouter / OpenAI-Compatible (`OpenAICompatibleTranslationProvider`)**: Reuses existing `OPENROUTER_API_KEY` or generic endpoints.
3. **Local / Cloud Ollama (`OllamaTranslationProvider`)**: Connects to configured Ollama instances.
4. **MockProvider (`MockTranslationProvider`)**: 100% offline deterministic engine for air-gapped deployments and automated verification.

Zero new API keys are required specifically for translation. Existing platform credentials are automatically inherited.

---

## 5. Cryptographic Provenance & Database Schema

Every translation is recorded in the `document_translations` table linked to the canonical `Document`:

| Field | Type | Description |
| :--- | :--- | :--- |
| `id` | `INTEGER PRIMARY KEY` | Autoincrement identifier |
| `document_id` | `INTEGER FK` | Link to canonical `documents.id` (CASCADE delete) |
| `source_language` | `VARCHAR(16)` | Identified source language (`ru`, `zh`, `ar`, `fa`, `prs`, `fa/prs`, `tr`) |
| `target_language` | `VARCHAR(16)` | Target translation language (`en`) |
| `original_text_hash` | `VARCHAR(64)` | SHA-256 hash of original document text at time of translation |
| `translated_text` | `TEXT` | Computed English translation text |
| `translated_text_hash` | `VARCHAR(64)` | SHA-256 hash of computed translated text |
| `translation_provider` | `VARCHAR(64)` | Provider used (`Google Gemini`, `OpenRouter`, `MockProvider`) |
| `translation_model` | `VARCHAR(128)` | Model identifier used |
| `translation_status` | `VARCHAR(32)` | Lifecycle status: `TRANSLATED`, `TRANSLATION_UNAVAILABLE`, `TRANSLATION_FAILED`, `NOT_REQUIRED` |
| `error_message` | `TEXT` | Error details if translation was unavailable or failed |
| `created_at` | `DATETIME` | UTC timestamp of initial translation |
| `updated_at` | `DATETIME` | UTC timestamp of latest retranslation |

### Idempotence & Uniqueness
A unique constraint `uq_document_translation_doc_target (document_id, target_language)` guarantees that retranslating a document updates the existing record rather than creating uncontrolled duplicate rows.

---

## 6. Non-Blocking Collection & Safe Ingestion Hooks

Translation is integrated as a safe, non-blocking step in the collection and ingestion pipeline:

1. When a new document is ingested via `app.ingestion.reconciler.reconcile_document_and_appearance`:
   - Language is detected automatically.
   - If non-English, `TranslationService.process_document_on_ingest()` triggers translation.
2. **Fault-Tolerant Non-Blocking Guarantee**:
   - If no translation provider is configured or network is unavailable, the status is set to `TRANSLATION_UNAVAILABLE`.
   - If an unexpected error occurs, the status is set to `TRANSLATION_FAILED`.
   - Document ingestion **always succeeds 100%**. Translation never blocks or aborts collection.

---

## 7. AI Synthesis Context & Search Grounding

### AI Context Framing
When non-English documents are passed to the AI Context Builder (`app.ai.context_builder.AnalyticalContextBuilder`):
- The original source excerpt and the English machine translation are both presented with explicit labels:
  ```
  [EVID-000042] Platform: telegram | Author: @mid_rf | Date: 2026-10-08 12:00 UTC | Hash: f918e75be61d...
  ORIGINAL SOURCE TEXT (ru): "Министерство иностранных дел РФ сделало заявление о безопасности."
  MACHINE TRANSLATION (English, derived via MockProvider): "The foreign ministry made a statement on security."
  ```
- The synthesis model is instructed that translations are derived representations, preventing the AI from hallucinating foreign quotes or claiming translation text is verbatim source.

### Search & Retrieval
Keyword retrieval matches against both original text and English translations:
- Analysts can search for English keywords (e.g. `ministry`, `statement`, `security`) and discover documents written in Russian, Chinese, or Arabic.
- Analysts can also search directly in native scripts.

---

## 8. UI Display & Right-to-Left (RTL) Rendering

The frozen UI design system is preserved without modification. Multilingual documents render a compact, accessible segmented toggle:

```
[ ORIGINAL ]    [ TRANSLATION ]    [ SIDE-BY-SIDE ]
```

1. **ORIGINAL**: Displays source text with proper text direction (`dir="rtl"` for Arabic, Persian, and Dari; `dir="ltr"` for Russian, Chinese, Turkish).
2. **TRANSLATION**: Displays English machine translation, provider telemetry, model identifier, and cryptographic hashes.
3. **SIDE-BY-SIDE**: Displays two columns side-by-side for simultaneous verification by intelligence analysts.

---

## 9. Security & Governance Considerations

1. **Zero Credential Exposure**: API keys and auth headers are never displayed in UI telemetry, logs, or translation metadata.
2. **Offline Air-Gap Safety**: Setting `AI_PROVIDER = mock` guarantees that no translation calls leave the local machine.
3. **Data Integrity Audit**: By comparing `original_text_hash` with `Document.content_hash`, an analyst can verify that the translation corresponds to the untampered source text.
