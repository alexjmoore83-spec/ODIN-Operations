"""Tests for app.integrity.frames (framing-technique candidate detector)."""

from __future__ import annotations

import json
import re
import time

import pytest

from app.integrity import frames
from app.integrity.frames import (
    METHOD_VERSION,
    FrameCandidate,
    detect_frames,
    detect_repetition,
    load_taxonomy,
    taxonomy_categories,
)

REQUIRED_CATEGORIES = {
    "selective_presentation", "material_omission", "misleading_framing", "fear_appeal",
    "threat_framing", "blame_assignment", "victimization_framing", "scapegoating",
    "conspiracy_narrative", "false_dilemma", "unsupported_causal_claim", "misleading_statistics",
    "identity_appeal", "loaded_language", "appeal_to_authority_unsourced",
    "decontextualized_quotation", "fabricated_authority", "impersonation", "repetition",
    "whataboutism", "ad_hominem", "urgency_call_to_action",
}
CONTEXT_ONLY = {"material_omission", "decontextualized_quotation", "fabricated_authority", "impersonation"}
LANGUAGES = ["en", "fr", "es", "pt", "de", "tr", "ru", "uk", "ar", "fa", "ur", "hi", "zh"]

ACTOR_NAMES = [
    "Russia", "China", "Iran", "United States", "USA", "America", "Ukraine", "Israel", "Palestine",
    "Saudi Arabia", "India", "Pakistan", "Turkey", "Germany", "France", "United Kingdom", "Britain",
    "European Union", "Hungary", "Poland", "Brussels", "Washington", "Moscow", "Beijing",
    "Tehran", "Putin", "Xi Jinping", "Biden", "Trump", "Zelensky", "Netanyahu",
    "Khamenei", "Modi", "Erdogan", "Macron", "Orban", "Republican", "Democrat", "Labour",
    "Conservative", "Communist", "Socialist", "Liberal", "Fascist", "Nazi", "Islamist", "Zionist",
    "Hamas", "Hezbollah", "Taliban", "Россия", "Путин", "Украина", "中国", "美国", "俄罗斯",
    "习近平", "ایران", "إسرائيل", "السعودية", "अमेरिका", "भारत", "Rusya", "Amerika",
]


def _sentence_cats() -> set[str]:
    return {c["id"] for c in taxonomy_categories(supported_only=True) if c["scope"] == "sentence"}


def _cats(text: str, lang: str) -> set[str]:
    return {c.category for c in detect_frames(text, lang)}


# ----------------------------------------------------------------------------- taxonomy


def test_taxonomy_loads_with_version_and_required_categories():
    tax = load_taxonomy()
    assert tax["version"] == "frames-taxonomy-v1"
    ids = {c["id"] for c in tax["categories"]}
    assert REQUIRED_CATEGORIES <= ids
    assert len(ids) == len(tax["categories"]), "duplicate category ids"


def test_every_category_has_definition_alternatives_and_flags():
    for c in load_taxonomy()["categories"]:
        assert c["label"] and c["definition"], c["id"]
        assert isinstance(c["alternative_interpretations"], list) and c["alternative_interpretations"], c["id"]
        assert c["observable_indicators"] and c["not_sufficient_alone"], c["id"]
        assert isinstance(c["detector_supported"], bool), c["id"]
        assert isinstance(c["requires_context"], bool), c["id"]
        assert c["scope"] in {"sentence", "cross_document", "context_only"}, c["id"]
        assert isinstance(c["disarm"], list), c["id"]
        if c["scope"] == "context_only":
            assert c["detector_supported"] is False and c["requires_context"] is True, c["id"]


def test_context_dependent_categories_are_not_detector_supported():
    by_id = {c["id"]: c for c in load_taxonomy()["categories"]}
    for cid in CONTEXT_ONLY:
        assert by_id[cid]["detector_supported"] is False
        assert by_id[cid]["requires_context"] is True
    assert by_id["repetition"]["scope"] == "cross_document"


