"""
World Bank Open Data Collection Provider.
Discovers global economic, trade, infrastructure, and development metrics.
Zero API key required; open public international development API.
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.worldbank")


class WorldBankProvider(CollectionProvider):
    """
    Public World Bank Open Data Provider.
    Queries international indicators (trade, maritime logistics, energy, GDP) without credentials.
    """

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="worldbank",
            provider_name="World Bank Open Data",
            source_type="development_economics",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"api.worldbank.org"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        per_page = min(int(params.get("per_page", 30)), 50)
        url = f"https://api.worldbank.org/v2/indicator?format=json&per_page={per_page}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse World Bank JSON: {e}")
            return items

        # World Bank API returns: [page_metadata, [items...]]
        if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
            return items

        terms = [t.lower().strip() for t in (query or "").split() if t.strip()]

        for ind in data[1]:
            item = self.normalize(ind, query=query)
            if item:
                if terms:
                    text_to_search = f"{item.title or ''} {item.snippet or ''}".lower()
                    if not any(t in text_to_search for t in terms):
                        continue
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        indicator_id = raw_record.get("id") or ""
        name = raw_record.get("name") or "World Bank Indicator"
        note = raw_record.get("sourceNote") or ""
        source_org = raw_record.get("sourceOrganization") or "World Bank Group"

        snippet = clean_html_text(note[:260] + "..." if len(note) > 260 else note)
        item_url = f"https://data.worldbank.org/indicator/{indicator_id}" if indicator_id else "https://data.worldbank.org"

        return CollectionItem(
            source="The World Bank Group",
            source_type="development_economics",
            platform="World Bank",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://data.worldbank.org",
            item_url=item_url,
            title=f"World Bank: {name} [{indicator_id}]",
            author=source_org,
            published_at=datetime.now(timezone.utc),
            content=None,
            snippet=snippet or "World Bank global development indicator record.",
            raw_metadata={
                "indicator_id": indicator_id,
                "sourceOrganization": source_org,
            },
            collection_method="open_data_api",
            external_id=indicator_id,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "economic_indicators": True,
            "global_development": True,
            "country_metrics": True,
            "requires_auth": False,
        }
