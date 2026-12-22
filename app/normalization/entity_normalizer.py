"""
Entity normalization module for OSINT data.
Standardizes usernames, hashtags, domain names, and entity strings for graph deduplication.
"""

from urllib.parse import urlparse
import re
from typing import Dict, Any


def normalize_account_handle(handle: str) -> str:
    """Normalize user handle (strip '@', trim whitespace, lowercase)."""
    if not handle:
        return "unknown"
    cleaned = handle.strip().lstrip("@").lower()
    return cleaned if cleaned else "unknown"


def normalize_hashtag(tag: str) -> str:
    """Normalize hashtag to lowercased leading #."""
    if not tag:
        return ""
    tag = tag.strip().lower()
    if not tag.startswith("#"):
        tag = "#" + tag
    return tag


def extract_domain(url: str) -> str:
    """Extract canonical domain from URL."""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        netloc = parsed.netloc or parsed.path.split("/")[0]
        # Remove port if present
        domain = netloc.split(":")[0].lower()
        # Remove www prefix
        if domain.startswith("www."):
            domain = domain[4:]
        return domain
    except Exception:
        return ""


def normalize_entity_name(name: str, entity_type: str) -> str:
    """Normalize entity canonical name based on type."""
    if not name:
        return "unknown"
    name = name.strip()
    etype = entity_type.upper()
    if etype in ("ACCOUNT", "USER"):
        return normalize_account_handle(name)
    elif etype == "HASHTAG":
        return normalize_hashtag(name)
    elif etype == "DOMAIN":
        return extract_domain(name)
    elif etype in ("GPE", "LOCATION", "ORG", "ORGANIZATION", "PERSON"):
        # Capitalize words cleanly
        return " ".join([word.capitalize() for word in name.split()])
    return name
