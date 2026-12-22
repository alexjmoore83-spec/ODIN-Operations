"""Tests for the integrity multilingual layer: language ID, matching normalization, statement typing."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app.integrity.language import (
    LANGUAGES,
    METHOD_VERSION,
    LanguageInfo,
    LanguageProfile,
    identify,
    identify_segment,
    register_language,
    split_sentences,
    unregister_language,
)
from app.integrity.normalize import (
    METHOD_VERSION as NORM_VERSION,
    name_skeleton,
    normalization_notes,
    normalize_for_matching,
    transliterate_to_latin,
)
from app.integrity.statements import (
    METHOD_VERSION as STMT_VERSION,
    STATEMENT_TYPES,
    StatementAssessment,
    classify_statement,
)

ROOT = Path(__file__).resolve().parents[1]


def _load_eval_module():
    spec = importlib.util.spec_from_file_location("eval_integrity_language", ROOT / "scripts/eval_integrity_language.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def test_method_versions():
    assert METHOD_VERSION == "langid-v1"
    assert NORM_VERSION == "norm-v1"
    assert STMT_VERSION == "stmt-v1"


def test_registry_covers_required_codes_and_nothing_is_validated():
    required = {"en", "fr", "es", "pt", "de", "tr", "ru", "uk", "ar", "fa", "ur", "hi", "zh-Hans", "zh-Hant", "ar-Latn"}
    assert required <= set(LANGUAGES)
    for info in LANGUAGES.values():
        assert isinstance(info, LanguageInfo)
        assert info.validated is False
        assert "developer-authored evaluation only" in info.notes


@pytest.fixture
def fake_language():
    info = LanguageInfo("xx-test", "Testlandic", ("Latin",), False, "developer-authored evaluation only; test fixture")
    register_language(info, ["blorf", "zindu", "quaxel", "vremp", "glonk"])
    yield info
    unregister_language("xx-test")


def test_register_language_is_returned_by_identify(fake_language):
    text = "Blorf zindu quaxel vremp glonk, zindu blorf quaxel vremp."
    prof = identify(text)
    assert prof.primary_language == "xx-test"
    assert LANGUAGES["xx-test"].name == "Testlandic"


def test_unregister_removes_language(fake_language):
    unregister_language("xx-test")
    assert "xx-test" not in LANGUAGES
    assert identify("Blorf zindu quaxel vremp glonk, zindu blorf quaxel vremp.").primary_language != "xx-test"


def test_register_language_rejects_bad_input():
    with pytest.raises(TypeError):
        register_language({"code": "yy"})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        register_language(LanguageInfo("yy", "Y", ()))


# ---------------------------------------------------------------------------
# Sentence splitting
# ---------------------------------------------------------------------------


def test_split_sentences_offsets_slice_original_exactly():
    text = "  Dr. Smith arrived at 3.5 pm!  Did he?\nYes. 今天下雨了。明天呢？ هل وصل؟ نعم۔ हाँ। Done"
    spans = split_sentences(text)
    pieces = [text[s:e] for s, e in spans]
    assert pieces == [
        "Dr. Smith arrived at 3.5 pm!", "Did he?", "Yes.", "今天下雨了。", "明天呢？", "هل وصل؟", "نعم۔", "हाँ।", "Done",
    ]
    # Every non-whitespace character is covered exactly once.
    covered = "".join(pieces)
    assert covered.replace(" ", "") == "".join(text.split())
    assert all(0 <= s < e <= len(text) for s, e in spans)


def test_split_sentences_empty_and_whitespace():
    assert split_sentences("") == []
    assert split_sentences("   \n  ") == []


def test_split_sentences_keeps_closing_quotes():
    text = 'He said "stop." Then he left.'
    assert [text[s:e] for s, e in split_sentences(text)] == ['He said "stop."', "Then he left."]


# ---------------------------------------------------------------------------
# Language identification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("The committee published its annual report on public transport this morning.", "en"),
        ("La commission a publié ce matin son rapport annuel sur les transports publics.", "fr"),
        ("La comisión publicó esta mañana su informe anual sobre el transporte público.", "es"),
        ("A comissão publicou nesta manhã o seu relatório anual sobre o transporte público.", "pt"),
        ("Die Kommission hat heute Morgen ihren Jahresbericht über den Nahverkehr veröffentlicht.", "de"),
        ("Komisyon bu sabah toplu taşıma hakkındaki yıllık raporunu yayımladı.", "tr"),
        ("Сегодня утром комиссия опубликовала свой ежегодный отчёт об общественном транспорте.", "ru"),
        ("Сьогодні вранці комісія оприлюднила свій щорічний звіт про громадський транспорт.", "uk"),
        ("نشرت اللجنة صباح اليوم تقريرها السنوي حول النقل العام.", "ar"),
        ("کمیسیون امروز صبح گزارش سالانه خود را درباره حمل و نقل عمومی منتشر کرد.", "fa"),
        ("کمیشن نے آج صبح پبلک ٹرانسپورٹ کے بارے میں اپنی سالانہ رپورٹ جاری کی ہے۔", "ur"),
        ("आयोग ने आज सुबह सार्वजनिक परिवहन पर अपनी वार्षिक रिपोर्ट जारी की है।", "hi"),
    ],
)
def test_identify_segment_core_languages(text, expected):
    lang, _script, conf, _notes = identify_segment(text)
    assert lang == expected
    assert 0.0 < conf <= 1.0


def test_zh_simplified_vs_traditional():
    assert identify_segment("这个国家的经济发展很快，我们对未来有信心。")[0] == "zh-Hans"
    assert identify_segment("這個國家的經濟發展很快，我們對未來有信心。")[0] == "zh-Hant"


def test_zh_without_distinguishing_characters_returns_generic_zh_with_note():
    # None of these characters are in the Simplified/Traditional table.
    lang, script, _conf, notes = identify_segment("大家好，今天一起去公园散步吧。")
    assert lang == "zh" and script == "Han"
    assert any("generic zh" in n for n in notes)


def test_ru_vs_uk_letters_and_stopwords():
    assert identify_segment("Мы обсудили это вчера и решили подождать ещё неделю.")[0] == "ru"
    assert identify_segment("Ми обговорили це вчора і вирішили почекати ще тиждень.")[0] == "uk"


def test_ar_vs_fa_vs_ur():
    assert identify_segment("ذهبت إلى السوق في الصباح واشتريت الخبز والفاكهة.")[0] == "ar"
    assert identify_segment("صبح به بازار رفتم و نان و میوه خریدم.")[0] == "fa"
    assert identify_segment("میں صبح بازار گیا اور روٹی اور پھل خریدے۔")[0] == "ur"


def test_arabizi_detected_with_note():
    lang, script, conf, notes = identify_segment("ya3ni ana msh 3aref eh elly 7asal embare7, wallahi")
    assert lang == "ar-Latn" and script == "Latin"
    assert any("Arabizi" in n for n in notes)
    assert conf <= 0.85


def test_romanized_russian_low_confidence():
    lang, _s, conf, notes = identify_segment("privet, kak dela? spasibo, vsyo normalno")
    assert lang == "ru-Latn"
    assert conf <= 0.5
    assert any("romanized Russian" in n for n in notes)


def test_arabic_dialect_note_keeps_language_ar():
    lang, _s, _c, notes = identify_segment("انا عايز اعرف هنروح فين دلوقتي")
    assert lang == "ar"
    assert any(n.startswith("dialect markers: Egyptian") for n in notes)


def test_msa_has_no_dialect_note():
    _lang, _s, _c, notes = identify_segment("أعلنت الحكومة عن خطة جديدة لدعم المزارعين في المناطق الريفية.")
    assert not any(n.startswith("dialect markers") for n in notes)


def test_short_text_low_confidence_and_note():
    _lang, _s, conf, notes = identify_segment("Merci bien")
    assert conf <= 0.4
    assert any(n.startswith("short text") for n in notes)


def test_hashtags_urls_mentions_emoji_digits_ignored():
    lang, _script, conf, notes = identify_segment("#breaking @newsdesk https://example.com/x 😀🔥 2024 12:30")
    assert lang == "und" and conf == 0.0
    assert any("ignored as language evidence" in n for n in notes)
    # Hashtag words in another language must not flip the language of the sentence.
    base = "Le gouvernement a présenté hier son nouveau budget pour la santé"
    assert identify_segment(base + " #breaking #news #today #update")[0] == "fr"


def test_empty_and_undetermined():
    for text in ("", "   ", "12345 !!! ??", "ok"):
        prof = identify(text)
        assert prof.primary_language == "und"
        assert prof.confidence == 0.0


def test_mixed_scripts_note_within_sentence():
    _l, _s, _c, notes = identify_segment("Мы смотрели новый сериал Stranger Things вчера")
    assert any(n.startswith("mixed scripts") for n in notes)


def test_code_switched_english_arabic_paragraph():
    text = (
        "The delegation arrived in Amman this afternoon for two days of meetings. "
        "وقال المتحدث باسم الوزارة إن المحادثات ستتناول ملف المياه والطاقة. "
        "Reporters were told a joint statement would follow on Thursday."
    )
    prof = identify(text)
    assert isinstance(prof, LanguageProfile)
    assert prof.is_multilingual is True
    langs = {seg.language for seg in prof.segments}
    assert {"en", "ar"} <= langs
    assert prof.primary_language == "en"
    for seg in prof.segments:
        assert text[seg.start:seg.end] == seg.text
    assert prof.scripts["Latin"] > prof.scripts["Arabic"] > 0


def test_monolingual_profile_and_to_dict_roundtrip():
    prof = identify("The river flooded two villages. Rescue teams worked through the night.")
    assert prof.primary_language == "en"
    assert prof.is_multilingual is False
    d = prof.to_dict()
    assert d["method_version"] == "langid-v1"
    assert d["segments"][0]["language"] == "en"
    json.dumps(d, ensure_ascii=False)


def test_confidence_lower_for_short_and_tied_text():
    long_conf = identify_segment("The council approved the new budget for schools and hospitals after a long debate.")[2]
    short_conf = identify_segment("the budget")[2]
    assert short_conf < long_conf
    # "a" and "de" are shared by several languages: a tie must be flagged and stay low.
    _lang, _s, tie_conf, notes = identify_segment("de a de a de a de a de a de a")
    assert any(n.startswith("ambiguous") for n in notes)
    assert tie_conf < 0.5


def test_identify_is_deterministic():
    text = "Hoy llueve en Madrid. Amanhã vai chover em Lisboa."
    assert identify(text).to_dict() == identify(text).to_dict()


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


def test_normalize_latin_diacritics():
    assert normalize_for_matching("  Él   está en São Paulo  ", "es") == "el esta en sao paulo"
    assert normalize_for_matching("Straße İstanbul ğüşçı", "de") == "strasse istanbul gusci"
    assert normalize_for_matching("Œuvre crème brûlée", "fr") == "oeuvre creme brulee"


def test_normalize_arabic():
    out = normalize_for_matching("الْعَرَبِيَّة أحمد إلى مكتبةٌ ٱلله ـــ ٣٤٥ ؤ ئ", "ar")
    assert out == "العربيه احمد الي مكتبه الله 345 و ي"


def test_normalize_persian_zwnj_and_letters():
    out = normalize_for_matching("می\u200cخواهم كتاب يك ۱۲۳", "fa")
    assert out == "می خواهم کتاب یک 123"


def test_normalize_urdu_heh_and_yeh_variants():
    # ه (Arabic heh) and ھ (do-chashmi) both fold to ہ; Arabic yeh to Urdu yeh.
    assert normalize_for_matching("بهی", "ur") == normalize_for_matching("بھی", "ur") == "بہی"


def test_normalize_chinese_traditional_to_simplified_no_segmentation():
    assert normalize_for_matching("這個國家說時間", "zh-Hant") == "这个国家说时间"
    assert " " not in normalize_for_matching("我们的国家", "zh-Hans")


def test_normalize_cyrillic():
    assert normalize_for_matching("Ёлка", "ru") == "елка"
    # Ukrainian letters stay distinct in normalize_for_matching ...
    assert normalize_for_matching("Їжак ґанок Є", "uk") == "їжак ґанок є"


def test_normalize_hindi_nukta():
    assert normalize_for_matching("क़ानून ज़िंदगी", "hi") == "कानून जिंदगी"


def test_normalize_does_not_mutate_input():
    original = "Ünïcödé — أحمد\u200c ۱۲"
    copy = str(original)
    out = normalize_for_matching(original, "ar")
    assert original == copy
    assert out is not original
    transliterate_to_latin(original, "ar")
    name_skeleton(original, "ar")
    assert original == copy


def test_transliteration_tables():
    assert transliterate_to_latin("Путин", "ru") == "Putin"
    assert transliterate_to_latin("Гривня", "uk") == "Hryvnya"
    assert transliterate_to_latin("بوتين", "ar") == "butin"
    assert transliterate_to_latin("पुतिन", "hi") == "putin"
    assert transliterate_to_latin("Αθήνα", "el") == "Athina"
    assert transliterate_to_latin("北京", "zh-Hans") == "北京"


def test_name_skeleton_putin_cross_script_equal():
    keys = {
        name_skeleton("Putin", "en"),
        name_skeleton("Путин", "ru"),
        name_skeleton("پوتین", "fa"),
        name_skeleton("بوتين", "ar"),
    }
    assert keys == {"btn"}


def test_name_skeleton_folds_ukrainian_vs_russian():
    assert name_skeleton("Зеленський", "uk") == name_skeleton("Зеленский", "ru") == name_skeleton("Zelensky", "en")


def test_normalization_notes():
    assert any("OpenCC" in n for n in normalization_notes("zh-Hant"))
    assert any("ة" in n for n in normalization_notes("ar"))
    assert any("Never" in n or "never" in n for n in normalization_notes("en"))


# ---------------------------------------------------------------------------
# Statement typing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sentence,language,expected",
    [
        ("Troops shelled the port of Odesa on 4 June, killing 6 civilians.", "en", "factual_claim"),
        ("Les autorités ont arrêté 15 personnes à Lyon en mai 2024.", "fr", "factual_claim"),
        ("I think this whole plan is a mistake.", "en", "opinion"),
        ("Creo que el plan es un error.", "es", "opinion"),
        ("Я считаю, что этот план ошибочный.", "ru", "opinion"),
        ("به نظر من این طرح اشتباه است.", "fa", "opinion"),
        ("我觉得这个计划是错误的。", "zh-Hant", "opinion"),
        ("The ceasefire will collapse within weeks.", "en", "prediction"),
        ("سوف ترتفع الأسعار في الصيف.", "ar", "prediction"),
        ("Цены будут расти.", "ru", "prediction"),
        ("Did the minister really resign?", "en", "question"),
        ("¿Quién pagó por esto?", "es", "question"),
        ("هل هذا صحيح؟", "ar", "question"),
        ("According to the governor, the bridge was destroyed.", "en", "attribution_report"),
        ("Selon la police, le suspect a fui.", "fr", "attribution_report"),
        ("据官方媒体报道，大桥被毁。", "zh-Hans", "attribution_report"),
        ("Prices are high because of greedy importers.", "en", "interpretation"),
        ("Это происходит потому что власти бездействуют.", "ru", "interpretation"),
        ("Long live the resistance!", "en", "rhetorical"),
    ],
)
def test_classify_statement_types(sentence, language, expected):
    a = classify_statement(sentence, language)
    assert isinstance(a, StatementAssessment)
    assert a.statement_type == expected, (a.statement_type, a.cues)
    assert a.statement_type in STATEMENT_TYPES
    assert 0.0 <= a.checkworthiness <= 1.0
    assert a.language == language
    assert any(n.startswith("cues fired:") for n in a.notes)


def test_checkworthiness_ordering():
    fact = classify_statement("Police arrested 40 protesters in Tbilisi on 3 March 2024.", "en")
    opinion = classify_statement("I think the police overreacted.", "en")
    question = classify_statement("Why did the police overreact?", "en")
    assert fact.statement_type == "factual_claim"
    assert fact.checkworthiness > opinion.checkworthiness
    assert fact.checkworthiness > question.checkworthiness


def test_attribution_with_checkable_claim_has_note_and_weight():
    a = classify_statement("According to the ministry, 14 soldiers were killed on Monday.", "en")
    assert a.statement_type == "attribution_report"
    assert a.checkworthiness > 0
    assert "contains reported claim" in a.notes


def test_satire_only_on_explicit_markers():
    assert classify_statement("SATIRE: Parliament votes to abolish Mondays.", "en").statement_type == "satire_marker"
    assert classify_statement("Parliament votes to abolish Mondays /s", "en").statement_type == "satire_marker"
    assert classify_statement("Сатира: министр запретил дождь.", "ru").statement_type == "satire_marker"
    sat = classify_statement("خبر ساخر: الوزير يمنع المطر.", "ar")
    assert sat.statement_type == "satire_marker" and sat.checkworthiness == 0.0
    # Absurd content without a marker is never labelled satire.
    for s in ("Parliament votes to abolish Mondays.", "The minister banned rain in 2024.", "Министр запретил дождь."):
        assert classify_statement(s, "en" if s[0] in "PT" else "ru").statement_type != "satire_marker"


def test_unknown_language_falls_back_to_universal_cues():
    a = classify_statement("Blorf zindu 2024?", "xx")
    assert a.statement_type == "question"
    assert any("no cue lexicon" in n for n in a.notes)


def test_empty_sentence():
    a = classify_statement("   ", "en")
    assert a.statement_type == "other" and a.checkworthiness == 0.0


# ---------------------------------------------------------------------------
# Eval data and script
# ---------------------------------------------------------------------------


def test_eval_data_provenance_and_splits():
    for name in ("language_id_eval.json", "statement_type_eval.json"):
        data = json.loads((ROOT / "app/integrity/data/eval" / name).read_text(encoding="utf-8"))
        assert "developer-authored" in data["provenance"] and "not independent" in data["provenance"]
        assert data["license"].startswith("MIT")
        splits = {i["split"] for i in data["items"]}
        assert splits == {"dev", "test"}
        ids = [i["id"] for i in data["items"]]
        assert len(ids) == len(set(ids))


def test_eval_script_runs_and_writes_per_language_results(tmp_path):
    mod = _load_eval_module()
    out = tmp_path / "results.json"
    assert mod.main(["--output", str(out), "--quiet"]) == 0
    res = json.loads(out.read_text(encoding="utf-8"))
    test_lid = res["language_id"]["test"]
    for code in ("en", "fr", "es", "pt", "de", "tr", "ru", "uk", "ar", "fa", "ur", "hi", "zh-Hans", "zh-Hant"):
        assert test_lid["per_class"][code]["support"] > 0
    assert 0.0 <= test_lid["overall"]["accuracy"] <= 1.0
    assert len(test_lid["overall"]["wilson95"]) == 2
    assert "short" in test_lid["subsets"] and "code_switch" in test_lid["subsets"]
    assert res["statement_typing"]["test"]["per_language"]["en"]["overall"]["n"] > 0
    assert res["limitations"]
    assert res["headline_split"] == "test"


def test_wilson_interval_helper():
    mod = _load_eval_module()
    lo, hi = mod.wilson(8, 10)
    assert lo == pytest.approx(0.490, abs=0.002) and hi == pytest.approx(0.943, abs=0.002)
    assert mod.wilson(0, 0) == (0.0, 0.0)


def test_second_script_sentence_marks_text_multilingual_even_if_language_within_script_is_uncertain():
    from app.integrity import language
    p = language.identify("The ministry said 40 people were arrested. وقال المتحدث إن الوضع مستقر.")
    assert p.is_multilingual is True
    assert {s.language for s in p.segments} >= {"en", "ar"}
    assert any("multiple scripts" in n or "code-switching" in n for n in p.notes)


def test_hashtag_in_another_script_does_not_make_text_multilingual():
    from app.integrity import language
    p = language.identify("The parliament approved the national budget for next year after a long debate #بغداد")
    assert p.is_multilingual is False
