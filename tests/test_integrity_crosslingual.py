"""Tests for app.integrity.crosslingual (cross-lingual claim matching candidates)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app.integrity import crosslingual as xl
from app.integrity.crosslingual import (
    METHOD_VERSION,
    MatchResult,
    PassageFeatures,
    cluster_passages,
    extract_features,
    match,
    register_embedding_provider,
)

ROOT = Path(__file__).resolve().parent.parent
EVAL_FILE = ROOT / "app" / "integrity" / "data" / "eval" / "crosslingual_eval.json"
CONCEPTS_FILE = ROOT / "app" / "integrity" / "data" / "concepts.json"


@pytest.fixture(autouse=True)
def _no_provider():
    register_embedding_provider(None)
    yield
    register_embedding_provider(None)


def F(text, lang=None, tr=None) -> PassageFeatures:
    return extract_features(text, lang, tr)


# ---------------------------------------------------------------------------
# Lexicon
# ---------------------------------------------------------------------------


def test_concept_lexicon_shape_and_provenance():
    data = json.loads(CONCEPTS_FILE.read_text(encoding="utf-8"))
    assert data["version"] == "concepts-v1"
    assert "not verified by native speakers" in data["provenance"]
    assert len(data["concepts"]) >= 110
    for c in data["concepts"]:
        for lang in xl.LEXICON_LANGUAGES:
            assert c["terms"].get(lang), (c["id"], lang)
    ids = {c["id"] for c in data["concepts"]}
    # Organisation / country names must not be concepts.
    assert not ids & {"nato", "russia", "china", "usa", "ukraine", "iran", "israel", "eu", "un"}


# ---------------------------------------------------------------------------
# Feature extraction
# ---------------------------------------------------------------------------


def test_numbers_arabic_indic_and_persian_digits():
    assert "12" in F("اعتقلت الشرطة ١٢ متظاهرا في تبليسي.", "ar").numbers
    f = F("پلیس ۱۲ معترض را بازداشت کرد و تورم ۳۲ درصد بود.", "fa")
    assert {"12", "32%"} <= f.numbers


def test_numbers_devanagari_digits_and_lakh():
    f = F("पुलिस ने १२ लोगों को गिरफ्तार किया और 5 लाख लोग प्रभावित हुए।", "hi")
    assert {"12", "500000"} <= f.numbers


def test_numbers_chinese_numerals_and_percent():
    f = F("警方逮捕了十二名抗议者，三万人参加游行，失业率为百分之二十一点三。", "zh-Hans")
    assert {"12", "30000", "21.3%"} <= f.numbers
    # Words that merely contain numeral characters are not numbers.
    assert not F("统一和一些万一的问题。", "zh-Hans").numbers


def test_numbers_separators_scales_years_and_identifiers():
    f = F("In 2024, 1,200 people fled; 2.5 million were displaced and 9,5% voted. An F-16 and S-400 were seen.", "en")
    assert {"Y2024", "1200", "2500000", "9.5%"} <= f.numbers
    assert "16" not in f.numbers and "400" not in f.numbers
    assert "3000000" in F("Около 3 млн человек", "ru").numbers
    assert "50000" in F("multa de R$ 50 mil por dia", "pt").numbers


def test_names_across_scripts_share_skeleton():
    keys = []
    for text, lang in [("Officials said Putin met Erdogan.", "en"), ("Встреча: Путин и Эрдоган.", "ru"),
                       ("التقى بوتين وأردوغان.", "ar"), ("دیدار پوتین و اردوغان.", "fa"), ("बैठक में पुतिन ने कहा।", "hi")]:
        f = F(text, lang)
        variants = {v for d in f.name_details for v in d["variants"]}
        keys.append(variants)
        assert "btn" in variants, (lang, f.name_details)
    assert "ardgn" in keys[0] & keys[1] & keys[2] & keys[3]


def test_names_strength_and_exclusions():
    f = F("Police arrested 12 protesters in Tbilisi on Monday.", "en")
    by_key = {d["key"]: d for d in f.name_details}
    assert by_key["tbls"]["strength"] == "strong"
    surfaces = {d["surface"] for d in f.name_details}
    assert "Police" not in surfaces  # concept term
    assert "Monday" not in surfaces  # weekday
    ar = F("التقى بوتين في طهران.", "ar")
    assert all(d["strength"] == "weak" for d in ar.name_details)  # caseless script -> weak only


def test_names_russian_case_endings_variant():
    f = F("Ракетный удар по Харькову и встреча с Путиным.", "ru")
    variants = {v for d in f.name_details for v in d["variants"]}
    assert "krkv" in variants and "btn" in variants


def test_concepts_in_chinese_without_spaces_both_scripts():
    s = F("警方周日逮捕了十二名抗议者。", "zh-Hans")
    t = F("警方週日逮捕了十二名抗議者。", "zh-Hant")
    assert {"police", "arrest", "protest"} <= s.concepts
    assert {"police", "arrest", "protest"} <= t.concepts


def test_prefix_terms_russian_and_arabic():
    ru = F("Полиция задержала участников протестов, сообщили выборы.", "ru")
    assert {"police", "arrest", "protest", "election"} <= ru.concepts
    assert "задержала" in " ".join(ru.concept_terms["arrest"])
    ar = F("والانتخابات الرئاسية شهدت تزويرا واعتقالات للمتظاهرين.", "ar")
    assert {"election", "president", "arrest", "protest"} <= ar.concepts


def test_negation_and_denial_flags():
    assert F("Putin did not sign the law.", "en").negated
    assert F("Путин не подписывал закон.", "ru").negated
    assert F("The ministry denied the report.", "en").negated
    assert "concept:deny" in F("The ministry denied the report.", "en").negation_cues
    assert not F("Putin signed the law.", "en").negated
    # Chinese compounds with 不 that are not negations
    assert not F("冲突不断升级，不少人受伤。", "zh-Hans").negated
    assert F("政府没有签署协议。", "zh-Hans").negated


def test_language_identified_when_not_given():
    f = F("В воскресенье в Тбилиси полиция задержала 12 участников акции протеста.")
    assert f.language == "ru"
    assert "ru" in f.lexicon_languages
    assert {"police", "arrest"} <= f.concepts


def test_empty_and_garbage_input():
    for text in ("", "   ", None, "!!! ??? ...", "😀😀😀", "#tag @user https://example.com"):
        f = extract_features(text)
        assert isinstance(f, PassageFeatures)
        assert not f.concepts
    e = extract_features("")
    r = match(e, e)
    assert r.verdict == "unrelated"
    assert 0.0 <= r.score <= 1.0
    r2 = match(extract_features("asdkjh qwe zxcv"), extract_features("ثثثث ققق"))
    assert r2.verdict == "unrelated"


def test_features_do_not_modify_text():
    t = "Путин  не\u200bподписывал закон."
    assert extract_features(t, "ru").text == t


# ---------------------------------------------------------------------------
# Matching verdicts
# ---------------------------------------------------------------------------


def test_same_claim_en_ru():
    r = match(F("Police detained 12 protesters in Tbilisi on Sunday.", "en"),
              F("В воскресенье в Тбилиси полиция задержала 12 участников акции протеста.", "ru"))
    assert r.verdict == "likely_same_claim"
    assert "tbls" in r.shared_names and "12" in r.shared_numbers
    assert {"police", "arrest", "protest"} <= set(r.shared_concepts)
    assert r.score >= 0.55
    assert r.method_version == METHOD_VERSION


def test_same_claim_en_ar():
    r = match(F("Hamas will release 33 hostages during the first phase of the ceasefire deal.", "en"),
              F("ستفرج حماس عن 33 رهينة خلال المرحلة الأولى من اتفاق وقف إطلاق النار.", "ar"))
    assert r.verdict == "likely_same_claim"
    assert "33" in r.shared_numbers


def test_same_claim_en_zh_anchored_by_numbers():
    r = match(F("Police detained 12 protesters in Tbilisi on Sunday.", "en"),
              F("警方周日在第比利斯逮捕了十二名抗议者。", "zh-Hans"))
    assert r.verdict == "likely_same_claim"
    assert r.shared_numbers == ["12"]
    assert not r.shared_names  # no pinyin: Chinese names never match Latin spellings


def test_same_claim_fa_ar():
    r = match(F("ایران اعلام کرد بیش از ۱۸۰ موشک بالستیک به سوی اسرائیل شلیک کرده است.", "fa"),
              F("أعلنت إيران إطلاق أكثر من 180 صاروخا باليستيا على إسرائيل.", "ar"))
    assert r.verdict == "likely_same_claim"
    assert "180" in r.shared_numbers
    assert "missile" in r.shared_concepts


def test_topic_only_pair_is_related_not_same():
    r = match(F("Inflation rose sharply this year.", "en"), F("Инфляция резко выросла в этом году.", "ru"))
    assert r.verdict == "related_topic"
    r2 = match(F("Turnout in the Moldova election reached 52%.", "en"),
               F("The opposition says the Moldova election was rigged.", "en"))
    assert r2.verdict == "related_topic"
    assert any("different claim predicates" in s for s in r2.signals)


def test_single_shared_place_and_concept_is_topic_level():
    r = match(F("Thousands protested in Paris against the budget.", "en"),
              F("La police a dispersé une manifestation à Paris.", "fr"))
    assert r.verdict != "likely_same_claim"


def test_conflicting_numbers_possible_contradiction():
    r = match(F("A missile strike on Kharkiv killed 12 civilians.", "en"),
              F("Ракетный удар по Харькову унес жизни 40 мирных жителей.", "ru"))
    assert r.verdict == "possible_contradiction"
    assert ("12", "40") in r.conflicting_numbers
    assert not r.negation_mismatch


def test_negation_mismatch_possible_contradiction():
    r = match(F("Putin signed the mobilization law.", "en"), F("Путин не подписывал закон о мобилизации.", "ru"))
    assert r.negation_mismatch
    assert r.verdict == "possible_contradiction"
    assert any("negation" in s for s in r.signals)


def test_different_years_block_same_claim():
    r = match(F("Police arrested 120 protesters in Tbilisi in 2019.", "en"),
              F("Police arrested 120 protesters in Tbilisi in 2024.", "en"))
    assert r.verdict != "likely_same_claim"
    assert any("years" in s for s in r.signals)


def test_translation_similarity_alone_never_yields_same_claim():
    en = F("Officials say the situation in the region remains extremely tense tonight.", "en")
    ru = F("Чиновники говорят, что ситуация в регионе остается крайне напряженной.", "ru",
           "Officials say the situation in the region remains extremely tense tonight.")
    r = match(en, ru)
    assert r.translation_similarity is not None and r.translation_similarity >= 0.9
    assert r.verdict != "likely_same_claim"
    assert any("never sufficient alone" in s for s in r.signals)
    # Without the translation the pair has no comparable signal at all.
    r0 = match(en, F("Чиновники говорят, что ситуация в регионе остается крайне напряженной.", "ru"))
    assert r0.translation_similarity is None
    assert r.score > r0.score


def test_translation_similarity_recorded_but_needs_original_anchors():
    a = F("The rial hit a record low of one million per dollar.", "en")
    b = F("دلار در بازار تهران از مرز یک میلیون ریال گذشت.", "fa",
          "The dollar crossed the one million rial mark in the Tehran market.")
    r = match(a, b)
    assert r.translation_similarity is not None
    assert r.verdict in ("related_topic", "unrelated")


class _FakeProvider:
    name = "fake-embedder"
    version = "0.1"

    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        return [[1.0, float(len(t) % 3), 0.5] for t in texts]


def test_embedding_provider_plugin_used_recorded_and_unregistered():
    a = F("Police detained 12 protesters in Tbilisi.", "en")
    b = F("Тбилисская полиция задержала 12 протестующих.", "ru")
    base = match(a, b)
    assert not any("embedding" in s for s in base.signals)
    p = _FakeProvider()
    register_embedding_provider(p)
    assert xl.get_embedding_provider() is p
    r = match(a, b)
    assert p.calls == 1
    assert any("embedding cosine" in s and "fake-embedder 0.1" in s for s in r.signals)
    assert r.verdict == base.verdict  # verdict rules unchanged by the provider
    register_embedding_provider(None)
    assert xl.get_embedding_provider() is None
    assert not any("embedding" in s for s in match(a, b).signals)


def test_embedding_provider_failure_does_not_break_matching():
    class Broken:
        name, version = "broken", "0"

        def embed(self, texts):
            raise RuntimeError("model missing")

    register_embedding_provider(Broken())
    r = match(F("Police detained 12 protesters in Tbilisi.", "en"), F("Police detained 12 protesters in Tbilisi.", "en"))
    assert any("failed" in s for s in r.signals)
    with pytest.raises(TypeError):
        register_embedding_provider(object())


def test_match_result_to_dict_is_json_serialisable():
    r = match(F("A missile strike on Kharkiv killed 12 civilians.", "en"),
              F("Ракетный удар по Харькову унес жизни 40 мирных жителей.", "ru"))
    d = r.to_dict()
    json.dumps(d, ensure_ascii=False)
    assert set(d) >= {"score", "verdict", "shared_concepts", "shared_names", "shared_numbers", "conflicting_numbers",
                      "negation_mismatch", "translation_similarity", "signals", "method_version"}
    assert isinstance(r, MatchResult)
    assert "NOT a calibrated probability" in MatchResult.__doc__


def test_determinism():
    a = ("Hamas will release 33 hostages during the first phase of the ceasefire deal.", "en")
    b = ("ستفرج حماس عن 33 رهينة خلال المرحلة الأولى من اتفاق وقف إطلاق النار.", "ar")
    r1 = match(F(*a), F(*b)).to_dict()
    r2 = match(F(*a), F(*b)).to_dict()
    assert r1 == r2
    assert F(*a).to_dict() == F(*a).to_dict()


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------


def test_cluster_links_same_claim_across_languages():
    items = [
        ("en", F("Police detained 12 protesters in Tbilisi on Sunday.", "en")),
        ("ru", F("В воскресенье в Тбилиси полиция задержала 12 участников акции протеста.", "ru")),
        ("ar", F("اعتقلت الشرطة ١٢ متظاهرا في تبليسي يوم الأحد.", "ar")),
        ("x", F("A strong earthquake struck eastern Turkey overnight.", "en")),
    ]
    clusters = cluster_passages(items)
    assert len(clusters) == 1
    c = clusters[0]
    assert c["members"] == ["en", "ru", "ar"]
    assert c["languages"] == ["en", "ru", "ar"]
    assert {"arrest", "police"} <= set(c["core_concepts"])
    assert "tbls" in c["core_names"]
    assert c["method_version"] == METHOD_VERSION
    assert len(c["pairwise"]) == 3
    assert all(p["verdict"] == "likely_same_claim" for p in c["pairwise"])


def test_cluster_never_links_via_related_topic_or_contradiction():
    items = [
        ("a", F("Turnout in the Moldova election reached 52%.", "en")),
        ("b", F("The opposition says the Moldova election was rigged.", "en")),
        ("c", F("Inflation rose sharply this year.", "en")),
        ("d", F("Инфляция резко выросла в этом году.", "ru")),
        ("e", F("A missile strike on Kharkiv killed 12 civilians.", "en")),
        ("f", F("Ракетный удар по Харькову унес жизни 40 мирных жителей.", "ru")),
    ]
    verdicts = {match(items[i][1], items[j][1]).verdict for i in range(len(items)) for j in range(i + 1, len(items))}
    assert "related_topic" in verdicts and "possible_contradiction" in verdicts
    assert cluster_passages(items) == []


def test_cluster_threshold_and_small_inputs():
    assert cluster_passages([]) == []
    assert cluster_passages([("only", F("Police detained 12 protesters.", "en"))]) == []
    items = [("en", F("Police detained 12 protesters in Tbilisi on Sunday.", "en")),
             ("ru", F("В воскресенье в Тбилиси полиция задержала 12 участников акции протеста.", "ru"))]
    assert cluster_passages(items, threshold=1.01) == []
    assert cluster_passages(items) == cluster_passages(items)


# ---------------------------------------------------------------------------
# Eval data and script
# ---------------------------------------------------------------------------


def test_eval_set_requirements():
    data = json.loads(EVAL_FILE.read_text(encoding="utf-8"))
    pairs = data["pairs"]
    assert "developer-authored" in data["provenance"]
    assert len(pairs) >= 140
    assert len({p["id"] for p in pairs}) == len(pairs)
    test_share = sum(p["split"] == "test" for p in pairs) / len(pairs)
    assert 0.4 <= test_share <= 0.6
    hard = sum("hard_negative" in p.get("tags", []) for p in pairs)
    assert hard / len(pairs) >= 0.3
    lps = {p["language_pair"] for p in pairs}
    for other in ("fr", "es", "pt", "de", "tr", "ru", "uk", "ar", "fa", "ur", "hi", "zh-Hans", "zh-Hant"):
        assert f"en-{other}" in lps
    assert {"ru-uk", "ar-fa", "zh-Hans-zh-Hant", "fr-es", "ar-ur"} <= lps
    assert any(p.get("b_translation") for p in pairs)
    assert {p["label"] for p in pairs} == {"same_claim", "related_topic", "unrelated", "contradiction"}


def _load_eval_script():
    path = ROOT / "scripts" / "eval_integrity_crosslingual.py"
    spec = importlib.util.spec_from_file_location("eval_integrity_crosslingual", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_eval_script_main_writes_results(tmp_path):
    mod = _load_eval_script()
    out = tmp_path / "res.json"
    res = mod.main(["--output", str(out), "--quiet"])
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["method_version"] == METHOD_VERSION
    for split in ("test", "dev", "all"):
        s = data["splits"][split]
        assert s["n_pairs"] > 0
        assert "same_claim_binary" in s and "false_merge_rate_hard_negatives" in s and "per_language_pair" in s
        total = sum(sum(v.values()) for k, v in s["confusion_4way"].items() if isinstance(v, dict))
        assert total == s["n_pairs"]
    assert data["limitations"]
    assert res["splits"]["test"]["n_pairs"] + res["splits"]["dev"]["n_pairs"] == res["splits"]["all"]["n_pairs"]
    assert mod.wilson(0, 0) is None
    lo, hi = mod.wilson(5, 10)
    assert lo < 0.5 < hi
