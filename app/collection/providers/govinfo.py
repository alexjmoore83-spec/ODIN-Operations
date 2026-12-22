"""
GovInfo Public Government Publications Collection Provider.
Discovers public government publications (Federal Register, Congressional Record,
hearings, public laws) via public GovInfo RSS feeds and search catalogs.
Zero API key required; official US Government public documents.
"""

from typing import Dict, Any, List, Optional
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.collection.security import parse_xml_safely, MalformedXMLError
from app.core.logging import get_logger

logger = get_logger("collection.providers.govinfo")


class GovInfoProvider(CollectionProvider):
    """
    Public GovInfo collector.
    Operates without API keys using official public collection feeds:
    Federal Register, Congressional Record, Public Laws, and Hearings.
    """

    FEEDS = {
        "fr": "https://www.govinfo.gov/rss/fr.xml",  # Federal Register
        "crec": "https://www.govinfo.gov/rss/crec.xml",  # Congressional Record
        "plaw": "https://www.govinfo.gov/rss/plaw.xml",  # Public Laws
        "chrg": "https://www.govinfo.gov/rss/chrg.xml",  # Hearings
    }

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="govinfo",
            provider_name="GovInfo Publications",
            source_type="government",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"www.govinfo.gov"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        target_feed = params.get("collection", "fr")
        feed_url = self.FEEDS.get(target_feed, self.FEEDS["fr"])

        xml_bytes = self._http_get(feed_url)
        return self.parse_feed(xml_bytes, query=query, collection_tag=target_feed)

    def parse_feed(
        self, xml_bytes: bytes, query: Optional[str] = None, collection_tag: str = "fr"
    ) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            root = parse_xml_safely(xml_bytes)
        except MalformedXMLError as e:
            logger.warning(f"Failed to parse GovInfo XML: {e}")
            return items

        channel = root.find("channel")
        if channel is None:
            return items

        terms = [t.lower().strip() for t in (query or "").split() if t.strip()]

        for item_node in channel.findall("item"):
            item = self.normalize(item_node, query=query)
            if item:
                # If query specified, match terms against title/snippet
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

        title = title_el.text.strip() if title_el is not None and title_el.text else "Untitled Publication"
        link = normalize_url(link_el.text if link_el is not None and link_el.text else None)
        pub_dt = parse_datetime_to_utc(pubdate_el.text if pubdate_el is not None else None)
        snippet = clean_html_text(desc_el.text if desc_el is not None and desc_el.text else "")
        ext_id = guid_el.text if guid_el is not None and guid_el.text else link

        return CollectionItem(
            source="U.S. Government Publishing Office (GovInfo)",
            source_type="government",
            platform="GovInfo",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://www.govinfo.gov",
            item_url=link,
            title=title,
            author="U.S. Government",
            published_at=pub_dt,
            content=None,
            snippet=snippet,
            raw_metadata={"package_id": ext_id},
            collection_method="official_rss_feed",
            external_id=ext_id,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "federal_register": True,
            "congressional_record": True,
            "public_laws": True,
            "hearings": True,
            "keyword_search": True,
            "requires_auth": False,
        }
