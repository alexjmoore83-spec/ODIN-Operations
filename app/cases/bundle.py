"""
Portable Investigation Case Bundle Specification & Constants.
Defines format versions, component files, and serialization protocols for .odin-case archives.
"""

import json
from typing import Any, Dict, List, Set

BUNDLE_FORMAT_VERSION = "1.0"
BUNDLE_EXTENSION = ".odin-case"

# Ordered substantive data files included in the case bundle
DATA_FILES: List[str] = [
    "appearances.json",
    "documents.json",
    "evaluations.json",
    "evidence.json",
    "findings.json",
    "hypotheses.json",
    "investigation.json",
    "README.txt",
    "relationships.json",
    "sources.json",
]

# Integrity and manifest metadata wrappers
METADATA_FILES: List[str] = [
    "integrity.json",
    "manifest.json",
]

# Complete set of recognized bundle members
ALL_BUNDLE_FILES: Set[str] = set(DATA_FILES + METADATA_FILES)

# Security and archive decompression limits
MAX_BUNDLE_ENTRIES = 50
MAX_SINGLE_FILE_BYTES = 50 * 1024 * 1024       # 50 MB per member
MAX_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB total archive payload


def canonical_json_dumps(data: Any) -> str:
    """
    Serialize Python data to deterministic, canonical JSON.
    Uses indent=2, sort_keys=True, and utf-8 compatible representation.
    """
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False)


def canonical_json_loads(raw: str) -> Any:
    """
    Deserialize JSON string.
    """
    return json.loads(raw)
