"""
NASA Technical Reports & Research Collection Provider.
Discovers public aerospace, earth observation, satellite telemetry, and research reports
from the NASA Technical Reports Server (NTRS) and public feeds.
Zero API key required; open public research endpoints.
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.nasa")


class NASAProvider(CollectionProvider):
    """
    Public NASA Technical Reports Server (NTRS) Provider.
    Queries technical publications, satellite reports, and open NASA scientific literature.
    """

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="nasa",
            provider_name="NASA Technical Reports",
            source_type="aerospace_scientific",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"ntrs.nasa.gov"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        encoded_q = urllib.parse.quote(query.strip())
        url = f"https://ntrs.nasa.gov/api/citations/search?q={encoded_q}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse NASA NTRS JSON: {e}")
            return items

        results = data.get("results", [])
        if not isinstance(results, list):
            return items

        for res in results:
            item = self.normalize(res, query=query)
            if item:
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        title = raw_record.get("title") or "Untitled NASA Report"
        record_id = raw_record.get("id") or str(raw_record.get("recordId", ""))

        abstract = raw_record.get("abstract") or raw_record.get("description") or ""
        snippet = clean_html_text(abstract[:280] + "..." if len(abstract) > 280 else abstract)

        pub_date_str = raw_record.get("publicationDate") or raw_record.get("created")
        pub_dt = parse_datetime_to_utc(pub_date_str)

        # Build NTRS link
        item_url = f"https://ntrs.nasa.gov/citations/{record_id}" if record_id else "https://ntrs.nasa.gov"

        author = "NASA"
        author_list = raw_record.get("authorAffiliations", [])
        if isinstance(author_list, list) and author_list:
            first_auth = author_list[0].get("meta", {}).get("author", {}).get("name")
            if first_auth:
                author = first_auth

        return CollectionItem(
            source="National Aeronautics and Space Administration (NASA)",
            source_type="aerospace_scientific",
            platform="NASA NTRS",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://ntrs.nasa.gov",
            item_url=item_url,
            title=title,
            author=author,
            published_at=pub_dt,
            content=None,
            snippet=snippet or "NASA technical report citation.",
            raw_metadata={"record_id": record_id},
            collection_method="ntrs_api_search",
            external_id=str(record_id),
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "technical_reports": True,
            "keyword_search": True,
            "scientific_literature": True,
            "requires_auth": False,
        }