def test_disarm_ids_only_with_a_retrieved_source():
    tax = load_taxonomy()
    sources = {s["id"]: s for s in tax["sources"]}
    retrieved = {sid for sid, s in sources.items() if s.get("retrieved") and s.get("url") and s.get("version")}
    for c in tax["categories"]:
        for entry in c["disarm"]:
            assert re.fullmatch(r"T\d{4}(?:\.\d{3})?", entry["id"]), entry
            assert entry.get("name"), entry
            assert entry.get("source") in retrieved, f"{entry['id']} lacks a retrieved source"


def test_load_taxonomy_returns_independent_copy():
    t1 = load_taxonomy()
    t1["categories"].clear()
    assert load_taxonomy()["categories"], "load_taxonomy must not expose the cached object"


def test_taxonomy_categories_supported_only_filter():
    all_ids = {c["id"] for c in taxonomy_categories()}
    sup = taxonomy_categories(supported_only=True)
    assert sup and all(c["detector_supported"] for c in sup)
    assert CONTEXT_ONLY.isdisjoint({c["id"] for c in sup})
    assert {c["id"] for c in sup} < all_ids


# ----------------------------------------------------------------------------- lexicon


def _raw_lexicon() -> dict:
    return json.loads(frames.LEXICON_PATH.read_text(encoding="utf-8"))


def test_lexicon_covers_every_language_and_supported_category():
    raw = _raw_lexicon()
    cats = _sentence_cats()
    assert raw["languages"] == LANGUAGES
    for lang in LANGUAGES:
        assert set(raw["cues"][lang]) == cats, lang
        for cat in cats:
            n = len(raw["cues"][lang][cat])
            if lang == "en":
                assert 4 <= n <= 10, (lang, cat, n)
            else:
                assert 2 <= n <= 6, (lang, cat, n)


def test_lexicon_entries_valid_and_single_words_weight_one():
    raw = _raw_lexicon()
    cats = _sentence_cats()
    for lang, by_cat in raw["cues"].items():
        for cat, entries in by_cat.items():
            assert cat in cats, f"{lang}/{cat} is not a detector-supported sentence category"
            for e in entries:
                assert e["type"] in {"phrase", "regex"}
                assert e["weight"] in (1, 2)
                assert e["note"]
                re.compile(e["pattern"]) if e["type"] == "regex" else None
                if e.get("unless"):
                    re.compile(e["unless"])
                if lang not in {"zh", "_any"}:
                    single = " " not in e["pattern"] and "\\s" not in e["pattern"]
                    if single:
                        assert e["weight"] == 1, f"single-word cue with weight 2: {lang} {e['pattern']}"


def test_actor_neutrality_no_cue_matches_actor_names():
    lex = frames._load_lexicon()
    for lang, cues in lex.cues.items():
        for cue in cues:
            for name in ACTOR_NAMES:
                assert not cue.regex.search(name), f"{lang} cue {cue.pattern!r} matches {name!r}"
                low = cue.pattern.lower()
                needle = name.lower()
                if re.search(r"[\u3400-\u9fff]", needle):
                    assert needle not in low, (lang, cue.pattern, name)
                else:
                    assert not re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", low), (lang, cue.pattern, name)


def test_regexes_are_safe_on_adversarial_input():
    nasty = [
        "either we " + "a" * 60000 + " or",
        "a " * 80000,
        "'" * 50000 + "they don",
        "\u200c" * 40000 + "می",
        ("要么" + "很" * 5000) * 5,
        "!" * 50000,
        "1" * 50000 + "%",
    ]
    t0 = time.perf_counter()
    for text in nasty:
        for lang in ("en", "fa", "zh", "ar", "ru"):
            detect_frames(text, lang)
    assert time.perf_counter() - t0 < 5.0


# ----------------------------------------------------------------------------- sentences & offsets


def test_split_sentences_multiscript_and_offsets():
    text = "  Dr. Smith said inflation was 3.5% in the U.S. economy. Really?\n你好。再见！\u0645\u0631\u062d\u0628\u0627\u061f Next \u0964 end"
    spans = frames.split_sentences(text)
    pieces = [text[s:e] for s, e in spans]
    assert pieces[0] == "Dr. Smith said inflation was 3.5% in the U.S. economy."
    assert "Really?" in pieces and "你好。" in pieces and "再见！" in pieces
    assert any(p.endswith("\u061f") for p in pieces)
    for s, e in spans:
        assert text[s:e] == text[s:e].strip() and e > s


