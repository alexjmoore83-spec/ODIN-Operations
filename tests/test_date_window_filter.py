"""
Tests for Publication Date Window Filter Module.
Covers:
1. Record inside window (IN_WINDOW)
2. Record before window (BEFORE_WINDOW / historical evergreen)
3. Record after window (AFTER_WINDOW / post-window)
4. Timezone conversion (PST / EST / JST to UTC)
5. Missing timestamp handling (no silent conversion to now())
6. Malformed timestamp handling (no silent conversion to now())
7. Historical evergreen vs current reporting segregation
8. Separate preservation of collection timestamp
9. Boundary edge cases (inclusive vs exclusive)
"""

import pytest
from datetime import datetime, timezone, timedelta
from app.normalization.date_filter import (
    PublicationDateStatus,
    parse_window_boundary,
    evaluate_publication_date,
    filter_records_by_publication_window,
)


def test_record_inside_window():
    """Verify that a timestamp squarely within the window is labelled as IN_WINDOW."""
    res = evaluate_publication_date(
        pub_ts="2026-10-03T14:30:00Z",
        start_date="2026-10-01",
        end_date="2026-10-06",
    )
    assert res["status"] == PublicationDateStatus.IN_WINDOW
    assert res["is_in_window"] is True
    assert res["published_at_utc"] == datetime(2026, 10, 3, 14, 30, tzinfo=timezone.utc)


def test_record_before_window_historical_evergreen():
    """Verify that an earlier publication date is flagged as BEFORE_WINDOW (historical evergreen)."""
    res = evaluate_publication_date(
        pub_ts="2024-05-15T08:00:00Z",
        start_date="2026-10-01",
        end_date="2026-10-06",
    )
    assert res["status"] == PublicationDateStatus.BEFORE_WINDOW
    assert res["is_in_window"] is False
    assert "historical" in res["reason"].lower()


def test_record_after_window():
    """Verify that a future/post-window publication date is flagged as AFTER_WINDOW."""
    res = evaluate_publication_date(
        pub_ts="2026-10-10T09:00:00Z",
        start_date="2026-10-01",
        end_date="2026-10-06",
    )
    assert res["status"] == PublicationDateStatus.AFTER_WINDOW
    assert res["is_in_window"] is False


def test_timezone_conversion():
    """Verify that non-UTC timezones (e.g. EST/EDT, JST) are deterministically converted to UTC."""
    # 2026-10-01 02:00:00 JST (+09:00) is 2026-09-30 17:00:00 UTC (BEFORE window start of 2026-10-01 00:00:00 UTC)
    res_jst_before = evaluate_publication_date(
        pub_ts="2026-10-01T02:00:00+09:00",
        start_date="2026-10-01",
        end_date="2026-10-06",
    )
    assert res_jst_before["status"] == PublicationDateStatus.BEFORE_WINDOW

    # 2026-10-01 12:00:00 EDT (-04:00) is 2026-10-01 16:00:00 UTC (IN_WINDOW)
    res_edt_in = evaluate_publication_date(
        pub_ts="2026-10-01T12:00:00-04:00",
        start_date="2026-10-01",
        end_date="2026-10-06",
    )
    assert res_edt_in["status"] == PublicationDateStatus.IN_WINDOW
    assert res_edt_in["published_at_utc"] == datetime(2026, 10, 1, 16, 0, tzinfo=timezone.utc)


def test_missing_timestamp_never_becomes_now():
    """Verify that missing/empty timestamps are explicitly categorized and NOT silently defaulted to now()."""
    for missing_val in [None, "", "   "]:
        res = evaluate_publication_date(
            pub_ts=missing_val,
            start_date="2026-10-01",
            end_date="2026-10-06",
        )
        assert res["status"] == PublicationDateStatus.MISSING_TIMESTAMP
        assert res["is_in_window"] is False
        assert res["published_at_utc"] is None


