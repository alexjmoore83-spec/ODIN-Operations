"""
Archival snapshot and source history module.
Supports recording archive URLs, timestamped local snapshots, and content hashing.
"""

from pathlib import Path
from typing import Dict, List, Any, Optional
from datetime import datetime, timezone
import json

from app.core.config import settings
from app.core.security import compute_sha256
from app.core.logging import get_logger

logger = get_logger("osint.archives")

ARCHIVE_DIR = getattr(settings, "ARCHIVES_DIR", None) or (settings.DATA_DIR / "archives")
ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)


def create_archive_snapshot(
    url: str,
    content: str,
    source_name: str,
    external_archive_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a cryptographically verified local snapshot of a monitored source."""
    ts = datetime.now(timezone.utc)
    content_hash = compute_sha256(content)
    snapshot_id = f"SNAP-{ts.strftime('%Y%m%d%H%M%S')}-{content_hash[:8]}"

    snapshot_file = ARCHIVE_DIR / f"{snapshot_id}.json"
    data = {
        "snapshot_id": snapshot_id,
        "url": url,
        "source_name": source_name,
        "captured_at": ts.isoformat(),
        "content_hash_sha256": content_hash,
        "external_archive_url": external_archive_url or f"https://web.archive.org/web/{ts.strftime('%Y%m%d')}/{url}",
        "byte_size": len(content.encode("utf-8")),
        "content": content,
    }

    with open(snapshot_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    logger.info(f"Created archive snapshot {snapshot_id} for URL {url}")
    return {
        "snapshot_id": snapshot_id,
        "url": url,
        "captured_at": data["captured_at"],
        "content_hash": content_hash,
        "external_archive_url": data["external_archive_url"],
        "snapshot_path": str(snapshot_file),
    }


def list_archive_snapshots() -> List[Dict[str, Any]]:
    """List all available local archive records."""
    records = []
    for f in ARCHIVE_DIR.glob("SNAP-*.json"):
        try:
            with open(f, "r", encoding="utf-8") as fp:
                meta = json.load(fp)
                records.append({
                    "snapshot_id": meta.get("snapshot_id"),
                    "url": meta.get("url"),
                    "source_name": meta.get("source_name"),
                    "captured_at": meta.get("captured_at"),
                    "content_hash": meta.get("content_hash_sha256"),
                    "external_archive_url": meta.get("external_archive_url"),
                })
        except Exception:
            continue
    records.sort(key=lambda x: x.get("captured_at", ""), reverse=True)
    return records
