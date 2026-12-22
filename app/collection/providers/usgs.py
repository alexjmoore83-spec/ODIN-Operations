"""
USGS ScienceBase Catalog Collection Provider.
Discovers public geological, spatial, and scientific research datasets from the USGS.
Zero API key required; open public ScienceBase REST catalog.
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.usgs")


class USGSProvider(CollectionProvider):
    """
    Public USGS ScienceBase Catalog Search Provider.
    Queries geological surveys, maritime bathymetry, seismic reports, and scientific items.
    """

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="usgs",
            provider_name="USGS ScienceBase",
            source_type="scientific",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"www.sciencebase.gov"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        max_items = min(int(params.get("max", 20)), 50)
        encoded_q = urllib.parse.quote(query.strip())
        url = f"https://www.sciencebase.gov/catalog/items?q={encoded_q}&format=json&max={max_items}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse USGS JSON: {e}")
            return items

        item_list = data.get("items", [])
        if not isinstance(item_list, list):
            return items

        for it in item_list:
            item = self.normalize(it, query=query)
            if item:
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        title = raw_record.get("title") or "Untitled USGS Record"
        item_id = raw_record.get("id") or ""
        link_obj = raw_record.get("link", {})
        item_url = None
        if isinstance(link_obj, dict):
            item_url = normalize_url(link_obj.get("url"))
        if not item_url and item_id:
            item_url = f"https://www.sciencebase.gov/catalog/item/{item_id}"

        summary = raw_record.get("summary") or ""
        snippet = clean_html_text(summary[:250] + "..." if len(summary) > 250 else summary)

        # Dates array
        pub_dt = None
        dates = raw_record.get("dates", [])
        if isinstance(dates, list) and dates:
            for d_entry in dates:
                if isinstance(d_entry, dict) and d_entry.get("dateString"):
                    pub_dt = parse_datetime_to_utc(d_entry["dateString"])
                    break

        return CollectionItem(
            source="U.S. Geological Survey (USGS)",
            source_type="scientific",
            platform="USGS ScienceBase",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://www.sciencebase.gov",
            item_url=item_url,
            title=title,
            author="U.S. Geological Survey",
            published_at=pub_dt,
            content=None,
            snippet=snippet or "USGS scientific repository catalog entry.",
            raw_metadata={"item_id": item_id, "has_children": raw_record.get("hasChildren")},
            collection_method="sciencebase_catalog_search",
            external_id=item_id,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "scientific_catalog": True,
            "keyword_search": True,
            "metadata_only": True,
            "requires_auth": False,
        }
