"""
Common Crawl Index Collection Provider.
Discovers archived crawl records from open Common Crawl CDX index endpoints.
Zero API key required; metadata and crawl index records only (never downloads bulk WARC corpus).
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.commoncrawl")


class CommonCrawlProvider(CollectionProvider):
    """
    Public Common Crawl Index Search Provider.
    Discovers web crawl metadata across Common Crawl monthly releases.
    Strictly index/metadata discovery only.
    """

    DEFAULT_INDEX = "CC-MAIN-2024-10-index"

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="commoncrawl",
            provider_name="Common Crawl Index",
            source_type="web_archive_index",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"index.commoncrawl.org"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        limit = min(int(params.get("limit", 20)), 50)
        index_id = params.get("index", self.DEFAULT_INDEX)
        target_url = query.strip()

        encoded_url = urllib.parse.quote(target_url)
        url = f"https://index.commoncrawl.org/{index_id}?url={encoded_url}&output=json&limit={limit}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        # Common Crawl outputs newline-delimited JSON (JSON Lines) or JSON array
        lines = raw_bytes.decode("utf-8", errors="replace").strip().splitlines()
        for line in lines:
            line_clean = line.strip()
            if not line_clean:
                continue
            try:
                rec = json.loads(line_clean)
                item = self.normalize(rec, query=query)
                if item:
                    items.append(item)
            except Exception:
                continue

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        url = normalize_url(raw_record.get("url"))
        ts_str = str(raw_record.get("timestamp") or "")
        pub_dt = parse_datetime_to_utc(ts_str)
        digest = raw_record.get("digest") or "unknown"
        filename = raw_record.get("filename") or ""
        mime = raw_record.get("mime") or "text/html"

        title = f"Common Crawl Index: {url} [{ts_str}]"
        snippet = (
            f"Common Crawl index observation on {ts_str}. "
            f"WARC segment: {filename}. SHA1 digest: {digest}, MIME: {mime}."
        )

        return CollectionItem(
            source="Common Crawl Foundation",
            source_type="web_archive_index",
            platform="Common Crawl",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://commoncrawl.org",
            item_url=url,
            title=title,
            author="Common Crawl Indexer",
            published_at=pub_dt,
            content=None,
            snippet=snippet,
            raw_metadata={
                "warc_filename": filename,
                "offset": raw_record.get("offset"),
                "length": raw_record.get("length"),
                "digest": digest,
            },
            collection_method="cdx_index_search",
            external_id=digest,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "web_archive_index": True,
            "domain_lookup": True,
            "metadata_only": True,
            "requires_auth": False,
        }
