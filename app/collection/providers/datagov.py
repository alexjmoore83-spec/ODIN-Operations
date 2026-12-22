"""
Data.gov Catalog Discovery Collection Provider.
Discovers public datasets from the US Federal Data.gov CKAN catalog.
Zero API key required; metadata discovery only (never downloads bulk corpora automatically).
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.datagov")


class DataGovProvider(CollectionProvider):
    """
    Public Data.gov CKAN Catalog Search Provider.
    Queries open federal datasets, indexing title, organization, metadata, and resource URLs.
    """

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="datagov",
            provider_name="Data.gov Catalog",
            source_type="dataset_catalog",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"catalog.data.gov"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        rows = min(int(params.get("rows", 20)), 50)
        encoded_q = urllib.parse.quote(query.strip())
        url = f"https://catalog.data.gov/api/3/action/package_search?q={encoded_q}&rows={rows}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse Data.gov JSON: {e}")
            return items

        result = data.get("result", {})
        results = result.get("results", [])
        if not isinstance(results, list):
            return items

        for pkg in results:
            item = self.normalize(pkg, query=query)
            if item:
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        title = raw_record.get("title") or raw_record.get("name") or "Untitled Dataset"
        name = raw_record.get("name", "")
        item_url = f"https://catalog.data.gov/dataset/{name}" if name else None

        org = raw_record.get("organization", {})
        org_title = org.get("title") if isinstance(org, dict) else "Data.gov"
        author = raw_record.get("author") or org_title or "Federal Agency"

        pub_dt = parse_datetime_to_utc(
            raw_record.get("metadata_modified") or raw_record.get("metadata_created")
        )

        notes = raw_record.get("notes") or ""
        snippet = notes[:300] + "..." if len(notes) > 300 else notes

        # Collect available public resource format links
        resources = raw_record.get("resources", [])
        resource_links = []
        if isinstance(resources, list):
            for res in resources[:5]:
                if isinstance(res, dict) and res.get("url"):
                    resource_links.append({
                        "format": res.get("format", "unknown"),
                        "name": res.get("name", "resource"),
                        "url": res.get("url"),
                    })

        return CollectionItem(
            source=org_title,
            source_type="dataset_catalog",
            platform="Data.gov",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://catalog.data.gov",
            item_url=item_url,
            title=title,
            author=author,
            published_at=pub_dt,
            content=None,  # Do not download massive dataset corpus, metadata only
            snippet=snippet or "Federal public open dataset catalogue entry.",
            raw_metadata={
                "dataset_name": name,
                "organization": org_title,
                "resources_available": resource_links,
            },
            collection_method="ckan_catalog_search",
            external_id=raw_record.get("id") or name,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "dataset_discovery": True,
            "keyword_search": True,
            "metadata_only": True,
            "ckan_api": True,
            "requires_auth": False,
        }
