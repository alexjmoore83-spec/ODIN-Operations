"""
Local visual-asset loader.

All imagery is bundled in ``app/ui/assets`` (hand-authored SVG, no external URLs, no tracking,
no network dependency). Assets are decorative: every caller must render correctly if an asset
is missing, so the loader returns an empty transparent image instead of raising.
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

ASSET_DIR = Path(__file__).resolve().parent / "assets"
_TRANSPARENT_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'


@lru_cache(maxsize=32)
def svg_data_uri(name: str) -> str:
    """Return a base64 data URI for a bundled SVG (safe for CSS url() and <img src>)."""
    safe_name = Path(name).name  # never allow path traversal
    path = ASSET_DIR / safe_name
    try:
        raw = path.read_bytes() if path.suffix == ".svg" else _TRANSPARENT_SVG.encode()
    except OSError:
        raw = _TRANSPARENT_SVG.encode()
    return "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")
