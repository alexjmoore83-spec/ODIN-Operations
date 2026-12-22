"""
Optional and Restricted Social Media Connectors.
Provides modular interfaces for platforms that do NOT satisfy the zero-account/no-key policy:
X/Twitter, Reddit, Telegram, Facebook, Instagram, LinkedIn, and TikTok.

Explicitly strictly complies with source policy:
- No unauthorized scraping
- No login automation
- No bypassing paywalls or CAPTCHAs
- Marked as AUTH_REQUIRED / FUTURE connector until official authorized API access is configured.
"""

from typing import Dict, Any, List, Optional
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem, ProviderHealth, ProviderStatus
from app.core.logging import get_logger

logger = get_logger("collection.providers.optional_connectors")


class RestrictedSocialConnector(CollectionProvider):
    """
    Base class for connectors requiring official developer authentication.
    Does not scrape around access controls.
    """

    def __init__(self, platform_key: str, platform_name: str):
        super().__init__(
            provider_key=platform_key,
            provider_name=platform_name,
            source_type="restricted_social",
            unauthenticated_capable=False,
            rate_limit_interval_sec=2.0,
            timeout_sec=5.0,
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        logger.info(
            f"Provider '{self.provider_name}' requires authorized API credentials. Public scraping prohibited."
        )
        return []

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        return None

    def health_check(self) -> ProviderHealth:
        return ProviderHealth(
            provider_key=self.provider_key,
            provider_name=self.provider_name,
            status=ProviderStatus.AUTH_REQUIRED,
            unauthenticated_capable=False,
            message="Authorized API credentials required; public unauthenticated access not supported.",
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "status": "OPTIONAL_CONNECTOR",
            "requires_auth": True,
            "scraping_allowed": False,
        }


class XTwitterConnector(RestrictedSocialConnector):
    def __init__(self):
        super().__init__("x_twitter", "X / Twitter (API v2)")


class RedditConnector(RestrictedSocialConnector):
    def __init__(self):
        super().__init__("reddit", "Reddit (OAuth API)")


class TelegramConnector(RestrictedSocialConnector):
    def __init__(self):
        super().__init__("telegram", "Telegram (MTProto / Bot API)")


class FacebookConnector(RestrictedSocialConnector):
    def __init__(self):
        super().__init__("facebook", "Facebook (Graph API)")


class InstagramConnector(RestrictedSocialConnector):
    def __init__(self):
        super().__init__("instagram", "Instagram (Graph API)")


class LinkedInConnector(RestrictedSocialConnector):
    def __init__(self):
        super().__init__("linkedin", "LinkedIn (Marketing Developer API)")


class TikTokConnector(RestrictedSocialConnector):
    def __init__(self):
        super().__init__("tiktok", "TikTok (Research API)")
