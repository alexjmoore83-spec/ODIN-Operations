"""
Tests for Syndication-Aware Analysis Module.
Covers:
1. Exact same-source duplicate (replay / periodic crawl from same publisher).
2. Exact cross-source duplicate (wire story / verbatim republication by different publishers).
3. Similar but non-identical articles (lightly adapted press release / edited wire copy).
4. Independent reporting that should remain separate.
5. No false multiplication of corroboration (5 appearances = 1 corroboration claim, not 5).
6. Schema limitation documentation is present and informative.
"""

import pytest
from app.nlp.syndication import (
    SyndicationCategory,
    analyze_cross_source_syndication,
    compute_jaccard_similarity,
    SCHEMA_LIMITATION_NOTICE,
)


def test_exact_same_source_duplicate():
    """Verify that multiple identical postings from the SAME publisher are tagged as same-source duplicate."""
    records = [
        {"source_name": "FreightWaves", "text": "Panama Canal daily transit slots drop to 24 vessels due to historic drought."},
        {"source_name": "FreightWaves", "text": "Panama Canal daily transit slots drop to 24 vessels due to historic drought."},
    ]
    res = analyze_cross_source_syndication(records)

    assert len(res["clusters"]) == 1
    c = res["clusters"][0]
    assert c["category"] == SyndicationCategory.EXACT_SAME_SOURCE_DUPLICATE.value
    assert c["appearance_count"] == 2
    assert c["unique_source_count"] == 1
    assert c["corroboration_credit"] == 1
    assert "duplicate instances" in c["analytical_attribution"]
    assert len(res["same_source_duplicates"]) == 1


def test_exact_cross_source_duplicate():
    """Verify that identical text across DIFFERENT publishers is recognized as cross-source syndication."""
    wire_text = "The Panama Canal Authority announced emergency draft reductions for Neopanamax locks effective immediately."
    records = [
        {"source_name": "gCaptain", "text": wire_text},
        {"source_name": "Splash247", "text": wire_text},
        {"source_name": "Container News", "text": wire_text},
    ]
    res = analyze_cross_source_syndication(records)

    assert len(res["clusters"]) == 1
    c = res["clusters"][0]
    assert c["category"] == SyndicationCategory.EXACT_CROSS_SOURCE_SYNDICATION.value
    assert c["appearance_count"] == 3
    assert c["unique_source_count"] == 3
    assert c["corroboration_credit"] == 1  # Crucial: 1 claim, NOT 3!
    assert "publishers carried substantially identical reporting" in c["analytical_attribution"]
    assert "NOT independent corroboration" in c["analytical_attribution"]


def test_similar_non_identical_articles():
    """Verify that lightly edited articles (near-duplicates) are grouped into a near-duplicate syndication cluster."""
    rec1 = {
        "source_name": "Publisher A",
        "text": "Panama Canal Administrator Ricaurte Vasquez confirmed that daily transits will remain restricted through the end of the dry season.",
    }
    rec2 = {
        "source_name": "Publisher B",
        "text": "Panama Canal Administrator Ricaurte Vasquez announced that daily transits will remain restricted until the conclusion of the dry season.",
    }
    sim = compute_jaccard_similarity(rec1["text"], rec2["text"])
    assert sim >= 0.70

    res = analyze_cross_source_syndication([rec1, rec2], similarity_threshold=0.70)
    assert len(res["clusters"]) == 1
    c = res["clusters"][0]
    assert c["category"] == SyndicationCategory.NEAR_DUPLICATE_SYNDICATION.value
    assert c["appearance_count"] == 2
    assert c["unique_source_count"] == 2
    assert c["corroboration_credit"] == 1


def test_independent_reporting_remains_separate():
    """Verify that distinct reports on different topics or with different language remain separate independent clusters."""
    records = [
        {
            "source_name": "FreightWaves",
            "text": "Container spot rates from Shanghai to Rotterdam surged 42 percent following Red Sea diversions around Cape of Good Hope.",
        },
        {
            "source_name": "gCaptain",
            "text": "Panama Canal freshwater reservoir levels in Lake Gatun fell below 81 feet prompting strict draft penalties.",
        },
    ]
    res = analyze_cross_source_syndication(records)

    assert len(res["clusters"]) == 2
    assert len(res["independent_reports"]) == 2
    for c in res["clusters"]:
        assert c["category"] == SyndicationCategory.INDEPENDENT_REPORTING.value
        assert c["corroboration_credit"] == 1

    summary = res["corroboration_summary"]
    assert summary["total_source_appearances"] == 2
    assert summary["independent_corroborating_claims"] == 2
    assert summary["corroboration_inflation_avoided"] == 0


def test_no_false_multiplication_of_corroboration():
    """
    Verify the fundamental intelligence standard:
    5 publishers carrying the same wire copy must be attributed as:
    '5 publishers carried substantially identical reporting (wire syndication)'
    and contribute exactly 1 corroborating claim, NOT 5 independent confirmations.
    """
    wire_copy = "AP Wire: Panama Canal Authority auctions off transit slot for record 4 million dollars to bulk carrier."
    records = [
        {"source_name": f"NewsOutlet_{i}", "text": wire_copy}
        for i in range(1, 6)
    ]
    # Plus one truly independent separate report
    records.append({
        "source_name": "IndependentMaritimeInvestigator",
        "text": "Satellite radar imagery verifies 114 cargo vessels anchored waiting on Pacific side of Panama Canal.",
    })

    res = analyze_cross_source_syndication(records)

    # Total appearances = 6
    summary = res["corroboration_summary"]
    assert summary["total_source_appearances"] == 6
    # Total independent claims = 2 (1 syndicated cluster + 1 independent report)
    assert summary["independent_corroborating_claims"] == 2
    # Inflation avoided = 4
    assert summary["corroboration_inflation_avoided"] == 4

    synd_clust = res["syndicated_clusters"][0]
    assert "5 publishers carried substantially identical reporting" in synd_clust["analytical_attribution"]
    assert "NOT independent corroboration" in synd_clust["analytical_attribution"]


def test_schema_limitation_documentation():
    """Verify that schema boundary documentation is exported and explains content vs appearance."""
    assert "content_hash" in SCHEMA_LIMITATION_NOTICE
    assert "conflating content identity with source appearance" in SCHEMA_LIMITATION_NOTICE
