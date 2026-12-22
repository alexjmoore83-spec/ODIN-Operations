"""
Characterization tests for ``app.network.coordination.detect_coordination_patterns`` (P1-1).

PURPOSE
  Pin down what the detector does TODAY on small, hand-constructed synthetic inputs, so that the
  planned redesign (docs/COORDINATION_DETECTOR_DESIGN.md) has an explicit, executable target.

HOW TO READ THIS FILE
  * Plain tests record behaviour that is either correct or that the design deliberately keeps.
  * ``@pytest.mark.xfail(strict=True, ...)`` marks a test that states the DESIRED behaviour and
    currently FAILS because of a known defect. ``strict=True`` means that when the defect is fixed the
    test XPASSes and the suite fails until the marker is removed, so the marker cannot silently rot.
  * Tests whose names start with ``test_current_`` pin present behaviour that is questionable but whose
    desired behaviour is an OWNER decision (product semantics). They are not endorsements.

NO GROUND TRUTH IS INVENTED HERE
  Every document below is synthetic and every expectation follows from the module's own documentation
  ("Ignore trivial greetings", "unparseable timestamps become NaT"), from the design principle that
  byte-identical wire copies are syndication rather than coordination
  (app/nlp/syndication.py: "counts as 1 single origin narrative, NOT independent corroboration"), or from
  plain arithmetic on the detector's own constants (1,500 record scan cap, 50 neighbour cap, 300 s window).
  None of these inputs are tuning targets and none were derived from the held-out synthetic corpus.
"""

from __future__ import annotations

import warnings
from datetime import datetime, timedelta, timezone

import pytest

from app.network.coordination import detect_coordination_patterns
from app.nlp.syndication import SyndicationCategory, analyze_cross_source_syndication

warnings.filterwarnings("ignore", category=UserWarning)

REF = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)

WIRE_TEXT = (
    "Prime Minister announces new energy agreement with neighbouring states after overnight talks in the capital"
)
WIRE_TEXT_EDITED = WIRE_TEXT.replace("announces", "announced")
SUSPICIOUS_TEXT = (
    "BREAKING: grid operator hid the outage cause, share before they delete this #gridcover https://example.org/leak"
)


def doc(i, author, text, offset_s, **extra):
    """One synthetic record; ``offset_s=None`` yields a record with no timestamp."""
    published = REF + timedelta(seconds=offset_s) if offset_s is not None else None
    return {"id": i, "author": author, "text": text, "published_at": published, **extra}


def noise(n, start_offset_s=0, step_s=1.0, prefix="unrelated"):
    """Records that are textually distinct from each other and from the probe texts."""
    return [
        doc(
            10_000 + k,
            f"{prefix}_{k}",
            f"{prefix} message number {k} about topic {k * 7} with distinct wording {k * 13} and more",
            start_offset_s + k * step_s,
        )
        for k in range(n)
    ]


def flagged(result):
    return set(result.get("participating_accounts", []))


def text_rating(result):
    return result.get("indicator_ratings", {}).get("text_similarity")


# --------------------------------------------------------------------------------------------------
# 1. Legitimate syndicated articles
# --------------------------------------------------------------------------------------------------

def test_syndication_module_classifies_wire_copies_as_cross_source_syndication():
    """Building block for the redesign: the project already has a syndication classifier."""
    records = [
        {"text": WIRE_TEXT, "source_name": "Reuters"},
        {"text": WIRE_TEXT, "source_name": "Daily Mail"},
        {"text": WIRE_TEXT, "source_name": "Local Gazette"},
    ]
    res = analyze_cross_source_syndication(records)
    categories = {c["category"] for c in res["clusters"]}
    assert categories == {SyndicationCategory.EXACT_CROSS_SOURCE_SYNDICATION.value}


def test_current_wire_copies_inside_window_are_flagged_as_coordination():
    """Pins present behaviour: identical text from 2 outlets 60 s apart is rated HIGH text + MEDIUM sync."""
    res = detect_coordination_patterns([doc(1, "AP", WIRE_TEXT, 0), doc(2, "Outlet B", WIRE_TEXT, 60)])
    assert text_rating(res) == "HIGH"
    assert res["indicator_ratings"]["temporal_synchronization"] == "MEDIUM"
    assert flagged(res) == {"ap", "outlet b"}