def test_malformed_timestamp_never_becomes_now():
    """Verify that malformed/corrupted dates are explicitly flagged and NOT silently converted to now()."""
    for bad_val in ["not-a-date", "invalid_timestamp_9999", "2026-99-99"]:
        res = evaluate_publication_date(
            pub_ts=bad_val,
            start_date="2026-10-01",
            end_date="2026-10-06",
        )
        assert res["status"] == PublicationDateStatus.MALFORMED_TIMESTAMP
        assert res["is_in_window"] is False
        assert res["published_at_utc"] is None


def test_collection_timestamp_remains_separate():
    """Verify collection timestamp remains distinct from publication timestamp."""
    coll_time = "2026-10-06T15:00:00Z"
    pub_time = "2026-10-02T10:00:00Z"

    res = evaluate_publication_date(
        pub_ts=pub_time,
        start_date="2026-10-01",
        end_date="2026-10-06",
        collected_at=coll_time,
    )
    assert res["status"] == PublicationDateStatus.IN_WINDOW
    assert res["published_at_utc"] == datetime(2026, 10, 2, 10, 0, tzinfo=timezone.utc)
    assert res["collected_at_utc"] == datetime(2026, 10, 6, 15, 0, tzinfo=timezone.utc)
    assert res["published_at_utc"] != res["collected_at_utc"]


def test_inclusive_boundaries():
    """Verify that start and end dates formatted as YYYY-MM-DD are inclusive of the full days."""
    # Start boundary: 2026-10-01 00:00:00 UTC should be in window
    res_start = evaluate_publication_date(
        pub_ts="2026-10-01T00:00:00Z",
        start_date="2026-10-01",
        end_date="2026-10-06",
    )
    assert res_start["status"] == PublicationDateStatus.IN_WINDOW

    # End boundary: 2026-10-06 23:59:59 UTC should be in window (because end-of-day inclusive)
    res_end = evaluate_publication_date(
        pub_ts="2026-10-06T23:59:59Z",
        start_date="2026-10-01",
        end_date="2026-10-06",
    )
    assert res_end["status"] == PublicationDateStatus.IN_WINDOW

    # 1 second after 2026-10-06 end: 2026-10-07 00:00:01 UTC should be AFTER_WINDOW
    res_next_day = evaluate_publication_date(
        pub_ts="2026-10-07T00:00:01Z",
        start_date="2026-10-01",
        end_date="2026-10-06",
    )
    assert res_next_day["status"] == PublicationDateStatus.AFTER_WINDOW


def test_batch_record_segregation():
    """Verify segregation of heterogeneous ingestion records across categories."""
    raw_records = [
        {"id": 1, "text": "Current transit report", "published_at": "2026-10-02T10:00:00Z", "collected_at": "2026-10-06T12:00:00Z"},
        {"id": 2, "text": "Historical 2023 drought background", "published_at": "2023-08-15T00:00:00Z", "collected_at": "2026-10-06T12:00:00Z"},
        {"id": 3, "text": "Future embargo notice", "published_at": "2026-10-15T00:00:00Z", "collected_at": "2026-10-06T12:00:00Z"},
        {"id": 4, "text": "Article missing date", "published_at": None, "collected_at": "2026-10-06T12:00:00Z"},
        {"id": 5, "text": "Article with corrupted timestamp", "published_at": "corrupted_timestamp", "collected_at": "2026-10-06T12:00:00Z"},
    ]

    result = filter_records_by_publication_window(
        records=raw_records,
        start_date="2026-10-01",
        end_date="2026-10-06",
    )

    assert result["summary"]["in_window_count"] == 1
    assert result["summary"]["historical_before_count"] == 1
    assert result["summary"]["post_window_count"] == 1
    assert result["summary"]["missing_count"] == 1
    assert result["summary"]["malformed_count"] == 1

    assert result["in_window"][0]["id"] == 1
    assert result["before_window"][0]["id"] == 2
    assert result["after_window"][0]["id"] == 3
    assert result["missing_timestamp"][0]["id"] == 4
    assert result["malformed_timestamp"][0]["id"] == 5
