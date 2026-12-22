"""
Text cleaning and token extraction utilities for OSINT and information operations data.
Handles HTML stripping, URL/hashtag/mention parsing, whitespace normalization.
"""

import html
import re
import unicodedata
from typing import List, Set

URL_REGEX = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
HASHTAG_REGEX = re.compile(r"#[\w\d_]+", re.UNICODE)
MENTION_REGEX = re.compile(r"@[\w\d_]+", re.UNICODE)
HTML_TAG_REGEX = re.compile(r"<[^>]+>")


def clean_text(text: str) -> str:
    """Normalize unicode, decode HTML entities, strip tags, and collapse whitespace."""
    if not text:
        return ""
    # Unicode NFKC normalization
    text = unicodedata.normalize("NFKC", text)
    # Decode HTML entities
    text = html.unescape(text)
    # Strip HTML tags
    text = HTML_TAG_REGEX.sub(" ", text)
    # Collapse multiple whitespace characters into single space
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_urls(text: str) -> List[str]:
    """Extract all URLs from text."""
    if not text:
        return []
    return URL_REGEX.findall(text)


def extract_hashtags(text: str) -> List[str]:
    """Extract all hashtags with casing preserved or normalized."""
    if not text:
        return []
    tags = HASHTAG_REGEX.findall(text)
    # Standardize leading '#' and strip punctuation at ends
    return [t.strip(".,;:!?") for t in tags]


def extract_mentions(text: str) -> List[str]:
    """Extract account mentions e.g. @account_123."""
    if not text:
        return []
    mentions = MENTION_REGEX.findall(text)
    return [m.strip(".,;:!?") for m in mentions]