@pytest.mark.xfail(
    strict=True,
    reason="REMAINING LIMITATION: records with NO declared source_type keep the previous behaviour (owner Q4), so "
    "outlets that are close in time are still flagged. Declaring source_type='news' resolves it (see the "
    "test_declared_news_* tests); the detector cannot infer a news outlet from an account name.",
)
def test_wire_syndication_without_source_type_within_an_hour_is_not_flagged_as_coordination():
    docs = [doc(1, "Reuters", WIRE_TEXT, 0), doc(2, "Daily Mail", WIRE_TEXT, 600), doc(3, "Local Gazette", WIRE_TEXT, 1200)]
    res = detect_coordination_patterns(docs)
    assert flagged(res) == set()
    assert text_rating(res) != "HIGH"


# --------------------------------------------------------------------------------------------------
# 2. Near-identical articles, with and without a shared source
# --------------------------------------------------------------------------------------------------

def test_near_identical_text_from_two_outlets_inside_window_is_indicator():
    res = detect_coordination_patterns([doc(1, "AP", WIRE_TEXT, 0), doc(2, "Outlet B", WIRE_TEXT_EDITED, 60)])
    assert res["raw_counts"]["near_identical_events"] == 1
    assert flagged(res) == {"ap", "outlet b"}


def test_near_identical_text_outside_window_is_not_flagged():
    res = detect_coordination_patterns([doc(1, "AP", WIRE_TEXT, 0), doc(2, "Outlet B", WIRE_TEXT_EDITED, 3600)])
    assert flagged(res) == set()
    assert res["overall_status"].startswith("Evidence is insufficient")


def test_same_author_near_identical_republication_is_not_flagged():
    """A single account/source re-posting itself is not multi-account coordination."""
    res = detect_coordination_patterns([doc(1, "AP", WIRE_TEXT, 0), doc(2, "AP", WIRE_TEXT_EDITED, 60)])
    assert flagged(res) == set()
    assert res["raw_counts"]["near_identical_events"] == 0


def test_same_author_identical_republication_is_not_flagged():
    res = detect_coordination_patterns([doc(1, "AP", WIRE_TEXT, 0), doc(2, "AP", WIRE_TEXT, 10)])
    assert flagged(res) == set()
    assert res["raw_counts"]["identical_text_clusters"] == 0


def test_handle_case_and_at_sign_variants_count_as_the_same_account():
    docs = [doc(1, "@Acct_X", SUSPICIOUS_TEXT, 0), doc(2, "acct_x", SUSPICIOUS_TEXT, 5)]
    res = detect_coordination_patterns(docs)
    assert flagged(res) == set()


# --------------------------------------------------------------------------------------------------
# 3. Repeated content outside a defensible time window
# --------------------------------------------------------------------------------------------------

def test_identical_text_thirty_days_apart_is_not_flagged():
    """
    CHANGED under owner delegation (Q2, provisional): identical text now counts only inside EXACT_WINDOW_SECONDS
    (1 h). The value is a starting hypothesis, NOT a validated threshold.
    """
    res = detect_coordination_patterns([doc(1, "acct_a", WIRE_TEXT, 0), doc(2, "acct_b", WIRE_TEXT, 30 * 86400)])
    assert flagged(res) == set()
    assert text_rating(res) != "HIGH"


def test_wire_copies_hours_apart_are_no_longer_one_cluster_even_without_source_type():
    """With the 1 h window, copies spaced more than an hour apart are not linked (each gap > window)."""
    docs = [doc(1, "Reuters", WIRE_TEXT, 0), doc(2, "Daily Mail", WIRE_TEXT, 7200), doc(3, "Local Gazette", WIRE_TEXT, 14400)]
    res = detect_coordination_patterns(docs)
    assert flagged(res) == set()
    assert res["exclusions"]["identical_text_outside_window"] == 1


