"""
Generic RSS & Atom Collection Provider.
Reusable feed collector supporting any valid public RSS 2.0 or Atom feed.
Allows new public feeds to be added dynamically without writing code.
"""

from typing import Dict, Any, List, Optional
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.collection.policies import DIRECT_FEED_COLLECTION_ENABLED
from app.collection.security import validate_xml_safety, SSRFSecurityError, XMLSecurityError
from app.core.logging import get_logger

logger = get_logger("collection.providers.rss")


class GenericRSSProvider(CollectionProvider):
    """
    Reusable RSS and Atom feed collector.
    Supports keyword filtering and dynamic feed endpoint injection.
    """

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="rss",
            provider_name="Generic RSS / Atom",
            source_type="feed",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        feed_url = params.get("feed_url")
        if not feed_url:
            if query and (query.startswith("http://") or query.startswith("https://")):
                feed_url = query.strip()
            else:
                logger.info("GenericRSSProvider discover invoked without feed_url parameter.")
                return []

        # Enforce direct feed collection security policy
        allow_direct = params.get("allow_direct_feed", False) or DIRECT_FEED_COLLECTION_ENABLED
        if not allow_direct:
            raise SSRFSecurityError(
                "Direct arbitrary public RSS/Atom feed collection is disabled by default for security "
                "(defusedxml is not installed and arbitrary-host requests are restricted). "
                "Use approved public collectors (e.g. Google News RSS) or explicitly enable direct collection."
            )

        xml_bytes = self._http_get(feed_url)
        filter_query = None if (query and (query.startswith("http") or query.strip() == "*")) else query
        return self.parse_feed(xml_bytes, feed_url=feed_url, query=filter_query)

    def parse_feed(
        self, xml_bytes: bytes, feed_url: Optional[str] = None, query: Optional[str] = None
    ) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            # Validate XML safety against entity expansion, DTDs, and deep nesting
            validate_xml_safety(xml_bytes)
            root = ET.fromstring(xml_bytes)
        except Exception as e:
            logger.warning(f"Failed to parse RSS/Atom XML: {e}")
            raise ValueError(f"Malformed or unsafe RSS/Atom XML content: {e}") from e

        tag_name = root.tag.lower()
        if "feed" in tag_name:
            # Atom Feed
            items = self._parse_atom(root, feed_url=feed_url, query=query)
        else:
            # RSS 2.0 Feed
            items = self._parse_rss(root, feed_url=feed_url, query=query)

        # Apply keyword/phrase filter if query is provided and not wildcard
        if query and query.strip() and query.strip() != "*":
            terms = [t.lower().strip() for t in query.split() if t.strip()]
            filtered = []
            for it in items:
                text_to_search = f"{it.title or ''} {it.snippet or ''}".lower()
                if any(t in text_to_search for t in terms):
                    filtered.append(it)
            return filtered

        return items

    def _parse_rss(
        self, root: ET.Element, feed_url: Optional[str], query: Optional[str]
    ) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        channel = root.find("channel")
        if channel is None:
            return items

        feed_title_el = channel.find("title")
        feed_title = feed_title_el.text.strip() if feed_title_el is not None and feed_title_el.text else "RSS Feed"

        for item_node in channel.findall("item"):
            item = self.normalize(item_node, query=query)
            if item:
                if feed_title and item.source == "RSS Source":
                    item.source = feed_title
                if feed_url:
                    item.source_url = feed_url
                    if not item.raw_metadata:
                        item.raw_metadata = {}
                    item.raw_metadata["feed_url"] = feed_url
                items.append(item)

        return items

    def _parse_atom(
        self, root: ET.Element, feed_url: Optional[str], query: Optional[str]
    ) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        ns = {"atom": "http://www.w3.org/2005/Atom"}

        title_el = root.find("atom:title", ns)
        if title_el is None:
            title_el = root.find("title")
        feed_title = title_el.text.strip() if title_el is not None and title_el.text else "Atom Feed"

        entries = root.findall("atom:entry", ns)
        if not entries:
            entries = root.findall("entry")

        for entry in entries:
            t_el = entry.find("atom:title", ns)
            if t_el is None:
                t_el = entry.find("title")
            title = t_el.text.strip() if t_el is not None and t_el.text else "Untitled Entry"

            link_el = entry.find("atom:link", ns)
            if link_el is None:
                link_el = entry.find("link")
            link = None
            if link_el is not None:
                link = normalize_url(link_el.attrib.get("href") or link_el.text)

            pub_el = entry.find("atom:published", ns)
            if pub_el is None:
                pub_el = entry.find("published")
            if pub_el is None:
                pub_el = entry.find("atom:updated", ns)
            if pub_el is None:
                pub_el = entry.find("updated")
            pub_dt = parse_datetime_to_utc(pub_el.text if pub_el is not None else None)

            sum_el = entry.find("atom:summary", ns)
            if sum_el is None:
                sum_el = entry.find("summary")
            if sum_el is None:
                sum_el = entry.find("atom:content", ns)
            if sum_el is None:
                sum_el = entry.find("content")
            snippet = clean_html_text(sum_el.text if sum_el is not None and sum_el.text else "")

            author_el = entry.find("atom:author/atom:name", ns)
            if author_el is None:
                author_el = entry.find("author/name")
            author = author_el.text.strip() if author_el is not None and author_el.text else feed_title

            id_el = entry.find("atom:id", ns)
            if id_el is None:
                id_el = entry.find("id")
            ext_id = id_el.text if id_el is not None and id_el.text else link

            items.append(
                CollectionItem(
                    source=feed_title,
                    source_type="feed",
                    platform="Generic RSS",
                    collection_provider=self.provider_key,
                    collected_at=datetime.now(timezone.utc),
                    source_url=feed_url or link,
                    item_url=link,
                    title=title,
                    author=author,
                    published_at=pub_dt,
                    content=None,
                    snippet=snippet,
                    raw_metadata={"feed_type": "atom", "feed_url": feed_url},
                    collection_method="feed_polling",
                    external_id=ext_id,
                    query=query,
                )
            )

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, ET.Element):
            return None

        title_el = raw_record.find("title")
        link_el = raw_record.find("link")
        pubdate_el = raw_record.find("pubDate")
        desc_el = raw_record.find("description")
        author_el = raw_record.find("author")
        if author_el is None:
            author_el = raw_record.find("{http://purl.org/dc/elements/1.1/}creator")

        title = title_el.text.strip() if title_el is not None and title_el.text else "Untitled Item"
        link = normalize_url(link_el.text if link_el is not None and link_el.text else None)
        pub_dt = parse_datetime_to_utc(pubdate_el.text if pubdate_el is not None else None)
        snippet = clean_html_text(desc_el.text if desc_el is not None and desc_el.text else "")
        author = author_el.text.strip() if author_el is not None and author_el.text else "unknown"

        guid_el = raw_record.find("guid")
        ext_id = guid_el.text if guid_el is not None and guid_el.text else link

        return CollectionItem(
            source="RSS Source",
            source_type="feed",
            platform="Generic RSS",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url=link,
            item_url=link,
            title=title,
            author=author,
            published_at=pub_dt,
            content=None,
            snippet=snippet,
            raw_metadata={"feed_type": "rss_2.0"},
            collection_method="feed_polling",
            external_id=ext_id,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "feed_ingestion": True,
            "keyword_filter": True,
            "atom_support": True,
            "rss_support": True,
            "requires_auth": False,
        }