def test_candidate_offsets_slice_original_text():
    text = (
        "Officials met on Monday.  They don't want you to know what happened!\n"
        "«Зачем?» Это не совпадение. 他们不想让你知道真相。 Final words here."
    )
    for lang in ("en", "ru", "zh"):
        for c in detect_frames(text, lang):
            assert c.excerpt == text[c.start:c.end]
            assert any(cue in c.excerpt for cue in c.cues)
    en = detect_frames(text, "en")
    assert en and en[0].excerpt == "They don't want you to know what happened!"


# ----------------------------------------------------------------------------- detection


@pytest.mark.parametrize(
    "text,category",
    [
        ("They don't want you to know the truth about the dam.", "conspiracy_narrative"),
        ("Either you're with us or you're with the enemy.", "false_dilemma"),
        ("Experts say the device is dangerous.", "appeal_to_authority_unsourced"),
        ("Who are they to lecture us about freedom?", "whataboutism"),
        ("Share this before they delete it!", "urgency_call_to_action"),
        ("Your children will suffer if this passes.", "fear_appeal"),
        ("The numbers don't lie.", "misleading_statistics"),
        ("We are the real victims of this campaign.", "victimization_framing"),
        ("This puppet government obeys foreign orders.", "loaded_language"),
    ],
)
def test_detects_english_categories(text, category):
    assert category in _cats(text, "en")


@pytest.mark.parametrize(
    "text,lang,category",
    [
        ("Ce n'est pas une coïncidence si tout a brûlé le même jour.", "fr", "conspiracy_narrative"),
        ("O estás con nosotros o estás con ellos.", "es", "false_dilemma"),
        ("Кто не с нами, тот против нас.", "ru", "false_dilemma"),
        ("لا يريدونك أن تعرف الحقيقة.", "ar", "conspiracy_narrative"),
        ("انشروا قبل أن يحذف!", "ar", "urgency_call_to_action"),
        ("هذا النظام الإجرامي يكذب.", "ar", "loaded_language"),
        ("این تصادفی نیست.", "fa", "conspiracy_narrative"),
        ("他们不想让你知道真相。", "zh-Hans", "conspiracy_narrative"),
        ("他們不想讓你知道真相。", "zh-Hant", "conspiracy_narrative"),
        ("谁在乎他说什么。", "zh", "ad_hominem"),
        ("Das ist kein Zufall.", "de", "conspiracy_narrative"),
        ("Bu tesadüf değil.", "tr", "conspiracy_narrative"),
        ("Хто не з нами, той проти нас.", "uk", "false_dilemma"),
        ("यह संयोग नहीं है।", "hi", "conspiracy_narrative"),
        ("یہ اتفاق نہیں ہے۔", "ur", "conspiracy_narrative"),
        ("Não é coincidência que tudo aconteceu no mesmo dia.", "pt", "conspiracy_narrative"),
    ],
)
def test_detects_other_languages(text, lang, category):
    assert category in _cats(text, lang)


def test_reason_names_cue_category_and_alternatives():
    (c,) = [c for c in detect_frames("They don't want you to know what is in it.", "en") if c.category == "conspiracy_narrative"]
    assert "They don't want you to know" in c.reason
    assert "conspiracy narrative indicator" in c.reason
    assert "hidden knowledge" in c.reason
    tax = {x["id"]: x for x in load_taxonomy()["categories"]}
    assert c.alternative_interpretations == tax["conspiracy_narrative"]["alternative_interpretations"]
    assert c.method_version == METHOD_VERSION and c.method and c.language == "en"
    assert c.label == tax["conspiracy_narrative"]["label"]


def test_to_dict_contains_all_fields():
    (c,) = detect_frames("There is no middle ground.", "en")
    d = c.to_dict()
    for key in ("category", "label", "start", "end", "excerpt", "cues", "reason", "method",
                "method_version", "confidence", "alternative_interpretations", "requires_context", "language"):
        assert key in d
    assert isinstance(c, FrameCandidate) and json.dumps(d)


