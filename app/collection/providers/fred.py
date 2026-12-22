"""
Federal Reserve Economic Data (FRED) Collection Provider.
Discovers public macroeconomic series, indices, and financial research.
Supports public unauthenticated economic feeds; flags authenticated REST endpoints as optional.
"""

from typing import Dict, Any, List, Optional
import os
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.collection.security import parse_xml_safely, MalformedXMLError, SSRFSecurityError
from app.core.logging import get_logger
import urllib.parse

logger = get_logger("collection.providers.fred")


class FREDProvider(CollectionProvider):
    """
    FRED Economic Data Collector.
    Operates in public mode using St. Louis Fed open research feeds.
    If full API key is configured, supports series lookups; otherwise marks REST API as optional.
    """

    PUBLIC_FEED_URL = "https://research.stlouisfed.org/rss/pageone.xml"
    # Fixed St. Louis Fed hosts. Arbitrary feed URLs are NOT accepted here: direct arbitrary
    # feed collection is governed by policies.DIRECT_FEED_COLLECTION_ENABLED via the rss provider.
    ALLOWED_FEED_HOSTS = {"research.stlouisfed.org", "fred.stlouisfed.org"}

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        api_key = os.environ.get("FRED_API_KEY", "").strip()
        super().__init__(
            provider_key="fred",
            provider_name="FRED Economic Data",
            source_type="economic",
            unauthenticated_capable=True,  # Capable via public research releases
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains=set(self.ALLOWED_FEED_HOSTS),
        )
        self.api_key = api_key

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        feed_url = params.get("feed_url") or self.PUBLIC_FEED_URL
        self._enforce_feed_policy(feed_url)

        xml_bytes = self._http_get(feed_url)
        return self.parse_feed(xml_bytes, query=query)

    def _enforce_feed_policy(self, feed_url: str) -> None:
        """Reject caller-supplied feed URLs outside the fixed St. Louis Fed hosts (HTTPS only)."""
        try:
            parsed = urllib.parse.urlsplit(str(feed_url).strip())
        except Exception:
            raise SSRFSecurityError("FRED feed_url is malformed.")
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() != "https" or host not in self.ALLOWED_FEED_HOSTS:
            raise SSRFSecurityError(
                "FRED provider only collects from approved St. Louis Fed HTTPS feeds; arbitrary feed_url "
                "values are refused (direct arbitrary feed collection is governed by "
                "DIRECT_FEED_COLLECTION_ENABLED and the generic rss provider)."
            )

    def parse_feed(self, xml_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            root = parse_xml_safely(xml_bytes)
        except MalformedXMLError as e:
            logger.warning(f"Failed to parse FRED XML: {e}")
            return items

        channel = root.find("channel")
        if channel is None:
            return items

        terms = [t.lower().strip() for t in (query or "").split() if t.strip()]

        for item_node in channel.findall("item"):
            item = self.normalize(item_node, query=query)
            if item:
                if terms:
                    text_to_search = f"{item.title or ''} {item.snippet or ''}".lower()
                    if not any(t in text_to_search for t in terms):
                        continue
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, ET.Element):
            return None

        title_el = raw_record.find("title")
        link_el = raw_record.find("link")
        pubdate_el = raw_record.find("pubDate")
        desc_el = raw_record.find("description")
        guid_el = raw_record.find("guid")

        title = title_el.text.strip() if title_el is not None and title_el.text else "FRED Economic Release"
        link = normalize_url(link_el.text if link_el is not None and link_el.text else None) or "https://fred.stlouisfed.org"
        pub_dt = parse_datetime_to_utc(pubdate_el.text if pubdate_el is not None else None)
        snippet = clean_html_text(desc_el.text if desc_el is not None and desc_el.text else "")
        ext_id = guid_el.text if guid_el is not None and guid_el.text else link

        return CollectionItem(
            source="Federal Reserve Bank of St. Louis (FRED)",
            source_type="economic",
            platform="FRED",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://fred.stlouisfed.org",
            item_url=link,
            title=title,
            author="Federal Reserve Bank of St. Louis",
            published_at=pub_dt,
            content=None,
            snippet=snippet or "Federal Reserve economic research publication.",
            raw_metadata={"public_feed": True, "api_key_configured": bool(self.api_key)},
            collection_method="economic_feed_discovery",
            external_id=ext_id,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "economic_indicators": True,
            "public_research_feed": True,
            "rest_api_optional": True,
            "requires_auth": False,
        }
