"""
Security utilities and analytical language governance.
Ensures adherence to safety guidelines, prevents harmful classifications,
and validates file access and content integrity.
"""

import hashlib
import os
import re
from pathlib import Path
from typing import List, Tuple

# Banned definitive judgment words when applied to individuals or unverified accounts
DISALLOWED_PEJORATIVES = [
    r"\b(adversary|foreign agent|terrorist|bot|propagandist|malicious actor|troll)\b",
]

# Preferred neutral analytical replacements
RECOMMENDED_PHRASES = {
    "bot": "account exhibiting automated behavior indicators",
    "propagandist": "account repeatedly amplifying specific narrative claims",
    "adversary": "external source exhibiting interest-aligned messaging",
    "malicious": "source exhibiting coordinated or anomalous patterns",
    "terrorist": "subject under investigation (requires legal/official determination)",
}


def compute_sha256(content: str | bytes) -> str:
    """Compute SHA-256 hash of text or binary data for cryptographic provenance."""
    if isinstance(content, str):
        content = content.encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def audit_analytical_language(text: str) -> Tuple[bool, List[str]]:
    """
    Audit text for prohibited pejorative or definitive labels.
    Returns (is_compliant, list_of_violations).
    """
    violations = []
    for pattern in DISALLOWED_PEJORATIVES:
        matches = re.findall(pattern, text, flags=re.IGNORECASE)
        if matches:
            violations.extend([f"Non-neutral term detected: '{m}'" for m in set(matches)])

    return len(violations) == 0, violations


def sanitize_analytical_text(text: str) -> str:
    """
    Sanitize text to replace definitive pejoratives with neutral analytical phrasing.
    """
    sanitized = text
    for word, replacement in RECOMMENDED_PHRASES.items():
        pattern = re.compile(rf"\b{word}\b", re.IGNORECASE)
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def validate_safe_path(base_dir: Path, target_path: Path) -> bool:
    """Validate that target_path is contained within base_dir (prevent directory traversal)."""
    try:
        resolved_base = base_dir.resolve()
        resolved_target = target_path.resolve()
        return resolved_base in resolved_target.parents or resolved_base == resolved_target
    except Exception:
        return False
