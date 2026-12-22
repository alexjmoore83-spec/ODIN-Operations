"""
Collection Normalizer Module.
Transforms raw heterogeneous records from public feeds, APIs, and registries
into standardized, UTC-stamped, HTML-cleaned CollectionItem instances.
"""

from datetime import datetime, timezone
import re
from typing import Optional, Dict, Any
from email.utils import parsedate_to_datetime


def parse_datetime_to_utc(dt_val: Any) -> Optional[datetime]:
    """
    Parse strings or datetime objects into timezone-aware UTC datetime.
    Supports ISO 8601, RFC 2822 (RSS pubDate), GDELT compact format, and SEC date formats.
    """
    if dt_val is None:
        return None

    if isinstance(dt_val, datetime):
        if dt_val.tzinfo is None:
            return dt_val.replace(tzinfo=timezone.utc)
        return dt_val.astimezone(timezone.utc)

    if not isinstance(dt_val, str):
        return None

    s = dt_val.strip()
    if not s:
        return None

    # 1. Try RFC 2822 (e.g. "Thu, 08 Oct 2026 04:00:00 GMT")
    try:
        parsed = parsedate_to_datetime(s)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except Exception:
        pass

    # 2. Try GDELT compact format: "YYYYMMDDTHHMMSSZ" or "YYYYMMDDHHMMSS"
    gdelt_match = re.match(r"^(\d{4})(\d{2})(\d{2})T?(\d{2})(\d{2})(\d{2})Z?$", s)
    if gdelt_match:
        try:
            y, m, d, H, M, S = [int(x) for x in gdelt_match.groups()]
            return datetime(y, m, d, H, M, S, tzinfo=timezone.utc)
        except Exception:
            pass

    # 3. Try ISO 8601 formats (e.g. "2026-10-08T04:00:00Z" or "2026-10-08")
    iso_clean = s.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso_clean)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except Exception:
        pass

    # 4. Try standard date patterns "YYYY-MM-DD"
    try:
        parsed = datetime.strptime(s[:10], "%Y-%m-%d")
        return parsed.replace(tzinfo=timezone.utc)
    except Exception:
        pass

    return None


def clean_html_text(raw_html: Optional[str]) -> str:
    """
    Strip HTML tags, decode common HTML entities, and collapse whitespace.
    Does not invent or hallucinate content.
    """
    if not raw_html:
        return ""
    text = str(raw_html)
    # Remove script and style elements
    text = re.sub(r"<(script|style).*?</\1>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Remove HTML tags
    text = re.sub(r"<[^>]+>", " ", text)
    # Replace common HTML entities
    text = (
        text.replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
        .replace("&nbsp;", " ")
    )
    # Collapse consecutive spaces
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_url(url: Optional[str]) -> Optional[str]:
    """Trim and ensure non-empty valid URL."""
    if not url:
        return None
    cleaned = str(url).strip()
    if cleaned.startswith("http://") or cleaned.startswith("https://"):
        return cleaned
    return None