def test_current_identical_text_thirty_days_apart_has_no_synchronization_signal():
    """Even today, the TEMPORAL indicator is correctly LOW for a 30-day gap; only the text indicator misfires."""
    res = detect_coordination_patterns([doc(1, "acct_a", WIRE_TEXT, 0), doc(2, "acct_b", WIRE_TEXT, 30 * 86400)])
    assert res["indicator_ratings"]["temporal_synchronization"] == "LOW"
    assert res["raw_counts"]["synchronized_pairs"] == 0


# --------------------------------------------------------------------------------------------------
# 4. Genuinely suspicious coordinated patterns (synthetic)
# --------------------------------------------------------------------------------------------------

def test_burst_of_identical_posts_from_five_accounts_is_detected():
    res = detect_coordination_patterns([doc(i, f"acct_{i}", SUSPICIOUS_TEXT, i * 10) for i in range(5)])
    assert res["overall_status"] == "Coordination indicators detected"
    assert res["indicator_ratings"]["text_similarity"] == "HIGH"
    assert res["indicator_ratings"]["temporal_synchronization"] == "HIGH"
    assert flagged(res) == {f"acct_{i}" for i in range(5)}
    assert res["human_review_required"] is True


def test_burst_with_light_per_account_edits_is_still_detected():
    edits = ["now", "pls rt", "!!", "wow", "omg"]
    docs = [doc(i, f"acct_{i}", f"{SUSPICIOUS_TEXT} {w}", i * 10) for i, w in enumerate(edits)]
    res = detect_coordination_patterns(docs)
    assert res["overall_status"] == "Coordination indicators detected"
    assert res["raw_counts"]["identical_text_clusters"] == 0  # edits defeat the exact path
    assert res["raw_counts"]["near_identical_events"] > 0  # the near-identical path catches them
    assert flagged(res) == {f"acct_{i}" for i in range(5)}


def test_burst_is_reported_with_human_review_and_limitations_disclosure():
    res = detect_coordination_patterns([doc(i, f"acct_{i}", SUSPICIOUS_TEXT, i * 10) for i in range(3)])
    assert res["human_review_required"] is True
    assert "does not prove" in res["limitations"]


# --------------------------------------------------------------------------------------------------
# 5. Missing or unreliable timestamps
# --------------------------------------------------------------------------------------------------

def test_records_without_timestamps_do_not_crash_and_are_counted():
    docs = [doc(1, "a", SUSPICIOUS_TEXT, None), doc(2, "b", SUSPICIOUS_TEXT, None), doc(3, "c", SUSPICIOUS_TEXT, None)]
    res = detect_coordination_patterns(docs)
    assert res["records_without_valid_timestamp"] == 3
    assert res["indicator_ratings"]["temporal_synchronization"] == "LOW"
    assert res["raw_counts"]["synchronized_pairs"] == 0


def test_identical_text_without_any_timestamp_is_listed_as_time_unknown_not_an_indicator():
    """
    Owner question Q3, recommendation applied: with no usable timestamp the timing of identical text cannot be assessed,
    so it is surfaced for review (``time_unknown_groups``) and does NOT raise the text-similarity indicator.
    """
    docs = [doc(1, "a", SUSPICIOUS_TEXT, None), doc(2, "b", SUSPICIOUS_TEXT, None), doc(3, "c", SUSPICIOUS_TEXT, None)]
    res = detect_coordination_patterns(docs)
    assert text_rating(res) != "HIGH"
    assert flagged(res) == set()
    assert res["time_unknown_groups"][0]["accounts"] == ["a", "b", "c"]
    assert res["exclusions"]["identical_text_time_unknown"] == 1


def test_unparseable_timestamp_is_counted_and_excluded_from_temporal_checks():
    docs = [
        doc(1, "a", SUSPICIOUS_TEXT, 0),
        doc(2, "b", SUSPICIOUS_TEXT, 5),
        {"id": 3, "author": "c", "text": SUSPICIOUS_TEXT, "published_at": "garbage"},
    ]
    res = detect_coordination_patterns(docs)
    assert res["records_without_valid_timestamp"] == 1
    assert res["raw_counts"]["synchronized_pairs"] == 1  # only the a/b pair has two valid timestamps


