"""Multilingual tokenization of the coordination detector (fix of 2026-10-12, docs/COORDINATION_DETECTOR_DESIGN.md).

All inputs are hand-written synthetic posts. Expectations follow from the design of the fix (normalised matching
keys, character bigrams for Han/Kana/Thai, script-aware floor) and, for the English example, from running the
pre-fix module on the same input. Nothing here is derived from the analytical held-out split.
"""

import random
from datetime import datetime, timedelta, timezone

import pytest

from app.network.coordination import (
    MIN_SUBSTANTIVE_CHARS,
    MIN_SUBSTANTIVE_CHARS_HAN_KANA,
    _is_substantive,
    _match_key,
    _tokens,
    calculate_jaccard_similarity,
    detect_coordination_patterns,
)

T0 = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)


def doc(i, author, text, seconds, source_type=None):
    d = {"id": i, "author": author, "text": text, "published_at": T0 + timedelta(seconds=seconds)}
    if source_type is not None:
        d["source_type"] = source_type
    return d


def near_pairs(res):
    return {frozenset((p["id_a"], p["id_b"])) for p in res["near_identical_pairs"]}


ZH_BASE = "市政府今天宣布，地铁三号线将从下周一开始停运两周，请市民提前安排出行路线。"


# --- Chinese ---------------------------------------------------------------------------------------------------

def test_chinese_text_is_tokenised_into_character_bigrams_not_one_token():
    toks = _tokens(ZH_BASE)
    assert "地铁" in toks and "铁三" in toks and "三号" in toks
    assert not any(p in t for t in toks for p in "，。")  # punctuation never forms or joins a token
    assert len(toks) > 20  # legacy whitespace tokenisation produced a single token for this sentence


def test_chinese_one_character_change_is_caught_as_near_identical():
    edited = ZH_BASE.replace("三号线", "四号线")
    assert calculate_jaccard_similarity(ZH_BASE, edited) >= 0.80
    res = detect_coordination_patterns([doc(1, "a", ZH_BASE, 0), doc(2, "b", edited, 60)])
    assert frozenset((1, 2)) in near_pairs(res)
    assert set(res["participating_accounts"]) == {"a", "b"}


def test_chinese_punctuation_change_is_caught_as_near_identical():
    repunct = "市政府今天宣布：地铁三号线将从下周一开始停运两周！请市民提前安排出行路线..."
    assert calculate_jaccard_similarity(ZH_BASE, repunct) == 1.0
    res = detect_coordination_patterns([doc(1, "a", ZH_BASE, 0), doc(2, "b", repunct, 60)])
    assert frozenset((1, 2)) in near_pairs(res)


def test_simplified_and_traditional_variants_match():
    # Every Traditional character here is in the normaliser's Traditional->Simplified table.
    simp = "国际机场将从明天开始实行新的安全措施，请旅客提前两个小时到达。"
    trad = "國際機場將從明天開始實行新的安全措施，請旅客提前兩個小時到達。"
    assert simp != trad and _match_key(simp) == _match_key(trad)
    res = detect_coordination_patterns([doc(1, "a", simp, 0), doc(2, "b", trad, 60)])
    assert frozenset((1, 2)) in near_pairs(res)
    assert res["raw_counts"]["identical_text_clusters"] == 1


def test_unrelated_chinese_posts_are_not_flagged():
    other = "昨晚的足球比赛非常精彩，主队在最后一分钟进球获胜，球迷们都很激动。"
    third = "推荐一家新开的火锅店，味道很正宗，价格也不贵，周末人很多。"
    assert calculate_jaccard_similarity(ZH_BASE, other) < 0.2
    res = detect_coordination_patterns([doc(1, "a", ZH_BASE, 0), doc(2, "b", other, 30), doc(3, "c", third, 60)])
    assert res["participating_accounts"] == []
    assert res["near_identical_pairs"] == [] and res["raw_counts"]["identical_text_clusters"] == 0


