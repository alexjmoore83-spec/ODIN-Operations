"""
Wayback Machine CDX Index Collection Provider.
Discovers historical web captures from the Internet Archive CDX server.
Zero API key required; historical verification and archived source discovery.
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.wayback")


class WaybackProvider(CollectionProvider):
    """
    Public Wayback Machine CDX API Collector.
    Discovers historical captures of domains or specific URLs.
    Explicitly flags findings as historical records (not current operational state).
    """

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="wayback",
            provider_name="Wayback Machine CDX",
            source_type="web_archive",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"web.archive.org"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        limit = min(int(params.get("limit", 20)), 50)
        target_url = query.strip()

        # CDX URL query
        encoded_url = urllib.parse.quote(target_url)
        url = f"https://web.archive.org/cdx/search/cdx?url={encoded_url}&output=json&limit={limit}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse Wayback CDX JSON: {e}")
            return items

        if not isinstance(data, list) or len(data) < 2:
            return items

        # First row is headers: ["urlkey", "timestamp", "original", "mimetype", "statuscode", "digest", "length"]
        headers = [h.lower() for h in data[0]]
        for row in data[1:]:
            if isinstance(row, list) and len(row) == len(headers):
                record = dict(zip(headers, row))
                item = self.normalize(record, query=query)
                if item:
                    items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        original = raw_record.get("original") or ""
        ts_str = str(raw_record.get("timestamp") or "")
        pub_dt = parse_datetime_to_utc(ts_str)

        digest = raw_record.get("digest") or "unknown"
        mime = raw_record.get("mimetype") or "unknown"
        status = raw_record.get("statuscode") or "200"

        # Wayback snapshot URL
        snapshot_url = f"https://web.archive.org/web/{ts_str}/{original}" if ts_str and original else None

        title = f"Archived Snapshot: {original} [{ts_str}]"
        snippet = (
            f"Historical archived capture preserved by Internet Archive on {ts_str}. "
            f"HTTP status: {status}, MIME: {mime}, SHA1 digest: {digest}."
        )

        return CollectionItem(
            source="Internet Archive Wayback Machine",
            source_type="web_archive",
            platform="Wayback Machine",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://web.archive.org",
            item_url=snapshot_url or original,
            title=title,
            author="Internet Archive",
            published_at=pub_dt,
            content=None,
            snippet=snippet,
            raw_metadata={
                "original_url": original,
                "capture_timestamp": ts_str,
                "digest": digest,
                "mimetype": mime,
                "statuscode": status,
                "historical_capture": True,
            },
            collection_method="cdx_index_search",
            external_id=digest,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "historical_archive_lookup": True,
            "cdx_indexing": True,
            "digest_lookup": True,
            "requires_auth": False,
        }
