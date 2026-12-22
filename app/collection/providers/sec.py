"""
SEC EDGAR Public Filings Collection Provider.
Discovers public corporate submissions and disclosures from the US SEC.
Zero API key required; enforces compliant User-Agent and strict rate limiting (<= 10 req/s).
"""

from typing import Dict, Any, List, Optional
import urllib.parse
import json
from datetime import datetime, timezone

from app.collection.base import CollectionProvider
from app.collection.models import CollectionItem
from app.collection.normalizer import parse_datetime_to_utc, normalize_url
from app.core.logging import get_logger

logger = get_logger("collection.providers.sec")


class SECEdgarProvider(CollectionProvider):
    """
    Public SEC EDGAR Search & Submissions Provider.
    Queries open filings (10-K, 8-K, 13-F, foreign filings) without API keys.
    """

    def __init__(self, rate_limit_interval_sec: float = 0.25, timeout_sec: float = 8.0):
        # 0.25s interval guarantees max 4 req/sec, safely below SEC's 10 req/sec limit
        super().__init__(
            provider_key="sec",
            provider_name="SEC EDGAR Filings",
            source_type="financial",
            unauthenticated_capable=True,
            rate_limit_interval_sec=rate_limit_interval_sec,
            timeout_sec=timeout_sec,
            allowed_domains={"efts.sec.gov"},
        )

    def discover(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[CollectionItem]:
        params = parameters or {}
        forms = params.get("forms")  # e.g. "10-K,8-K"
        encoded_q = urllib.parse.quote(query.strip())

        url = f"https://efts.sec.gov/LATEST/search-index?q={encoded_q}"
        if forms:
            url += f"&forms={urllib.parse.quote(forms)}"

        raw_bytes = self._http_get(url)
        return self.parse_response(raw_bytes, query=query)

    def parse_response(self, raw_bytes: bytes, query: Optional[str] = None) -> List[CollectionItem]:
        items: List[CollectionItem] = []
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Failed to parse SEC EDGAR JSON: {e}")
            return items

        hits_outer = data.get("hits", {})
        hits_list = hits_outer.get("hits", [])
        if not isinstance(hits_list, list):
            return items

        for hit in hits_list:
            item = self.normalize(hit, query=query)
            if item:
                items.append(item)

        return items

    def normalize(self, raw_record: Any, query: Optional[str] = None) -> Optional[CollectionItem]:
        if not isinstance(raw_record, dict):
            return None

        source_info = raw_record.get("_source", {})
        adsh = source_info.get("adsh") or raw_record.get("_id", "unknown")
        ciks = source_info.get("ciks", [])
        cik = str(ciks[0]).lstrip("0") if ciks else ""

        display_names = source_info.get("display_names", [])
        company_name = display_names[0] if display_names else f"CIK {cik}" if cik else "SEC Registrant"
        # Strip trailing CIK from company display name if formatted as "Company Name (CIK 0000...)"
        if " (CIK " in company_name:
            company_name = company_name.split(" (CIK ")[0]

        form = source_info.get("form") or source_info.get("root_form") or "Filing"
        file_date_str = source_info.get("file_date")
        pub_dt = parse_datetime_to_utc(file_date_str)

        # Build SEC filing browse link
        if cik:
            item_url = f"https://www.sec.gov/edgar/browse/?CIK={cik}"
        elif adsh:
            adsh_nodash = adsh.replace("-", "")
            item_url = f"https://www.sec.gov/Archives/edgar/data/{adsh_nodash}/{adsh}.txt"
        else:
            item_url = "https://www.sec.gov/edgar/searchedgar/companysearch"

        title = f"{company_name} — Form {form} [{adsh}]"
        snippet = f"SEC public filing form {form} by registrant '{company_name}' filed on {file_date_str or 'recent'}."

        return CollectionItem(
            source=company_name,
            source_type="financial",
            platform="SEC EDGAR",
            collection_provider=self.provider_key,
            collected_at=datetime.now(timezone.utc),
            source_url="https://www.sec.gov/edgar",
            item_url=item_url,
            title=title,
            author=company_name,
            published_at=pub_dt,
            content=None,
            snippet=snippet,
            raw_metadata={
                "form": form,
                "accession_number": adsh,
                "cik": cik,
                "file_date": file_date_str,
            },
            collection_method="sec_efts_search",
            external_id=adsh,
            query=query,
        )

    def capabilities(self) -> Dict[str, Any]:
        return {
            "filing_discovery": True,
            "keyword_search": True,
            "form_filter": True,
            "rate_limited": "4_per_sec",
            "requires_auth": False,
        }
