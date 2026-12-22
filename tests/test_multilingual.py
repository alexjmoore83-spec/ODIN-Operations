"""
Deterministic Verification Test Suite for Phase 4D: Multilingual OSINT Support.
Tests A through R covering language detection, translation provenance, original-source preservation,
failure resilience, RTL/Unicode handling, and investigation isolation.
Runs 100% offline with MockProvider and test fixtures.
"""

import hashlib
import pytest
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.database.session import SessionLocal, init_db
from app.database.models import (
    Document,
    DocumentAppearance,
    DocumentTranslation,
    Evidence,
    Investigation,
    Source,
)
from app.translation.models import (
    SupportedLanguage,
    TranslationStatus,
    LanguageDetectionResult,
    TranslationResult,
)
from app.translation.detector import detect_language
from app.translation.base import compute_sha256
from app.translation.providers.mock import MockTranslationProvider, KNOWN_TRANSLATIONS
from app.translation.service import TranslationService, get_translation_service
from app.translation.registry import TranslationRegistry
from app.ui.multilingual import (
    render_multilingual_content_view,
    is_multilingual_document,
    RTL_LANGUAGES,
)
from app.ai.context_builder import AnalyticalContextBuilder


from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.database.models import Base


@pytest.fixture
def db_session():
    """In-memory SQLite database for isolated test execution."""
    test_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(test_engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


# ==============================================================================
# TEST A: Russian detection
# ==============================================================================
def test_a_russian_detection():
    text = "Министерство иностранных дел РФ сделало заявление о безопасности."
    res = detect_language(text)
    assert res.language == SupportedLanguage.RUSSIAN.value
    assert res.confidence >= 0.80
    assert res.is_supported is True
    assert res.script == "Cyrillic"


# ==============================================================================
# TEST B: Chinese detection
# ==============================================================================
def test_b_chinese_detection():
    text = "外交部发言人就有关问题答记者问并阐述中方立场。"
    res = detect_language(text)
    assert res.language == SupportedLanguage.CHINESE.value
    assert res.confidence >= 0.80
    assert res.is_supported is True
    assert res.script == "Han"


# ==============================================================================
# TEST C: Arabic detection
# ==============================================================================
def test_c_arabic_detection():
    text = "أعلنت وزارة الخارجية عن بيان رسمي اليوم بشأن التطورات."
    res = detect_language(text)
    assert res.language == SupportedLanguage.ARABIC.value
    assert res.confidence >= 0.80
    assert res.is_supported is True
    assert res.script == "Arabic"


# ==============================================================================
# TEST D: Persian/Farsi detection
# ==============================================================================
def test_d_persian_detection():
    text = "وزارت امور خارجه ایران در تهران بیانیه ای درباره مذاکرات هسته ای صادر کرد."
    res = detect_language(text)
    assert res.language == SupportedLanguage.PERSIAN.value
    assert res.confidence >= 0.80
    assert res.is_supported is True
    assert res.script == "Arabic"


# ==============================================================================
# TEST E: Turkish detection
# ==============================================================================
def test_e_turkish_detection():
    text = "Dışişleri Bakanlığı tarafından yapılan açıklamada görüşmelerin devam ettiği belirtildi."
    res = detect_language(text)
    assert res.language == SupportedLanguage.TURKISH.value
    assert res.confidence >= 0.80
    assert res.is_supported is True
    assert res.script == "Latin"


# ==============================================================================
# TEST F: Dari handling / documented limitation
# ==============================================================================
def test_f_dari_handling_and_limitation():
    # 1. Dari text with distinct Afghan administrative / geographic markers
    dari_text = "وزارت امور خارجه افغانستان در کابل در مورد امنیت ولسوالی های سرحدی گزارش داد."
    res_dari = detect_language(dari_text)
    assert res_dari.language == SupportedLanguage.DARI.value
    assert res_dari.confidence >= 0.80
    assert "Dari" in res_dari.notes

    # 2. Perso-Arabic text without decisive Afghan or Iranian markers -> fa/prs
    undifferentiated = "گزارش جدید درباره تحولات اخیر و پیشرفت های حاصل شده منتشر گردید."
    res_undiff = detect_language(undifferentiated)
    assert res_undiff.language == SupportedLanguage.PERSIAN_DARI.value
    assert "fa/prs" in res_undiff.notes or "undifferentiated" in res_undiff.notes.lower()


# ==============================================================================
# TEST G: Original text preservation
# ==============================================================================
def test_g_original_text_preservation(db_session: Session):
    original_russian = "Министерство иностранных дел РФ сделало заявление о безопасности."
    content_hash = compute_sha256(original_russian)

    # Ingest document
    doc = Document(
        text=original_russian,
        title="Russian Statement",
        author="mid_rf",
        platform="telegram",
        content_hash=content_hash,
        language="ru",
    )
    db_session.add(doc)
    db_session.commit()

    service = get_translation_service()
    trans_record = service.translate_document(session=db_session, document=doc)
    db_session.commit()

    # Verify original document text was NEVER overwritten or altered
    reloaded_doc = db_session.query(Document).filter_by(id=doc.id).one()
    assert reloaded_doc.text == original_russian
    assert reloaded_doc.content_hash == content_hash
    assert reloaded_doc.text != trans_record.translated_text


# ==============================================================================
# TEST H: Translation record persistence
# ==============================================================================
def test_h_translation_record_persistence(db_session: Session):
    chinese_text = "外交部发言人就有关问题答记者问并阐述中方立场。"
    content_hash = compute_sha256(chinese_text)

    doc = Document(
        text=chinese_text,
        title="MFA Press Briefing",
        author="mfa_prc",
        platform="web",
        content_hash=content_hash,
        language="zh",
    )
    db_session.add(doc)
    db_session.commit()

    service = get_translation_service()
    trans = service.translate_document(session=db_session, document=doc)
    db_session.commit()

    assert trans is not None
    assert trans.id is not None
    assert trans.document_id == doc.id
    assert trans.source_language == "zh"
    assert trans.target_language == "en"
    assert trans.translation_status == TranslationStatus.TRANSLATED.value
    assert trans.translated_text is not None
    assert len(trans.translated_text) > 0


# ==============================================================================
# TEST I: Translation provenance
# ==============================================================================
def test_i_translation_provenance(db_session: Session):
    arabic_text = "أعلنت وزارة الخارجية عن بيان رسمي اليوم بشأن التطورات."
    orig_hash = compute_sha256(arabic_text)

    doc = Document(
        text=arabic_text,
        title="Arabic Official Announcement",
        author="mofa_ar",
        platform="news",
        content_hash=orig_hash,
        language="ar",
    )
    db_session.add(doc)
    db_session.commit()

    service = get_translation_service()
    trans = service.translate_document(session=db_session, document=doc)
    db_session.commit()

    assert trans.original_text_hash == orig_hash
    assert trans.translated_text_hash == compute_sha256(trans.translated_text)
    assert trans.translation_provider == "MockProvider"
    assert trans.translation_model is not None
    assert trans.created_at is not None
    assert trans.updated_at is not None


# ==============================================================================
# TEST J: Translation failure does not break ingestion
# ==============================================================================
def test_j_translation_failure_does_not_break_ingestion(db_session: Session):
    # Setup registry with failing mock provider
    failing_provider = MockTranslationProvider(simulate_failure=True)
    custom_registry = TranslationRegistry()
    custom_registry.register_provider("mock", failing_provider)
    custom_service = TranslationService(registry=custom_registry)

    turkish_text = "Dışişleri Bakanlığı tarafından yapılan açıklamada görüşmelerin devam ettiği belirtildi."
    content_hash = compute_sha256(turkish_text)

    doc = Document(
        text=turkish_text,
        title="Turkish Diplomacy Update",
        author="mfa_tr",
        platform="press",
        content_hash=content_hash,
        language="tr",
    )
    db_session.add(doc)
    db_session.commit()

    # Process via service with failing provider
    trans_record = custom_service.translate_document(session=db_session, document=doc)
    db_session.commit()

    # Document must remain completely intact and valid
    reloaded_doc = db_session.query(Document).filter_by(id=doc.id).one()
    assert reloaded_doc.text == turkish_text
    assert trans_record is not None
    assert trans_record.translation_status == TranslationStatus.TRANSLATION_FAILED.value
    assert trans_record.translated_text is None
    assert trans_record.error_message is not None


# ==============================================================================
# TEST K: Missing provider returns TRANSLATION_UNAVAILABLE safely
# ==============================================================================
def test_k_missing_provider_returns_translation_unavailable(db_session: Session):
    unavail_provider = MockTranslationProvider(simulate_unavailable=True)
    custom_registry = TranslationRegistry()
    custom_registry.register_provider("mock", unavail_provider)
    custom_service = TranslationService(registry=custom_registry)

    text = "Министерство иностранных дел РФ сделало заявление."
    doc = Document(
        text=text,
        title="Russian News",
        author="mid",
        platform="telegram",
        content_hash=compute_sha256(text),
        language="ru",
    )
    db_session.add(doc)
    db_session.commit()

    trans = custom_service.translate_document(session=db_session, document=doc)
    db_session.commit()

    assert trans is not None
    assert trans.translation_status == TranslationStatus.TRANSLATION_UNAVAILABLE.value
    assert trans.translated_text is None
    assert "offline" in trans.error_message.lower() or "unconfigured" in trans.error_message.lower()


# ==============================================================================
# TEST L: Mock translation works offline
# ==============================================================================
def test_l_mock_translation_works_offline():
    mock = MockTranslationProvider()
    assert mock.is_available() is True
    assert mock.provider_name == "MockProvider"

    res = mock.translate(
        text="Министерство иностранных дел РФ сделало заявление.",
        source_language="ru",
        target_language="en",
    )
    assert res.status == TranslationStatus.TRANSLATED.value
    assert res.translated_text == "The foreign ministry made a statement."
    assert res.original_text_hash == compute_sha256("Министерство иностранных дел РФ сделало заявление.")
    assert res.translated_text_hash == compute_sha256(res.translated_text)


# ==============================================================================
# TEST M: Translation does not create evidence automatically
# ==============================================================================
def test_m_translation_does_not_create_evidence_automatically(db_session: Session):
    text = "وزارت امور خارجه ایران در تهران بیانیه ای صادر کرد"
    doc = Document(
        text=text,
        title="Iran Statement",
        author="mfa_ir",
        platform="irna",
        content_hash=compute_sha256(text),
        language="fa",
    )
    db_session.add(doc)
    db_session.commit()

    # Pre-translation evidence count for this document
    ev_count_before = db_session.query(Evidence).filter_by(document_id=doc.id).count()
    assert ev_count_before == 0

    service = get_translation_service()
    trans = service.translate_document(session=db_session, document=doc)
    db_session.commit()

    assert trans is not None
    # Post-translation evidence count must still be zero!
    ev_count_after = db_session.query(Evidence).filter_by(document_id=doc.id).count()
    assert ev_count_after == 0, "Translation must NOT create new Evidence records automatically!"


# ==============================================================================
# TEST N: Cross-investigation isolation
# ==============================================================================
def test_n_cross_investigation_isolation(db_session: Session):
    inv1 = Investigation(title="Inv 1 - Foreign Policy", research_question="Foreign statements", status="ACTIVE")
    inv2 = Investigation(title="Inv 2 - Cyber Telemetry", research_question="Server intrusions", status="ACTIVE")
    db_session.add_all([inv1, inv2])
    db_session.commit()

    text = "外交部发言人就有关问题答记者问"
    doc = Document(
        text=text,
        title="Diplomatic Statement",
        author="spox",
        platform="mfa",
        content_hash=compute_sha256(text),
        language="zh",
    )
    db_session.add(doc)
    db_session.flush()

    service = get_translation_service()
    service.translate_document(session=db_session, document=doc)

    # Attach evidence only to inv1
    ev_token = f"EVID-{doc.id:06d}"
    ev = Evidence(
        evidence_id=ev_token,
        document_id=doc.id,
        investigation_id=inv1.id,
        excerpt=text,
        evidence_type="text_excerpt",
        collected_at=datetime.now(timezone.utc),
    )
    db_session.add(ev)
    db_session.commit()

    # Query context builder under inv2
    builder = AnalyticalContextBuilder(session=db_session)
    ctx2 = builder.build_context("spokesperson journalists questions", investigation_id=inv2.id)

    # Must NOT leak inv1's translated evidence into inv2's scope
    ev_ids2 = [e["evidence_id"] for e in ctx2["observed_evidence"]]
    assert ev_token not in ev_ids2
    assert f"EVID-{doc.id:06d}" not in ctx2["authorized_evidence_tokens"]


# ==============================================================================
# TEST O: Unicode preservation
# ==============================================================================
def test_o_unicode_preservation():
    # Multi-script complex Unicode text
    unicode_payload = "Русский 🇷🇺 • 中文 🇨🇳 • العربية 🇸🇦 • فارسی 🇮🇷 • Türkçe 🇹🇷 • Dari"
    res = detect_language(unicode_payload)
    assert res is not None

    service = get_translation_service()
    trans_res = service.translate_text(unicode_payload, source_language="unknown")
    assert trans_res.original_text == unicode_payload
    # Hash must be stable across UTF-8 encode
    expected_hash = hashlib.sha256(unicode_payload.encode("utf-8")).hexdigest()
    assert trans_res.original_text_hash == expected_hash


# ==============================================================================
# TEST P: RTL text rendering / data handling
# ==============================================================================
def test_p_rtl_text_rendering_data_handling():
    arabic_res = detect_language("أعلنت وزارة الخارجية عن بيان رسمي اليوم")
    assert arabic_res.language in RTL_LANGUAGES

    persian_res = detect_language("وزارت امور خارجه ایران در تهران")
    assert persian_res.language in RTL_LANGUAGES

    dari_res = detect_language("وزارت امور خارجه افغانستان در کابل ولسوالی پوهنتون")
    assert dari_res.language in RTL_LANGUAGES

    turkish_res = detect_language("Dışişleri Bakanlığı tarafından yapılan açıklama")
    assert turkish_res.language not in RTL_LANGUAGES


# ==============================================================================
# TEST Q: Deterministic retranslation does not create uncontrolled duplicates
# ==============================================================================
def test_q_deterministic_retranslation_no_duplicates(db_session: Session):
    text = "Российские исследователи опубликовали отчет по кибербезопасности."
    doc = Document(
        text=text,
        title="Security Briefing",
        author="mid_rf",
        platform="telegram",
        content_hash=compute_sha256(text),
        language="ru",
    )
    db_session.add(doc)
    db_session.commit()

    service = get_translation_service()
    # First translation
    t1 = service.translate_document(session=db_session, document=doc, force=False)
    db_session.commit()
    count1 = db_session.query(DocumentTranslation).filter_by(document_id=doc.id).count()
    assert count1 == 1

    # Second translation (retranslation attempt)
    t2 = service.translate_document(session=db_session, document=doc, force=False)
    db_session.commit()
    count2 = db_session.query(DocumentTranslation).filter_by(document_id=doc.id).count()
    assert count2 == 1, "Idempotent retranslation must NOT create duplicate rows!"
    assert t1.id == t2.id

    # Forced retranslation
    t3 = service.translate_document(session=db_session, document=doc, force=True)
    db_session.commit()
    count3 = db_session.query(DocumentTranslation).filter_by(document_id=doc.id).count()
    assert count3 == 1, "Forced retranslation must update the existing record, not insert duplicates!"
    assert t1.id == t3.id


# ==============================================================================
# TEST R: UI integration smoke test
# ==============================================================================
def test_r_ui_integration_smoke_test(db_session: Session):
    text = "Министерство иностранных дел РФ сделало срочное заявление для прессы."
    doc = Document(
        text=text,
        title="Russian News Smoke",
        author="mid",
        platform="web",
        content_hash=compute_sha256(text),
        language="ru",
    )
    db_session.add(doc)
    db_session.commit()

    service = get_translation_service()
    service.translate_document(session=db_session, document=doc)
    db_session.commit()

    # Verify helper checks
    assert is_multilingual_document(doc) is True

    # English doc returns False
    en_doc = Document(
        text="The president addressed the general assembly today.",
        title="English Doc",
        author="press",
        platform="web",
        content_hash=compute_sha256("The president addressed the general assembly today."),
        language="en",
    )
    assert is_multilingual_document(en_doc) is False
