"""
Publication Date Window Filtering Module.
Provides deterministic, timezone-aware temporal filtering for OSINT collection and analysis.

Requirements:
- Publication timestamp is the primary analytical filter.
- Collection timestamp remains separate and distinct.
- Missing timestamps are explicitly categorized (never silently treated as current).
- Malformed timestamps are explicitly categorized (never silently converted to now()).
- Timezone normalization is strictly deterministic (all parsed dates normalized to UTC).
- Inclusive/exclusive boundaries are fully supported and documented.
- Segregates historical evergreen content (before window) from current reporting (in window).
"""

from datetime import datetime, date, timezone
from enum import Enum
from typing import Dict, List, Any, Optional, Union
from dateutil import parser as date_parser

from app.normalization.timestamp_normalizer import normalize_timestamp


class PublicationDateStatus(str, Enum):
    """Categorical evaluation status for record publication timestamps."""
    IN_WINDOW = "IN_WINDOW"
    BEFORE_WINDOW = "BEFORE_WINDOW"          # Historical / evergreen material published prior to window
    AFTER_WINDOW = "AFTER_WINDOW"            # Post-window or future-dated records
    MISSING_TIMESTAMP = "MISSING_TIMESTAMP"  # Missing, None, or empty publication timestamp
    MALFORMED_TIMESTAMP = "MALFORMED_TIMESTAMP"  # Unparseable string or invalid date format


def parse_window_boundary(
    boundary: Union[str, datetime, date],
    end_of_day: bool = False,
) -> datetime:
    """
    Parse a start or end boundary into a UTC timezone-aware datetime.
    If a date-only string (e.g. '2026-10-01') or date object is provided:
    - end_of_day=False sets 00:00:00.000000 UTC
    - end_of_day=True sets 23:59:59.999999 UTC
    """
    if isinstance(boundary, datetime):
        if boundary.tzinfo is None:
            return boundary.replace(tzinfo=timezone.utc)
        return boundary.astimezone(timezone.utc)

    if isinstance(boundary, date):
        if end_of_day:
            return datetime(boundary.year, boundary.month, boundary.day, 23, 59, 59, 999999, tzinfo=timezone.utc)
        return datetime(boundary.year, boundary.month, boundary.day, 0, 0, 0, 0, tzinfo=timezone.utc)

    if isinstance(boundary, str):
        boundary_str = boundary.strip()
        if not boundary_str:
            raise ValueError("Boundary string cannot be empty")

        parsed = date_parser.parse(boundary_str)
        # Check if the string was date-only (e.g. 'YYYY-MM-DD')
        is_date_only = len(boundary_str) <= 10 and ("T" not in boundary_str and " " not in boundary_str)

        if is_date_only:
            if end_of_day:
                parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
            else:
                parsed = parsed.replace(hour=0, minute=0, second=0, microsecond=0)

        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    raise TypeError(f"Unsupported boundary type: {type(boundary)}")