def test_timestamp_gap_equal_to_window_boundary_is_inclusive():
    """``time_delta > window`` breaks, so a gap of exactly the window is still compared."""
    res = detect_coordination_patterns(
        [doc(1, "a", WIRE_TEXT, 0), doc(2, "b", WIRE_TEXT_EDITED, 300)], time_window_seconds=300
    )
    assert res["raw_counts"]["near_identical_events"] == 1
    res = detect_coordination_patterns(
        [doc(1, "a", WIRE_TEXT, 0), doc(2, "b", WIRE_TEXT_EDITED, 301)], time_window_seconds=300
    )
    assert res["raw_counts"]["near_identical_events"] == 0


# --------------------------------------------------------------------------------------------------
# 6. Insufficient metadata
# --------------------------------------------------------------------------------------------------

def test_fewer_than_two_documents_reports_insufficient_data():
    res = detect_coordination_patterns([doc(1, "a", SUSPICIOUS_TEXT, 0)])
    assert res["overall_status"] == "Insufficient data to evaluate coordination"
    assert res["participating_accounts"] == []


def test_missing_author_field_never_creates_participants():
    docs = [
        {"id": 1, "text": SUSPICIOUS_TEXT, "published_at": REF},
        {"id": 2, "text": SUSPICIOUS_TEXT, "published_at": REF + timedelta(seconds=5)},
    ]
    res = detect_coordination_patterns(docs)
    assert flagged(res) == set()


def test_null_authors_collapse_to_one_unknown_account_and_are_not_flagged():
    docs = [
        {"id": 1, "author": None, "text": SUSPICIOUS_TEXT, "published_at": REF},
        {"id": 2, "author": None, "text": SUSPICIOUS_TEXT, "published_at": REF + timedelta(seconds=5)},
    ]
    res = detect_coordination_patterns(docs)
    assert flagged(res) == set()


def test_trivial_short_identical_messages_are_not_flagged():
    """FIXED (documented intent): the near-identical path now applies the same 'ignore trivial greetings' floor."""
    res = detect_coordination_patterns([doc(1, "a", "ok thanks bye", 0), doc(2, "b", "ok thanks bye", 1)])
    assert flagged(res) == set()


def test_trivial_short_messages_do_not_trigger_the_identical_text_path():
    """The exact-text path has always honoured the trivial-greeting filter."""
    res = detect_coordination_patterns([doc(1, "a", "ok thanks bye", 0), doc(2, "b", "ok thanks bye", 1)])
    assert res["raw_counts"]["identical_text_clusters"] == 0


# --------------------------------------------------------------------------------------------------
# 7. Scan limits (1,500 record cap and 50 neighbour cap)
# --------------------------------------------------------------------------------------------------

def test_identical_text_path_is_not_subject_to_the_scan_cap():
    docs = noise(1600) + [doc(9001, "x1", SUSPICIOUS_TEXT, 5000), doc(9002, "x2", SUSPICIOUS_TEXT, 5010)]
    res = detect_coordination_patterns(docs)
    assert {"x1", "x2"} <= flagged(res)


def test_near_identical_pair_after_former_scan_cap_is_now_detected():
    """FIXED (routine defect, no change to analytical meaning): the former 1,500-record cap silently skipped pairs."""
    docs = noise(1600) + [doc(9001, "x1", SUSPICIOUS_TEXT, 5000), doc(9002, "x2", SUSPICIOUS_TEXT + " now", 5010)]
    res = detect_coordination_patterns(docs)
    assert {"x1", "x2"} <= flagged(res)


def test_no_record_position_is_exempt_from_the_scan():
    """A pair is found wherever it sits in the time-sorted list (regression for the former 1,500-row cutoff)."""
    for n_before in (0, 1, 1499, 1500, 1501, 2200):
        docs = noise(n_before) + [doc(9001, "x1", SUSPICIOUS_TEXT, 5000), doc(9002, "x2", SUSPICIOUS_TEXT + " now", 5010)]
        res = detect_coordination_patterns(docs)
        assert {"x1", "x2"} <= flagged(res), f"pair missed after {n_before} preceding records"


def test_scan_reports_its_coverage_and_is_not_truncated_for_normal_input():
    res = detect_coordination_patterns(noise(1600) + [doc(9001, "x1", SUSPICIOUS_TEXT, 5000), doc(9002, "x2", SUSPICIOUS_TEXT + " now", 5010)])
    assert res["scan_truncated"] is False
    assert res["scan"]["records_total"] == res["scan"]["records_scanned"] == 1602


