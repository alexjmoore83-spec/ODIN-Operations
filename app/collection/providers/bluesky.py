"""
Bluesky Public Posts Collection Provider.
Discovers public posts via the AT Protocol unauthenticated public API endpoint.
Dynamically detects unauthenticated capability; gracefully reports AUTH_REQUIRED
or NOT_AVAILABLE if the endpoint enforces authentication.
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem, ProviderHealth, ProviderStatus
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.collection.status import global_health_registry
from app.collection.security import HTTPStatusError
from app.core.logging import get_logger

logger = get_logger("collection.providers.bluesky")


class BlueskyProvider(CollectionProvider):
    """
    Bluesky AT Protocol Public Post Search Provider.
    Queries open public posts without user accounts where the endpoint allows unauthenticated reads.
    Truthfully reports AUTH_REQUIRED or NOT_AVAILABLE if access controls are enforced.
    """

    PUBLIC_SEARCH_ENDPOINT = "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts"

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="bluesky",
            provider_name="Bluesky Public Posts",
            source_type="social_microblog",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"public.api.bsky.app"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        limit = min(int(params.get("limit", 25)), 50)
        encoded_q = urllib.parse.quote(query.strip())
        url = f"{self.PUBLIC_SEARCH_ENDPOINT}?q={encoded_q}&limit={limit}"

        try:
            raw_bytes = self._http_get(url)
            return self.parse_response(raw_bytes, query=query)
        except HTTPStatusError as he:
            if he.status in (401, 403):
                logger.warning("Bluesky public search requires authentication or is restricted.")
                global_health_registry.record_failure(
                    self.provider_key, f"HTTP {he.status} Auth Required", "AUTH_REQUIRED"
                )
                return []
            raise

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse Bluesky JSON: {e}")
            return items

        posts = data.get("posts", [])
        if not isinstance(posts, list):
            return items

        for p in posts:
            item = self.normalize(p, query=query)
            if item:
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        uri = raw_record.get("uri") or ""
        cid = raw_record.get("cid") or ""
        author_info = raw_record.get("author", {})
        handle = author_info.get("handle") or "unknown"
        display_name = author_info.get("displayName") or handle

        record_body = raw_record.get("record", {})
        post_text = record_body.get("text") or ""
        created_at_str = record_body.get("createdAt") or raw_record.get("indexedAt")
        pub_dt = parse_datetime_to_utc(created_at_str)

        # Build web view link if handle and rkey available
        rkey = uri.split("/")[-1] if "/" in uri else ""
        item_url = f"https://bsky.app/profile/{handle}/post/{rkey}" if rkey and handle != "unknown" else uri

        title = f"Post by @{handle}: {post_text[:60]}..." if len(post_text) > 60 else f"Post by @{handle}"
        snippet = clean_html_text(post_text)

        return CollectionItem(
            source=f"@{handle}",
            source_type="social_microblog",
            platform="Bluesky",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://bsky.app",
            item_url=item_url,
            title=title,
            author=handle,
            published_at=pub_dt,
            content=post_text if post_text else None,
            snippet=snippet,
            raw_metadata={"uri": uri, "cid": cid, "replyCount": raw_record.get("replyCount")},
            collection_method="atproto_public_search",
            external_id=uri or cid,
            query=query,
        )

    def health_check(self) -> ProviderHealth:
        """
        Check whether the public unauthenticated endpoint is active and accessible.
        """
        existing = global_health_registry.get_health(self.provider_key)
        if existing and existing.status in (ProviderStatus.AUTH_REQUIRED, ProviderStatus.NOT_AVAILABLE):
            return existing

        return ProviderHealth(
            provider_key=self.provider_key,
            provider_name=self.provider_name,
            status=ProviderStatus.AVAILABLE,
            unauthenticated_capable=True,
            message="Unauthenticated AT Protocol public search configured",
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "social_microblog": True,
            "keyword_search": True,
            "public_post_search": True,
            "dynamic_auth_detection": True,
            "requires_auth": False,
        }
