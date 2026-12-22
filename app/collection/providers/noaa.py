"""
NOAA Weather and Maritime Hazards Collection Provider.
Discovers public weather, marine hazard, and environmental alerts from the US National Weather Service.
Zero API key required; open public REST API.
"""

from typing import Dict, Any, List, Optional
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, clean_html_text, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.noaa")


class NOAAProvider(CollectionProvider):
    """
    Public NOAA / National Weather Service API Collector.
    Discovers active environmental, marine, coastal, and meteorological advisories.
    """

    def __init__(self, rate_limit_interval_sec: float = 1.0, timeout_sec: float = 8.0):
        super().__init__(
            provider_key="noaa",
            provider_name="NOAA Environmental Alerts",
            source_type="environmental",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"api.weather.gov"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        limit = min(int(params.get("limit", 20)), 50)
        url = f"https://api.weather.gov/alerts/active?limit={limit}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse NOAA JSON: {e}")
            return items

        features = data.get("features", [])
        if not isinstance(features, list):
            return items

        terms = [t.lower().strip() for t in (query or "").split() if t.strip()]

        for feat in features:
            item = self.normalize(feat, query=query)
            if item:
                # If query specified, match terms against title, snippet, or areaDesc
                if terms:
                    text_to_search = f"{item.title or ''} {item.snippet or ''}".lower()
                    if not any(t in text_to_search for t in terms):
                        continue
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        props = raw_record.get("properties", {})
        event = props.get("event") or "Weather Advisory"
        headline = props.get("headline") or event
        area = props.get("areaDesc") or "Coastal / Regional Zone"
        severity = props.get("severity") or "Unknown"
        urgency = props.get("urgency") or "Unknown"

        effective_str = props.get("effective") or props.get("onset") or props.get("sent")
        pub_dt = parse_datetime_to_utc(effective_str)

        description = props.get("description") or ""
        snippet = f"[{severity.upper()}] {area}. {description[:220]}..." if description else f"[{severity.upper()}] {area}."

        alert_id = raw_record.get("id") or props.get("id") or ""
        link = normalize_url(alert_id) or "https://api.weather.gov/alerts"

        title = f"NOAA {event}: {area[:40]}"

        return CollectionItem(
            source="National Oceanic and Atmospheric Administration (NOAA)",
            source_type="environmental",
            platform="NOAA",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://weather.gov",
            item_url=link,
            title=title,
            author="National Weather Service",
            published_at=pub_dt,
            content=None,
            snippet=clean_html_text(snippet),
            raw_metadata={
                "event": event,
                "severity": severity,
                "urgency": urgency,
                "areaDesc": area,
            },
            collection_method="api_discovery",
            external_id=alert_id,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "environmental_alerts": True,
            "marine_hazards": True,
            "meteorological_data": True,
            "requires_auth": False,
        }