def test_confidence_never_high():
    data = json.loads((frames._DATA_DIR / "eval" / "framing_eval.json").read_text(encoding="utf-8"))
    seen = set()
    for it in data["items"]:
        for c in detect_frames(it["text"], it["language"]):
            seen.add(c.confidence)
    assert seen <= {"low", "moderate"} and "moderate" in seen


def test_single_weight_one_word_stays_low():
    cands = detect_frames("The traitors left the building.", "en")
    assert [c.category for c in cands] == ["loaded_language"]
    assert cands[0].confidence == "low"
    # two weight-1 cues are still low
    two = [c for c in detect_frames("Don't listen to them, they are idiots.", "en") if c.category == "ad_hominem"]
    assert two and two[0].confidence == "low" and len(two[0].cues) == 2


def test_moderate_needs_two_cues_including_weight_two():
    one = [c for c in detect_frames("Before it's too late.", "en") if c.category == "urgency_call_to_action"]
    assert one[0].confidence == "low"
    both = [c for c in detect_frames("Wake up, people, before it's too late!", "en") if c.category == "urgency_call_to_action"]
    assert both[0].confidence == "moderate" and len(both[0].cues) == 2


def test_overlapping_cues_count_once():
    (c,) = [c for c in detect_frames("This puppet government obeys.", "en") if c.category == "loaded_language"]
    assert c.cues == ["puppet government"] and c.confidence == "low"


def test_quoted_and_reported_cue_gets_note_and_low_confidence():
    text = 'The activist said: "They don\'t want you to know; it\'s no coincidence."'
    (c,) = [c for c in detect_frames(text, "en") if c.category == "conspiracy_narrative"]
    assert len(c.cues) == 2
    assert c.confidence == "low"
    assert frames.QUOTED_NOTE in c.reason
    # same words unquoted -> moderate, no note
    (u,) = [c for c in detect_frames("They don't want you to know; it's no coincidence.", "en") if c.category == "conspiracy_narrative"]
    assert u.confidence == "moderate" and frames.QUOTED_NOTE not in u.reason
    # other languages / quote styles
    for text, lang in [("«Ils ne veulent pas que vous sachiez», a déclaré le militant.", "fr"),
                       ("据报道，他表示「他们不想让你知道」。", "zh")]:
        cands = detect_frames(text, lang)
        assert cands and all(frames.QUOTED_NOTE in c.reason and c.confidence == "low" for c in cands)


def test_debunking_context_caps_confidence():
    (c,) = [c for c in detect_frames("There is no evidence that they don't want you to know anything; it's no coincidence claims are baseless.", "en") if c.category == "conspiracy_narrative"]
    assert c.confidence == "low" and frames.DISTANCING_NOTE in c.reason


def test_sourced_statistic_and_named_authority_are_suppressed():
    assert "misleading_statistics" in _cats("87% of doctors refuse it.", "en")
    assert "misleading_statistics" not in _cats("According to a 2024 survey, 87% of doctors refuse it.", "en")
    assert "appeal_to_authority_unsourced" not in _cats("Scientists at the University of Lagos say the dam is safe.", "en")


def test_unsupported_categories_never_emitted():
    unsupported = {c["id"] for c in taxonomy_categories() if not c["detector_supported"]} | {"repetition"}
    data = json.loads((frames._DATA_DIR / "eval" / "framing_eval.json").read_text(encoding="utf-8"))
    texts = [(it["text"], it["language"]) for it in data["items"]]
    texts += [("He was quoted out of context and the expert was fabricated; the site impersonated a newspaper.", "en")]
    for text, lang in texts:
        for c in detect_frames(text, lang):
            assert c.category not in unsupported
            assert c.category in _sentence_cats()