def test_scan_budget_exhaustion_is_disclosed_not_silent(monkeypatch):
    import app.network.coordination as coord

    monkeypatch.setattr(coord, "MAX_PAIR_COMPARISONS", 50)
    dense = noise(80, step_s=0.5)  # every record within the 300 s window of every other
    res = detect_coordination_patterns(dense)
    assert res["scan_truncated"] is True
    assert res["scan"]["pair_comparisons"] == 50 and res["scan"]["records_scanned"] < res["scan"]["records_total"]


def test_near_identical_pair_separated_by_many_in_window_records_is_detected():
    """FIXED (routine defect): the former 49-neighbour cap missed pairs separated by more than 49 in-window records."""
    between = noise(60, start_offset_s=1, step_s=0.1, prefix="between")
    docs = [doc(1, "x1", SUSPICIOUS_TEXT, 0)] + between + [doc(2, "x2", SUSPICIOUS_TEXT + " now", 10)]
    res = detect_coordination_patterns(docs)
    assert {"x1", "x2"} <= flagged(res)


# --------------------------------------------------------------------------------------------------
# 8. Known recall limit (documented, not claimed as a defect to fix by tuning)
# --------------------------------------------------------------------------------------------------

def test_current_heavily_rewritten_text_is_not_detected_by_token_overlap():
    """
    Jaccard >= 0.80 on token sets cannot link a rewrite that shares few tokens. The held-out synthetic suite
    reports 0/18 heavy-edit groups detected. Pins present behaviour only; no claim that it SHOULD be caught.
    """
    a = "Officials confirm the pipeline outage was caused by a sabotage attempt near the northern border crossing"
    b = "Sources say deliberate damage, not an accident, explains why gas stopped flowing through the frontier link"
    res = detect_coordination_patterns([doc(1, "a", a, 0), doc(2, "b", b, 20)])
    assert flagged(res) == set()


# --------------------------------------------------------------------------------------------------
# Provisional policy implemented under owner delegation (Q1-Q4). Every test here pins a CHOICE, not a validated
# truth: window 1 h, news/wire source types reported as syndication, unknown types keep old behaviour.
# --------------------------------------------------------------------------------------------------

def news(i, author, text, off):
    return doc(i, author, text, off, source_type="news")


def test_declared_news_outlets_with_identical_text_are_reported_as_syndication_not_flagged():
    docs = [news(1, "Reuters", WIRE_TEXT, 0), news(2, "Daily Mail", WIRE_TEXT, 60), news(3, "Local Gazette", WIRE_TEXT, 300)]
    res = detect_coordination_patterns(docs)
    assert flagged(res) == set()
    assert text_rating(res) != "HIGH"
    assert len(res["syndication_groups"]) == 1
    assert res["syndication_groups"][0]["accounts"] == ["daily mail", "local gazette", "reuters"]
    assert res["exclusions"]["syndication_exact_text_groups"] == 1


def test_declared_news_near_identical_copies_are_syndication_pairs_not_events():
    docs = [news(1, "AP", WIRE_TEXT, 0), news(2, "Outlet B", WIRE_TEXT_EDITED, 60)]
    res = detect_coordination_patterns(docs)
    assert flagged(res) == set() and res["raw_counts"]["near_identical_events"] == 0
    assert res["exclusions"]["syndication_near_identical_pairs"] == 1


def test_syndication_is_still_visible_and_reviewable():
    res = detect_coordination_patterns([news(1, "AP", WIRE_TEXT, 0), news(2, "Outlet B", WIRE_TEXT, 30)])
    assert res["syndication_groups"] and "syndication" in res["syndication_groups"][0]["reason"]


def test_a_single_non_news_account_in_the_cluster_keeps_it_an_indicator():
    """An account that does not declare news/wire status cannot be waved through as syndication."""
    docs = [news(1, "Reuters", SUSPICIOUS_TEXT, 0), doc(2, "acct_x", SUSPICIOUS_TEXT, 20, source_type="social_microblog")]
    res = detect_coordination_patterns(docs)
    assert {"reuters", "acct_x"} <= flagged(res)
    assert res["syndication_groups"] == []