def test_short_chinese_spam_respects_the_han_floor():
    spam = "好的好的！！"  # 4 Han characters
    res = detect_coordination_patterns([doc(1, "a", spam, 0), doc(2, "b", spam, 5), doc(3, "c", spam, 10)])
    assert res["participating_accounts"] == []
    seven, eight = "地铁明天全线停", "地铁明天全线停运"
    assert not _is_substantive(_match_key(seven))
    assert _is_substantive(_match_key(eight)) and MIN_SUBSTANTIVE_CHARS_HAN_KANA == 8
    res8 = detect_coordination_patterns([doc(1, "a", eight, 0), doc(2, "b", eight, 5)])
    assert res8["raw_counts"]["identical_text_clusters"] == 1  # an 8-character Chinese sentence is substantive


def test_mixed_chinese_and_latin_text_keeps_latin_words():
    toks = _tokens("苹果公司发布了新款iPhone手机，售价5999元。")
    assert {"iphone", "5999", "苹果", "手机"} <= toks


# --- Arabic script ---------------------------------------------------------------------------------------------

def test_arabic_diacritics_and_alef_variants_cluster_as_identical_text():
    plain = "قال الرئيس ان الاجراءات الجديدة ستبدا غدا في جميع المدن الكبرى"
    marked = "قالَ الرئيسُ إنَّ الإجراءاتِ الجديدةَ ستبدأُ غداً في جميعِ المدنِ الكبرى"
    tatweel = "قال الرئيـــس إن الإجراءات الجديدة ستبدأ غدا في جميع المدن الكبرى"
    res = detect_coordination_patterns([doc(1, "a", plain, 0), doc(2, "b", marked, 600), doc(3, "c", tatweel, 1200)])
    assert res["raw_counts"]["identical_text_clusters"] == 1
    assert set(res["participating_accounts"]) == {"a", "b", "c"}


def test_persian_yeh_and_kaf_variants_cluster_as_identical_text():
    persian = "دولت ایران امروز اعلام کرد که قیمت بنزین از فردا افزایش می\u200cیابد"
    arabic_letters = "دولت ايران امروز اعلام كرد كه قيمت بنزين از فردا افزايش مي\u200cيابد"
    res = detect_coordination_patterns([doc(1, "a", persian, 0), doc(2, "b", arabic_letters, 900)])
    assert res["raw_counts"]["identical_text_clusters"] == 1
    assert set(res["participating_accounts"]) == {"a", "b"}


def test_arabic_script_key_does_not_depend_on_the_language_decision():
    text = "حکومت کراچی میں پانی کی قلت کی اصل وجہ چھپا رہی ہے"
    keys = {_match_key(text, lang) for lang in ("ar", "fa", "ur", None)}
    assert len(keys) == 1


# --- Behaviour that must not change ----------------------------------------------------------------------------

def test_english_behaviour_is_unchanged_on_a_fixed_example():
    """Expected values were produced by running the PRE-FIX module on exactly this input."""
    t = "Residents report that the northern water plant was shut down overnight without any public notice #water https://example.org/a"
    docs = [
        doc(1, "alpha", t, 0), doc(2, "bravo", t, 40), doc(3, "charlie", t.replace("overnight", "last night"), 90),
        doc(4, "delta", "Completely unrelated post about gardening tips for tomato plants in spring", 150),
        doc(5, "echo", "ok thanks bye", 160), doc(6, "foxtrot", "ok thanks bye", 161),
        doc(7, "golf", t, 3 * 86400), {"id": 8, "author": "hotel", "text": t, "published_at": None},
    ]
    res = detect_coordination_patterns(docs)
    assert res["overall_status"] == "Coordination indicators detected" and res["confidence"] == "Moderate"
    assert res["indicator_ratings"] == {"text_similarity": "HIGH", "temporal_synchronization": "HIGH",
                                        "shared_urls": "MEDIUM", "common_hashtags": "MEDIUM"}
    assert res["raw_counts"] == {"identical_text_clusters": 1, "near_identical_events": 3, "synchronized_pairs": 3,
                                 "shared_target_urls": 1, "shared_hashtags": 1}
    assert sorted(res["participating_accounts"]) == ["alpha", "bravo", "charlie"]
    assert res["records_without_valid_timestamp"] == 1
    assert calculate_jaccard_similarity(t, t.replace("overnight", "last night")) == pytest.approx(16 / 19)


