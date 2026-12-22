"""
Entity extraction module.
Extracts structured entities: ACCOUNTS, HASHTAGS, DOMAINS, LOCATIONS (GPE),
ORGANIZATIONS, and PERSONS using heuristic patterns and gazetteers.
"""

import re
from typing import Any, Dict, List, Set, Tuple
from app.normalization.entity_normalizer import (
    normalize_account_handle,
    normalize_hashtag,
    extract_domain,
    normalize_entity_name,
)
from app.normalization.text_cleaner import extract_hashtags, extract_mentions, extract_urls

# Known geopolitical and organizational gazetteer entities for OSINT tracking
KNOWN_LOCATIONS = {
    "Geneva", "Brussels", "Vienna", "Washington", "London", "Taipei", "Tokyo", "Berlin",
    "Warsaw", "Kyiv", "Helsinki", "Singapore", "Strait of Hormuz", "Red Sea", "Black Sea",
    "Baltic Sea", "Arctic", "Rotterdam", "Suez", "Pacific", "Atlantic", "Europe", "Asia"
}

KNOWN_ORGS = {
    "EU", "European Union", "UN", "United Nations",
    "Maritime Safety Bureau", "Port Authority", "Energy Commission", "Cyber Command",
    "Alliance Defense", "Global Trade Registry", "Central Bank"
}

CAPITALIZED_PHRASE_REGEX = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\b")


def extract_entities_from_text(text: str) -> List[Dict[str, Any]]:
    """
    Extract structured entity mentions from text.
    Returns list of dicts: {"type": ..., "name": ..., "canonical_name": ...}
    """
    entities = []
    seen = set()

    # 1. Mentions / Accounts
    for m in extract_mentions(text):
        cname = normalize_account_handle(m)
        key = ("ACCOUNT", cname)
        if key not in seen:
            seen.add(key)
            entities.append({
                "type": "ACCOUNT",
                "name": m,
                "canonical_name": cname,
            })

    # 2. Hashtags
    for h in extract_hashtags(text):
        cname = normalize_hashtag(h)
        key = ("HASHTAG", cname)
        if key not in seen:
            seen.add(key)
            entities.append({
                "type": "HASHTAG",
                "name": h,
                "canonical_name": cname,
            })

    # 3. Domains from URLs
    for u in extract_urls(text):
        dom = extract_domain(u)
        if dom and len(dom) > 3:
            key = ("DOMAIN", dom)
            if key not in seen:
                seen.add(key)
                entities.append({
                    "type": "DOMAIN",
                    "name": dom,
                    "canonical_name": dom,
                })

    # 4. Known Organizations & Locations
    for org in KNOWN_ORGS:
        if re.search(rf"\b{re.escape(org)}\b", text, re.IGNORECASE):
            key = ("ORG", org)
            if key not in seen:
                seen.add(key)
                entities.append({
                    "type": "ORG",
                    "name": org,
                    "canonical_name": org,
                })

    for loc in KNOWN_LOCATIONS:
        if re.search(rf"\b{re.escape(loc)}\b", text, re.IGNORECASE):
            key = ("GPE", loc)
            if key not in seen:
                seen.add(key)
                entities.append({
                    "type": "GPE",
                    "name": loc,
                    "canonical_name": loc,
                })

    # 5. Capitalized Proper Names / Heuristic Persons
    for match in CAPITALIZED_PHRASE_REGEX.finditer(text):
        phrase = match.group(1)
        # Avoid common sentence starters
        if phrase in {"The", "A", "In", "On", "At", "Breaking", "Report", "Alert", "According"}:
            continue
        if phrase in KNOWN_LOCATIONS or phrase in KNOWN_ORGS:
            continue
        words = phrase.split()
        if len(words) == 2 and all(len(w) > 2 for w in words):
            key = ("PERSON", phrase)
            if key not in seen:
                seen.add(key)
                entities.append({
                    "type": "PERSON",
                    "name": phrase,
                    "canonical_name": phrase,
                })

    return entities