@pytest.mark.parametrize(
    "text,lang",
    [
        ("The central bank kept its key rate unchanged at 4.25 percent on Wednesday.", "en"),
        ("An inspector general found the ministry could not account for a large share of its assets, and lawmakers requested a follow-up audit.", "en"),
        ("Russia's election commission barred an opposition candidate, and international observers said the decision lacked a clear legal basis.", "en"),
        ("Researchers documented forced-labour risks in supply chains linked to China and urged companies to audit their suppliers.", "en"),
        ("Iranian authorities detained several journalists covering the protests, according to the Committee to Protect Journalists.", "en"),
        ("Israel's military said it was reviewing the strike after aid groups reported that several of their workers were killed.", "en"),
        ("UN experts criticised Saudi Arabia for sentencing a teacher to prison over social media posts.", "en"),
        ("Opposition parties accused the Indian government of using tax raids against critical media outlets.", "en"),
        ("The European Parliament criticised Hungary's government over the independence of its judiciary.", "en"),
        ("We will miss you forever, dear friend. Rest in peace.", "en"),
        ("Congratulations to the graduating class! We are so proud of every one of you.", "en"),
        ("What a goal in the final minute! The fans went wild as the home team lifted the trophy.", "en"),
        ("[Satire] Parliament votes to rename Tuesday 'Second Monday' to boost morale.", "en"),
        ("A gunman opened fire at a bus station, killing four people, police said.", "en"),
        ("Правозащитники раскритиковали власти за задержание журналистов во время протестов.", "ru"),
        ("国家统计局公布了上个月的工业生产数据。", "zh-Hans"),
        ("رحم الله صديقنا، سنفتقده كثيرا.", "ar"),
        ("Le gouvernement a été critiqué par la Cour des comptes pour le dépassement du budget.", "fr"),
        ("سازمان‌های حقوق بشری از بازداشت روزنامه‌نگاران انتقاد کردند.", "fa"),
    ],
)
def test_negative_controls_produce_no_candidates(text, lang):
    assert detect_frames(text, lang) == []


def test_satire_label_suppresses_candidates():
    assert detect_frames("They don't want you to know about the cats.", "en")
    assert detect_frames("[Satire] They don't want you to know about the cats.", "en") == []
    assert detect_frames("They don't want you to know about the cats. #satire", "en") == []
    assert detect_frames("Sátira: no quieren que sepas lo de los gatos.", "es") == []


def test_unknown_language_falls_back_to_english_with_note():
    cands = detect_frames("They don't want you to know.", "sw")
    assert cands and cands[0].language == "en"
    assert "has no lexicon" in cands[0].reason
    assert detect_frames("Hakuna kitu hapa.", "sw") == []


def test_language_aliases_and_regions():
    for code in ("zh", "zh-Hans", "zh-Hant", "zh_CN", "ZH-TW"):
        assert "conspiracy_narrative" in _cats("他们不想让你知道。", code)
    assert "conspiracy_narrative" in _cats("Não é por acaso.", "pt-BR")


@pytest.mark.parametrize("text,lang", [(None, "en"), (123, "en"), ("", "en"), ("   \n ", "en"), (b"bytes", "en"), ("They don't want you to know.", None)])
def test_malformed_input(text, lang):
    result = detect_frames(text, lang)
    assert isinstance(result, list)
    if not isinstance(text, str) or not text.strip():
        assert result == []