def test_jaccard_keeps_its_positional_signature_and_accepts_languages():
    assert calculate_jaccard_similarity("", "anything at all") == 0.0
    a = "The council approved the new budget for road repairs this morning"
    assert calculate_jaccard_similarity(a, a) == 1.0
    assert calculate_jaccard_similarity(a, a, "en", "en") == 1.0
    assert calculate_jaccard_similarity(text1=a, text2=a, language1="en", language2=None) == 1.0


def test_latin_floor_is_twenty_characters():
    assert MIN_SUBSTANTIVE_CHARS == 20
    assert not _is_substantive(_match_key("a" * 19))
    assert _is_substantive(_match_key("a" * 20))


def test_syndication_exemption_still_applies_to_declared_news_sources_in_arabic_and_chinese():
    ar = "وزارة الصحة تبدأ حملة التطعيم الجديدة للأطفال في جميع المحافظات الأسبوع المقبل"
    ar_marked = "وزارةُ الصحةِ تبدأُ حملةَ التطعيمِ الجديدةِ للأطفالِ في جميعِ المحافظاتِ الأسبوعَ المقبلَ"
    # Traditional characters chosen from the normaliser's table (coverage limits are measured by the eval script).
    zh = "国际机场将从明天开始实行新的安全措施，请旅客提前两个小时到达。"
    zh_trad = "國際機場將從明天開始實行新的安全措施，請旅客提前兩個小時到達。"
    for a, b in ((ar, ar_marked), (zh, zh_trad)):
        declared = detect_coordination_patterns([doc(1, "outlet_a", a, 0, "news"), doc(2, "outlet_b", b, 60, "wire_report")])
        assert declared["participating_accounts"] == []
        assert declared["exclusions"]["syndication_near_identical_pairs"] + len(declared["syndication_groups"]) >= 1
        undeclared = detect_coordination_patterns([doc(1, "outlet_a", a, 0), doc(2, "outlet_b", b, 60)])
        assert set(undeclared["participating_accounts"]) == {"outlet_a", "outlet_b"}


def test_result_reports_original_text_and_ids_not_normalised_text():
    marked = "قالَ الرئيسُ إنَّ الإجراءاتِ الجديدةَ ستبدأُ غداً في جميعِ المدنِ"
    plain = "قال الرئيس ان الاجراءات الجديدة ستبدا غدا في جميع المدن"
    res = detect_coordination_patterns([doc("post-A", "a", marked, 0), doc("post-B", "b", plain, 60)])
    (cluster,) = res["identical_text_cluster_records"]
    by_id = {m["id"]: m["text_sample"] for m in cluster}
    assert by_id == {"post-A": marked, "post-B": plain}
    assert any(s["text_sample"] in (marked, plain) for s in res["sample_coordination_events"])
    assert {p["id_a"] for p in res["near_identical_pairs"]} | {p["id_b"] for p in res["near_identical_pairs"]} == {"post-A", "post-B"}


def test_detector_is_deterministic_under_repetition_and_input_order():
    docs = [
        doc(1, "a", ZH_BASE, 0), doc(2, "b", ZH_BASE.replace("三号线", "四号线"), 30),
        doc(3, "c", "قالَ الرئيسُ إنَّ الإجراءاتِ الجديدةَ ستبدأُ غداً", 45),
        doc(4, "d", "قال الرئيس ان الاجراءات الجديدة ستبدا غدا", 70),
        doc(5, "e", "Officials are hiding the truth about the bridge collapse, share now", 80),
        doc(6, "f", "officials are hiding the truth about the bridge collapse, share now", 95),
    ]

    def summary(res):
        return (sorted(res["participating_accounts"]), res["raw_counts"], res["indicator_ratings"],
                sorted(tuple(sorted(map(str, p))) for p in near_pairs(res)),
                sorted(sorted(str(m["id"]) for m in cl) for cl in res["identical_text_cluster_records"]))

    first = summary(detect_coordination_patterns(docs))
    assert summary(detect_coordination_patterns(docs)) == first
    shuffled = docs[:]
    random.Random(7).shuffle(shuffled)
    assert summary(detect_coordination_patterns(shuffled)) == first
