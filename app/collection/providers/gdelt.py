"""
GDELT 2.0 Document API Collection Provider.
Discovers global media coverage, multi-lingual publication dates, and source domains.
Free, unauthenticated, zero-key public global event monitoring.
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.gdelt")


class GDELTProvider(CollectionProvider):
    """
    Public GDELT 2.0 Doc API collector.
    Enables global media monitoring across news domains without API keys.
    """

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="gdelt",
            provider_name="GDELT Global News",
            source_type="news",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"api.gdeltproject.org"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        max_records = min(int(params.get("maxrecords", 50)), 100)
        mode = params.get("mode", "ArtList")

        # Build query string
        q_parts = [query.strip()]
        if params.get("domain"):
            q_parts.append(f"domain:{params['domain']}")
        if params.get("sourcecountry"):
            q_parts.append(f"sourcecountry:{params['sourcecountry']}")

        full_q = " ".join(q_parts)
        query_encoded = urllib.parse.quote(full_q)

        url = f"https://api.gdeltproject.org/api/v2/doc/doc?query={query_encoded}&mode={mode}&maxrecords={max_records}&format=json"

        if params.get("startdatetime"):
            url += f"&startdatetime={params['startdatetime']}"
        if params.get("enddatetime"):
            url += f"&enddatetime={params['enddatetime']}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse GDELT JSON: {e}")
            return items

        articles = data.get("articles", [])
        if not isinstance(articles, list):
            return items

        for art in articles:
            item = self.normalize(art, query=query)
            if item:
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        url = normalize_url(raw_record.get("url"))
        title = raw_record.get("title") or "Untitled GDELT Record"
        domain = raw_record.get("domain") or "Unknown Publisher"
        seendate = raw_record.get("seendate")
        pub_dt = parse_datetime_to_utc(seendate)
        lang = raw_record.get("language", "English")
        country = raw_record.get("sourcecountry", "Global")

        snippet = f"Observed on {domain} ({country}). Language: {lang}."

        return CollectionItem(
            source=domain,
            source_type="news",
            platform="GDELT",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url=f"https://{domain}" if not domain.startswith("http") else domain,
            item_url=url,
            title=title,
            author=domain,
            published_at=pub_dt,
            content=None,  # Full text not in GDELT doc API; never fabricate
            snippet=snippet,
            raw_metadata={
                "domain": domain,
                "language": lang,
                "sourcecountry": country,
                "seendate": seendate,
            },
            collection_method="api_discovery",
            external_id=url,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "keyword_search": True,
            "phrase_search": True,
            "domain_filter": True,
            "date_range": True,
            "requires_auth": False,
        }
