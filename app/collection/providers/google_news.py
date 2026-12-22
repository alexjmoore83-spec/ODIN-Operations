"""
Google News RSS Collection Provider.
Discovers public news coverage using Google News unauthenticated RSS feeds.
Extracts original publisher names from RSS tags, preserving publisher provenance.
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.collection.security import parse_xml_safely, MalformedXMLError
from app.core.logging import get_logger

logger = get_logger("collection.providers.google_news")


class GoogleNewsProvider(CollectionProvider):
    """
    Public Google News RSS search collector.
    Free, zero-auth, unauthenticated index/discovery provider.
    """

    def __init__(self, rate_limit_interval_sec: float = 1.5, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="google_news",
            provider_name="Google News RSS",
            source_type="news",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"news.google.com"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        lang = params.get("hl", "en-US")
        country = params.get("gl", "US")
        ceid = params.get("ceid", f"{country}:{lang[:2]}")

        encoded_q = urllib.parse.quote(query.strip())
        q = urllib.parse.quote
        url = (
            f"https://news.google.com/rss/search?q={encoded_q}"
            f"&hl={q(str(lang), safe='-')}&gl={q(str(country), safe='')}&ceid={q(str(ceid), safe=':-')}"
        )

        xml_bytes = self._http_get(url)
        return self.parse_rss_feed(xml_bytes, query=query)

    def parse_rss_feed(self, xml_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        """Parse raw XML into normalized CollectionItem instances."""
        items: List[CollectionItem] = []
        try:
            # Entity/DTD/depth violations raise XMLSecurityError and are surfaced to the run audit.
            root = parse_xml_safely(xml_bytes)
        except MalformedXMLError as e:
            logger.warning(f"Failed to parse Google News RSS XML: {e}")
            return items

        # Channel items
        channel = root.find("channel")
        if channel is None:
            return items

        for item_node in channel.findall("item"):
            item = self.normalize(item_node, query=query)
            if item:
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, ET.Element):
            return None

        title_el = raw_record.find("title")
        link_el = raw_record.find("link")
        pubdate_el = raw_record.find("pubDate")
        desc_el = raw_record.find("description")
        source_el = raw_record.find("source")

        raw_title = title_el.text if title_el is not None and title_el.text else ""
        link = normalize_url(link_el.text if link_el is not None and link_el.text else None)
        pub_dt = parse_datetime_to_utc(pubdate_el.text if pubdate_el is not None else None)
        raw_desc = desc_el.text if desc_el is not None and desc_el.text else ""
        snippet = clean_html_text(raw_desc)

        # Extract true publisher name
        publisher = "Google News"
        source_url = None
        if source_el is not None and source_el.text:
            publisher = source_el.text.strip()
            source_url = source_el.attrib.get("url")
        elif " - " in raw_title:
            # Fallback title split "Headline - Publisher"
            parts = raw_title.rsplit(" - ", 1)
            raw_title = parts[0].strip()
            publisher = parts[1].strip()

        guid_el = raw_record.find("guid")
        external_id = guid_el.text if guid_el is not None and guid_el.text else link

        return CollectionItem(
            source=publisher,
            source_type="news",
            platform="Google News",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url=source_url or link,
            item_url=link,
            title=raw_title or "Untitled News Article",
            author=publisher,
            published_at=pub_dt,
            content=None,  # Full text not in RSS, never invent content
            snippet=snippet,
            raw_metadata={"raw_title": title_el.text if title_el is not None else ""},
            collection_method="rss_discovery",
            external_id=external_id,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "keyword_search": True,
            "phrase_search": True,
            "language_filter": True,
            "country_filter": True,
            "requires_auth": False,
            "feed_type": "rss_2.0",
        }
