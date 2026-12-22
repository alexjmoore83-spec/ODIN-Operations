"""
Timestamp normalization module.
Parses heterogeneous datetime strings or UNIX epochs into UTC timezone-aware datetimes.
"""

from datetime import datetime, timezone
from typing import Optional, Union
from dateutil import parser as date_parser


def normalize_timestamp(
    ts: Optional[Union[str, int, float, datetime]] = None,
    default_now: bool = True,
) -> Optional[datetime]:
    """
    Convert arbitrary date representations to UTC datetime.
    Returns None if ts is invalid or missing (and default_now is False).
    """
    if ts is None:
        return datetime.now(timezone.utc) if default_now else None

    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)

    if isinstance(ts, (int, float)):
        # Handle millisecond vs second timestamps
        if ts > 1e11:  # Likely milliseconds
            ts = ts / 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc)

    if isinstance(ts, str):
        ts = ts.strip()
        if not ts:
            return datetime.now(timezone.utc) if default_now else None

        # Try numeric parse first
        try:
            val = float(ts)
            if val > 1e11:
                val = val / 1000.0
            return datetime.fromtimestamp(val, tz=timezone.utc)
        except ValueError:
            pass

        try:
            parsed = date_parser.parse(ts)
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except Exception:
            return datetime.now(timezone.utc) if default_now else None

    return datetime.now(timezone.utc) if default_now else None