def test_public_web_is_not_treated_as_news():
    """'public_web' is a generic bucket (it also holds social and institutional pages): it must not exempt anything."""
    docs = [doc(1, "a", SUSPICIOUS_TEXT, 0, source_type="public_web"), doc(2, "b", SUSPICIOUS_TEXT, 30, source_type="public_web")]
    assert flagged(detect_coordination_patterns(docs)) == {"a", "b"}


def test_five_accounts_declaring_news_with_a_hashtag_burst_are_not_hidden_by_the_exemption_when_mixed():
    docs = [news(i, f"outlet_{i}", SUSPICIOUS_TEXT, i * 10) for i in range(4)] + [doc(9, "acct_9", SUSPICIOUS_TEXT, 45)]
    assert "acct_9" in flagged(detect_coordination_patterns(docs))


def test_identical_text_chain_is_linked_by_consecutive_gaps_not_by_total_span():
    """Single-linkage: posts every 50 min form one chain even though the first and last are 150 min apart."""
    docs = [doc(i, f"acct_{i}", SUSPICIOUS_TEXT, i * 3000) for i in range(4)]
    assert flagged(detect_coordination_patterns(docs)) == {f"acct_{i}" for i in range(4)}


def test_time_unknown_group_becomes_an_indicator_once_timestamps_exist():
    """The same text WITH timestamps inside the window is still an indicator (the exemption is only for unknown time)."""
    docs = [doc(1, "a", SUSPICIOUS_TEXT, 0), doc(2, "b", SUSPICIOUS_TEXT, 30)]
    res = detect_coordination_patterns(docs)
    assert flagged(res) == {"a", "b"} and res["time_unknown_groups"] == []


def test_result_discloses_the_parameters_used():
    res = detect_coordination_patterns([doc(1, "a", WIRE_TEXT, 0), doc(2, "b", WIRE_TEXT, 10)])
    p = res["parameters_used"]
    assert p["exact_window_seconds"] == 3600 and p["time_window_seconds"] == 300 and "news" in p["news_source_types"]


def test_source_type_reaches_the_detector_from_real_records(tmp_path):
    """End to end: a Document whose Source declares 'news' is exempted; the same text from a non-news source is not."""
    from datetime import timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.security import compute_sha256
    from app.database.models import Base, Document, Source

    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    news_src = Source(name="Wire", platform="news", source_type="news")
    soc_src = Source(name="Social", platform="x", source_type="social_microblog")
    s.add_all([news_src, soc_src])
    s.flush()

    def mk(i, src, author):
        d = Document(source_id=src.id, title="t", text=WIRE_TEXT, author=author, platform=src.platform, url=f"https://x.invalid/{i}",
                     publication_timestamp=REF + timedelta(seconds=i * 30), content_hash=compute_sha256(WIRE_TEXT + str(i)))
        s.add(d)
        return d

    a, b, c, d = mk(1, news_src, "outlet_a"), mk(2, news_src, "outlet_b"), mk(3, soc_src, "acct_a"), mk(4, soc_src, "acct_b")
    s.commit()
    as_dict = lambda docs: [{"id": x.id, "author": x.author, "text": x.text, "published_at": x.publication_timestamp,
                             "source_type": x.declared_source_type} for x in docs]
    assert a.declared_source_type == "news" and c.declared_source_type == "social_microblog"
    assert flagged(detect_coordination_patterns(as_dict([a, b]))) == set()
    assert flagged(detect_coordination_patterns(as_dict([c, d]))) == {"acct_a", "acct_b"}


def test_every_production_caller_passes_source_type():
    """Guard against the exemption silently never firing: each real call site must supply source_type."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app"
    for rel in ("api/routes.py", "ai/context_builder.py", "reporting/data_scope.py"):
        src = (root / rel).read_text(encoding="utf-8")
        assert "declared_source_type" in src, f"{rel} does not pass source_type to the coordination detector"
    assert '"source_type"' in (root / "ui" / "chart_kit.py").read_text(encoding="utf-8")
