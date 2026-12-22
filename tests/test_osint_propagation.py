"""Tests for Stage 6: Propagation and OSINT modules."""

import pytest
from datetime import datetime, timezone, timedelta
from app.network.propagation import analyze_cross_platform_propagation
from app.osint.metadata import extract_file_metadata
from app.osint.geolocation import analyze_geolocation_clues, extract_coordinate_mentions
from app.osint.archives import create_archive_snapshot, list_archive_snapshots


def test_cross_platform_propagation():
    now = datetime.now(timezone.utc)
    docs = [
        {"id": 1, "platform": "telegram_origin", "published_at": now - timedelta(hours=10), "text": "Origin post."},
        {"id": 2, "platform": "x_amplification", "published_at": now - timedelta(hours=5), "text": "Reposting on X."},
        {"id": 3, "platform": "forum_discussion", "published_at": now - timedelta(hours=1), "text": "Forum debate."},
    ]

    prop = analyze_cross_platform_propagation(docs)
    assert prop["first_observed_platform"] == "telegram_origin"
    assert "x_amplification" in prop["platform_time_lags"]
    assert prop["platform_time_lags"]["x_amplification"] == pytest.approx(5.0, 0.5)
    assert len(prop["sankey_data"]["links"]) >= 2
    assert "precedence" in prop["analytical_note"].lower() or "first observed" in prop["analytical_note"].lower()


def test_geolocation_analysis():
    text = "Vessel anchored near Rotterdam harbor at coordinates 51.9244, 4.4777 awaiting customs clearance."
    coords = extract_coordinate_mentions(text)
    assert len(coords) == 1
    assert coords[0][0] == pytest.approx(51.9244, 0.001)

    result = analyze_geolocation_clues(text)
    assert len(result["candidate_locations"]) >= 1
    assert any("Rotterdam" in loc["name"] for loc in result["candidate_locations"])
    assert len(result["unresolved_questions"]) >= 0


def test_archive_snapshot_creation(tmp_path):
    url = "https://example.com/press/release_99"
    content = "Official statement regarding harbor energy logistics."
    snapshot = create_archive_snapshot(url, content, source_name="HarborPress")
    assert snapshot["snapshot_id"].startswith("SNAP-")
    assert len(snapshot["content_hash"]) == 64
    assert snapshot["url"] == url

    snapshots = list_archive_snapshots()
    assert len(snapshots) >= 1