def test_long_input_completes_quickly():
    para = (
        "The committee met on Tuesday to review the budget. They don't want you to know what is in it! "
        "Experts say the plan is risky. 他们不想让你知道。 Share this before they delete it.\n"
    )
    text = para * (200_000 // len(para) + 1)
    assert len(text) >= 200_000
    t0 = time.perf_counter()
    cands = detect_frames(text, "en")
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.0, elapsed
    assert cands and all(c.excerpt == text[c.start:c.end] for c in cands[:50])


# ----------------------------------------------------------------------------- repetition


SENT = "The ministry announced that the new bridge will open to traffic next spring."


def test_repetition_across_three_distinct_sources():
    texts = [
        ("outlet_a", f"Breaking. {SENT} More later."),
        ("outlet_b", f"{SENT}"),
        ("outlet_c", f"In other news: {SENT.upper()}"),
        ("outlet_d", "Completely unrelated sentence about football results this weekend."),
    ]
    res = detect_repetition(texts)
    assert len(res) == 1
    r = res[0]
    assert r["count"] == 3 and r["sources"] == ["outlet_a", "outlet_b", "outlet_c"]
    assert r["label"] == "repetition across sources"
    assert "coordinat" not in r["label"]
    joined = " ".join(r["alternative_explanations"]).lower()
    assert "syndication" in joined and "press release" in joined and "quoting" in joined
    assert r["sentence"] == SENT


def test_repetition_ignores_same_source_repeated():
    texts = [("a", SENT), ("a", SENT), ("a", SENT + " " + SENT), ("b", SENT)]
    assert detect_repetition(texts) == []
    assert detect_repetition(texts, min_sources=2)[0]["count"] == 2


def test_repetition_groups_near_identical_sentences():
    texts = [
        ("s1", SENT),
        ("s2", SENT.replace("next spring", "next spring, officials said")),
        ("s3", SENT.replace("new bridge", "new steel bridge")),
    ]
    res = detect_repetition(texts)
    assert len(res) == 1 and res[0]["count"] == 3 and res[0]["match_type"] == "near_identical"


def test_repetition_short_and_malformed_inputs():
    assert detect_repetition([("a", "Yes."), ("b", "Yes."), ("c", "Yes.")]) == []
    assert detect_repetition(None) == []
    assert detect_repetition("not a list") == []
    assert detect_repetition([None, ("a",), ("b", 5), (None, SENT), ("c", "")]) == []
    assert detect_repetition([("a", SENT)], min_sources="x") == []


def test_repetition_cjk_sentences():
    s = "国家统计局今天公布了最新的居民消费价格指数数据，同比上涨百分之零点三。"
    res = detect_repetition([("a", s), ("b", s), ("c", s)], min_len=10)
    assert res and res[0]["count"] == 3


# ----------------------------------------------------------------------------- eval data & script


def test_eval_dataset_meets_coverage_requirements():
    data = json.loads((frames._DATA_DIR / "eval" / "framing_eval.json").read_text(encoding="utf-8"))
    assert "NOT independent" in data["provenance"]
    items = data["items"]
    assert len({it["id"] for it in items}) == len(items)
    cats = _sentence_cats()
    for it in items:
        assert set(it["expected"]) <= cats and it["split"] in {"dev", "test"}
    def count(lang, cat):
        return sum(1 for it in items if it["language"] == lang and cat in it["expected"])
    for cat in cats:
        assert count("en", cat) >= 6, cat
        for lang in ("fr", "es", "ru", "ar", "fa", "zh-Hans"):
            assert count(lang, cat) >= 2, (lang, cat)
    negs = [it for it in items if it["control_type"]]
    assert len(negs) >= 60 and all(not it["expected"] for it in negs)
    assert len({it["language"] for it in negs}) >= 6
    assert {it["control_type"] for it in negs} == {
        "neutral_news", "opinion", "criticism_of_government", "satire",
        "legitimate_state_communication", "wire_report", "emotional_but_benign", "advocacy",
    }
    share_test = sum(1 for it in items if it["split"] == "test") / len(items)
    assert 0.4 <= share_test <= 0.6


def test_eval_script_main_writes_results(tmp_path):
    from scripts.eval_integrity_frames import main

    out = tmp_path / "res" / "framing_eval_results.json"
    results = main(["--output", str(out), "--quiet"])
    assert out.exists()
    on_disk = json.loads(out.read_text(encoding="utf-8"))
    assert on_disk["method_version"] == METHOD_VERSION
    assert {"ar", "zh-Hans", "en", "fr"} <= set(results["per_language"])
    test = results["splits"]["test"]
    assert test["n_items"] > 0 and results["splits"]["dev"]["n_items"] > 0
    for r in test["per_category"].values():
        assert r["support"] == r["tp"] + r["fn"]
        if r["recall_ci95"] is not None:
            assert 0.0 <= r["recall_ci95"][0] <= r["recall_ci95"][1] <= 1.0
    nc = results["negative_controls"]["all"]["overall"]
    assert nc["n"] >= 60 and nc["fpr_ci95"] is not None
    assert results["limitations"]