def evaluate_publication_date(
    pub_ts: Any,
    start_date: Optional[Union[str, datetime, date]] = None,
    end_date: Optional[Union[str, datetime, date]] = None,
    inclusive_start: bool = True,
    inclusive_end: bool = True,
    collected_at: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Deterministically evaluate a record's publication timestamp against a date window.
    Crucially: NEVER defaults missing or malformed timestamps to now().
    """
    # 1. Check for missing timestamp
    if pub_ts is None or (isinstance(pub_ts, str) and not pub_ts.strip()):
        return {
            "status": PublicationDateStatus.MISSING_TIMESTAMP,
            "is_in_window": False,
            "published_at_utc": None,
            "collected_at_utc": normalize_timestamp(collected_at, default_now=False),
            "reason": "Publication timestamp is missing or empty.",
        }

    # 2. Parse strictly without default_now fallback
    # If the string cannot be parsed as a date, normalize_timestamp(..., default_now=False) returns None
    parsed_pub = normalize_timestamp(pub_ts, default_now=False)
    if parsed_pub is None:
        return {
            "status": PublicationDateStatus.MALFORMED_TIMESTAMP,
            "is_in_window": False,
            "published_at_utc": None,
            "collected_at_utc": normalize_timestamp(collected_at, default_now=False),
            "reason": f"Publication timestamp '{pub_ts}' could not be parsed into a valid UTC datetime.",
        }

    # 3. Parse boundaries
    start_dt = parse_window_boundary(start_date, end_of_day=False) if start_date is not None else None
    end_dt = parse_window_boundary(end_date, end_of_day=True) if end_date is not None else None

    # 4. Evaluate relative to start_dt
    if start_dt is not None:
        is_before = (parsed_pub < start_dt) if inclusive_start else (parsed_pub <= start_dt)
        if is_before:
            return {
                "status": PublicationDateStatus.BEFORE_WINDOW,
                "is_in_window": False,
                "published_at_utc": parsed_pub,
                "collected_at_utc": normalize_timestamp(collected_at, default_now=False),
                "start_boundary_utc": start_dt,
                "end_boundary_utc": end_dt,
                "reason": f"Published at {parsed_pub.isoformat()} before window start {start_dt.isoformat()} (historical/evergreen).",
            }

    # 5. Evaluate relative to end_dt
    if end_dt is not None:
        is_after = (parsed_pub > end_dt) if inclusive_end else (parsed_pub >= end_dt)
        if is_after:
            return {
                "status": PublicationDateStatus.AFTER_WINDOW,
                "is_in_window": False,
                "published_at_utc": parsed_pub,
                "collected_at_utc": normalize_timestamp(collected_at, default_now=False),
                "start_boundary_utc": start_dt,
                "end_boundary_utc": end_dt,
                "reason": f"Published at {parsed_pub.isoformat()} after window end {end_dt.isoformat()}.",
            }

    # 6. In window
    return {
        "status": PublicationDateStatus.IN_WINDOW,
        "is_in_window": True,
        "published_at_utc": parsed_pub,
        "collected_at_utc": normalize_timestamp(collected_at, default_now=False),
        "start_boundary_utc": start_dt,
        "end_boundary_utc": end_dt,
        "reason": f"Published at {parsed_pub.isoformat()} within specified temporal collection window.",
    }


def filter_records_by_publication_window(
    records: List[Dict[str, Any]],
    start_date: Optional[Union[str, datetime, date]] = None,
    end_date: Optional[Union[str, datetime, date]] = None,
    pub_key: str = "published_at",
    collected_key: str = "collected_at",
    allow_missing: bool = False,
    allow_malformed: bool = False,
    inclusive: bool = True,
) -> Dict[str, Any]:
    """
    Segregate a list of ingestion records based on their publication date window.
    Preserves collection timestamps without contamination.
    """
    in_window: List[Dict[str, Any]] = []
    before_window: List[Dict[str, Any]] = []
    after_window: List[Dict[str, Any]] = []
    missing_timestamp: List[Dict[str, Any]] = []
    malformed_timestamp: List[Dict[str, Any]] = []

    for rec in records:
        pub_raw = rec.get(pub_key)
        coll_raw = rec.get(collected_key)

        res = evaluate_publication_date(
            pub_ts=pub_raw,
            start_date=start_date,
            end_date=end_date,
            inclusive_start=inclusive,
            inclusive_end=inclusive,
            collected_at=coll_raw,
        )

        annotated_rec = dict(rec)
        annotated_rec["_temporal_status"] = res["status"].value
        annotated_rec["_published_at_utc"] = res["published_at_utc"]
        annotated_rec["_collected_at_utc"] = res["collected_at_utc"]

        status = res["status"]
        if status == PublicationDateStatus.IN_WINDOW:
            in_window.append(annotated_rec)
        elif status == PublicationDateStatus.BEFORE_WINDOW:
            before_window.append(annotated_rec)
        elif status == PublicationDateStatus.AFTER_WINDOW:
            after_window.append(annotated_rec)
        elif status == PublicationDateStatus.MISSING_TIMESTAMP:
            missing_timestamp.append(annotated_rec)
            if allow_missing:
                in_window.append(annotated_rec)
        elif status == PublicationDateStatus.MALFORMED_TIMESTAMP:
            malformed_timestamp.append(annotated_rec)
            if allow_malformed:
                in_window.append(annotated_rec)

    total = len(records)
    return {
        "total_records": total,
        "in_window": in_window,
        "before_window": before_window,
        "after_window": after_window,
        "missing_timestamp": missing_timestamp,
        "malformed_timestamp": malformed_timestamp,
        "summary": {
            "in_window_count": len(in_window),
            "historical_before_count": len(before_window),
            "post_window_count": len(after_window),
            "missing_count": len(missing_timestamp),
            "malformed_count": len(malformed_timestamp),
        },
    }
