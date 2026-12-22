"""
Syndication-Aware Analysis Module.
Distinguishes CONTENT IDENTITY from SOURCE APPEARANCE without fragile database migrations.

SCHEMA LIMITATION DOCUMENTATION:
--------------------------------
In the current platform schema (app/database/models.py):
    class Document(Base):
        __tablename__ = "documents"
        id = Column(Integer, primary_key=True)
        source_id = Column(Integer, ForeignKey("sources.id"))
        content_hash = Column(String(64), unique=True, nullable=False, index=True)

Because `Document.content_hash` enforces a `unique=True` constraint:
1. The Document entity conflates Content Payload (the text body) with Source Appearance
   (the specific publisher, URL, and timestamp).
2. When multiple independent publishers republish identical wire copy (e.g., Reuters/AP or
   cross-syndicated trade press like FreightWaves and gCaptain), the loaders drop subsequent
   appearances to satisfy uniqueness.
3. Conversely, if documents were naively duplicated with separate IDs, an AI or analyst might
   falsely treat 5 appearances of the same wire story as 5 independent corroborating sources.

RECOMMENDED FUTURE SCHEMA DESIGN:
---------------------------------
In the next architectural increment, the minimal safe schema evolution should decouple
Content Identity from Source Appearance into two tables:

    Table `content_payloads`:
        - id: Integer PK
        - content_hash: String(64) UNIQUE index (SHA-256 of canonical text)
        - canonical_text: Text NOT NULL
        - created_at: DateTime UTC

    Table `document_appearances`:
        - id: Integer PK
        - content_id: Integer FK -> content_payloads.id NOT NULL
        - source_id: Integer FK -> sources.id NOT NULL
        - url: String(512) nullable
        - author: String(128) nullable
        - publication_timestamp: DateTime UTC nullable
        - collected_at: DateTime UTC NOT NULL
        - platform: String(64) NOT NULL
        - headline: Text nullable
        - raw_metadata_json: Text nullable

With this structure:
- 1 ContentPayload -> N DocumentAppearances
- Wire syndication: appearance_count = N, corroboration_credit = 1.
- Exact replay: appearance_count = N from 1 source, corroboration_credit = 1.
"""

from enum import Enum
from typing import Dict, List, Any, Optional, Set, Tuple
from datetime import datetime, timezone
import re
from app.core.security import compute_sha256


SCHEMA_LIMITATION_NOTICE = (
    "SCHEMA BOUNDARY NOTICE: The current Document model enforces a unique content_hash "
    "per text body, conflating content identity with source appearance. Cross-source wire "
    "syndication is tracked via analytical clustering without altering the underlying database."
)


class SyndicationCategory(str, Enum):
    """Classification of content identity vs source appearance relationships."""
    EXACT_SAME_SOURCE_DUPLICATE = "EXACT_SAME_SOURCE_DUPLICATE"      # Same source reposted identical text
    EXACT_CROSS_SOURCE_SYNDICATION = "EXACT_CROSS_SOURCE_SYNDICATION"  # Different sources published identical text
    NEAR_DUPLICATE_SYNDICATION = "NEAR_DUPLICATE_SYNDICATION"        # Different sources published near-identical copy
    INDEPENDENT_REPORTING = "INDEPENDENT_REPORTING"                  # Distinct content and claims


def normalize_text_for_comparison(text: str) -> str:
    """Normalize text by lowercasing, stripping punctuation, and collapsing whitespace."""
    if not text:
        return ""
    # Strip HTML tags
    clean = re.sub(r"<[^>]+>", " ", text)
    # Strip non-alphanumeric except spaces
    clean = re.sub(r"[^\w\s]", " ", clean.lower())
    # Collapse whitespace
    return " ".join(clean.split())


def compute_token_set(text: str, min_len: int = 3) -> Set[str]:
    """Extract set of substantive words from text for similarity comparisons."""
    norm = normalize_text_for_comparison(text)
    words = norm.split()
    return {w for w in words if len(w) >= min_len}


def compute_jaccard_similarity(text1: str, text2: str) -> float:
    """Compute token-level Jaccard similarity between two texts."""
    s1 = compute_token_set(text1)
    s2 = compute_token_set(text2)
    if not s1 or not s2:
        return 1.0 if s1 == s2 else 0.0
    intersection = len(s1.intersection(s2))
    union = len(s1.union(s2))
    return float(intersection) / float(union) if union > 0 else 0.0


def analyze_cross_source_syndication(
    records: List[Dict[str, Any]],
    similarity_threshold: float = 0.80,
    text_key: str = "text",
    source_key: str = "source_name",
) -> Dict[str, Any]:
    """
    Deterministic analytical helper that groups records into content identity clusters.
    
    Distinguishes:
    1. Content Identity (canonical text hash / cluster)
    2. Source Appearance (the distinct publishers carrying that content)
    
    Guarantees:
    - NO false multiplication of corroboration: Each content cluster yields
      corroboration_credit = 1, regardless of how many publishers syndicated it.
    - Explicit analytical statements distinguishing syndication from independent confirmation.
    """
    if not records:
        return {
            "total_records": 0,
            "unique_content_clusters": 0,
            "clusters": [],
            "syndicated_clusters": [],
            "same_source_duplicates": [],
            "independent_reports": [],
            "corroboration_summary": {
                "total_source_appearances": 0,
                "independent_corroborating_claims": 0,
                "corroboration_inflation_avoided": 0,
                "assessment": "No records supplied for analysis.",
            },
            "schema_limitation_notice": SCHEMA_LIMITATION_NOTICE,
        }

    # Step 1: Pre-process records with normalized hash and token set
    prepared = []
    for idx, r in enumerate(records):
        raw_text = r.get(text_key, "")
        if raw_text is None:
            raw_text = ""
        elif not isinstance(raw_text, str):
            raw_text = str(raw_text)  # malformed record: never abort the whole analysis
        norm_text = normalize_text_for_comparison(raw_text)
        content_hash = compute_sha256(norm_text)
        src = r.get(source_key) or r.get("source") or r.get("platform") or f"source_{idx}"
        prepared.append({
            "record": r,
            "raw_text": raw_text,
            "norm_text": norm_text,
            "content_hash": content_hash,
            "source": str(src),
            "tokens": compute_token_set(raw_text),
            "assigned_cluster": None,
        })

    # Step 2: Cluster by Exact Content Hash First
    exact_hash_groups: Dict[str, List[Dict[str, Any]]] = {}
    for item in prepared:
        h = item["content_hash"]
        exact_hash_groups.setdefault(h, []).append(item)

    # Step 3: Check for Near-Duplicate Similarity Across Hash Groups
    clusters: List[Dict[str, Any]] = []
    cluster_counter = 1

    remaining_hashes = list(exact_hash_groups.keys())
    visited_hashes: Set[str] = set()

    for h in remaining_hashes:
        if h in visited_hashes:
            continue
        visited_hashes.add(h)

        group_items = list(exact_hash_groups[h])
        exemplar_item = group_items[0]
        exemplar_tokens = exemplar_item["tokens"]

        # Look for other unvisited hash groups that exceed similarity threshold
        for other_h in remaining_hashes:
            if other_h in visited_hashes:
                continue
            other_exemplar = exact_hash_groups[other_h][0]
            sim = compute_jaccard_similarity(exemplar_item["raw_text"], other_exemplar["raw_text"])
            if sim >= similarity_threshold:
                # Merge into same content cluster as near-duplicate
                group_items.extend(exact_hash_groups[other_h])
                visited_hashes.add(other_h)

        # Categorize this cluster
        appearances = [it["record"] for it in group_items]
        sources = [it["source"] for it in group_items]
        unique_sources = sorted(list(set(sources)))
        distinct_hashes = set(it["content_hash"] for it in group_items)
        is_exact = len(distinct_hashes) == 1

        if len(appearances) == 1:
            category = SyndicationCategory.INDEPENDENT_REPORTING
            attribution = f"Independent reporting from source '{unique_sources[0]}'."
        elif len(unique_sources) == 1:
            category = SyndicationCategory.EXACT_SAME_SOURCE_DUPLICATE
            attribution = (
                f"Source '{unique_sources[0]}' published {len(appearances)} duplicate instances "
                "(replay / periodic update); counts as 1 single source appearance."
            )
        elif is_exact:
            category = SyndicationCategory.EXACT_CROSS_SOURCE_SYNDICATION
            attribution = (
                f"{len(unique_sources)} publishers carried substantially identical reporting "
                f"({', '.join(unique_sources)}); wire/syndication propagation; counts as 1 single origin narrative, "
                "NOT independent corroboration."
            )
        else:
            category = SyndicationCategory.NEAR_DUPLICATE_SYNDICATION
            attribution = (
                f"{len(unique_sources)} publishers carried lightly adapted/near-duplicate reporting "
                f"({', '.join(unique_sources)}); derived from common press release or wire copy; "
                "counts as 1 single origin narrative."
            )

        # Analyze appearance timestamps and platform diversity
        ts_list = []
        platform_set = set()
        for it in group_items:
            rec = it["record"]
            plat = getattr(rec, "platform", None) or (rec.get("platform") if isinstance(rec, dict) else None)
            if plat:
                platform_set.add(plat)
            ts = (
                getattr(rec, "publication_timestamp", None)
                or getattr(rec, "published_at", None)
                or (rec.get("published_at") or rec.get("publication_timestamp") or rec.get("timestamp") if isinstance(rec, dict) else None)
            )
            if ts:
                if isinstance(ts, str):
                    try:
                        ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    except Exception:
                        pass
                if isinstance(ts, datetime):
                    ts_list.append((ts, it))

        ts_list.sort(key=lambda x: x[0])
        earliest_app = ts_list[0][1]["record"] if ts_list else appearances[0]
        earliest_ts = ts_list[0][0] if ts_list else None

        lags = []
        if earliest_ts and len(ts_list) > 1:
            for ts, it in ts_list[1:]:
                lag_secs = (ts - earliest_ts).total_seconds()
                lags.append({
                    "source": it["source"],
                    "platform": getattr(it["record"], "platform", None) or (it["record"].get("platform") if isinstance(it["record"], dict) else "unknown"),
                    "timestamp": ts.isoformat(),
                    "lag_hours": round(lag_secs / 3600.0, 2),
                })

        clusters.append({
            "cluster_id": f"CLUST-{cluster_counter:04d}",
            "category": category.value,
            "exemplar_text": exemplar_item["raw_text"][:200] + ("..." if len(exemplar_item["raw_text"]) > 200 else ""),
            "content_hash": exemplar_item["content_hash"],
            "appearance_count": len(appearances),
            "unique_source_count": len(unique_sources),
            "unique_sources": unique_sources,
            "appearances": appearances,
            "corroboration_credit": 1,  # CRITICAL: Every content cluster yields at most 1 corroboration credit!
            "analytical_attribution": attribution,
            "platform_diversity": sorted(list(platform_set)),
            "platform_count": len(platform_set) or 1,
            "earliest_appearance": earliest_app,
            "earliest_timestamp": earliest_ts.isoformat() if earliest_ts else None,
            "subsequent_appearances": [t[1]["record"] for t in ts_list[1:]],
            "propagation_lags": lags,
        })
        cluster_counter += 1

    # Segregate clusters
    syndicated = [
        c for c in clusters
        if c["category"] in [SyndicationCategory.EXACT_CROSS_SOURCE_SYNDICATION.value, SyndicationCategory.NEAR_DUPLICATE_SYNDICATION.value]
    ]
    same_source = [
        c for c in clusters
        if c["category"] == SyndicationCategory.EXACT_SAME_SOURCE_DUPLICATE.value
    ]
    independent = [
        c for c in clusters
        if c["category"] == SyndicationCategory.INDEPENDENT_REPORTING.value
    ]

    total_appearances = len(records)
    independent_claims = len(clusters)
    inflation_avoided = total_appearances - independent_claims

    if syndicated:
        assessment = (
            f"Observed {len(syndicated)} cross-source syndicated content cluster(s) across "
            f"{sum(c['appearance_count'] for c in syndicated)} total appearances. "
            f"Platform correctly bounded corroboration credit to {independent_claims} independent claims "
            f"(avoided +{inflation_avoided} false corroboration counts from syndicated propagation)."
        )
    else:
        assessment = (
            f"All {independent_claims} analyzed item(s) represent independent distinct reporting "
            "with zero detected cross-publisher wire syndication."
        )

    return {
        "total_records": total_appearances,
        "unique_content_clusters": independent_claims,
        "clusters": clusters,
        "syndicated_clusters": syndicated,
        "same_source_duplicates": same_source,
        "independent_reports": independent,
        "corroboration_summary": {
            "total_source_appearances": total_appearances,
            "independent_corroborating_claims": independent_claims,
            "corroboration_inflation_avoided": inflation_avoided,
            "assessment": assessment,
        },
        "schema_limitation_notice": SCHEMA_LIMITATION_NOTICE,
    }


def analyze_document_appearances(session: Any, document_id: int) -> Dict[str, Any]:
    """
    Analyze syndication, platform diversity, and propagation lags across
    DocumentAppearance records for a specific canonical Document.
    """
    from app.database.models import Document
    doc = session.query(Document).filter_by(id=document_id).first()
    if not doc:
        return {
            "error": f"Document #{document_id} not found",
            "document_id": document_id,
            "total_records": 0,
            "clusters": [],
        }

    apps = list(doc.appearances)
    records = []
    if apps:
        for a in apps:
            records.append({
                "appearance_id": a.id,
                "document_id": doc.id,
                "source_name": a.source.name if a.source else a.platform,
                "platform": a.platform,
                "author": a.author,
                "url": a.url,
                "published_at": a.publication_timestamp,
                "text": doc.text,
            })
    else:
        # Fallback to single canonical document record
        records.append({
            "appearance_id": None,
            "document_id": doc.id,
            "source_name": doc.source.name if doc.source else doc.platform,
            "platform": doc.platform,
            "author": doc.author,
            "url": doc.url,
            "published_at": doc.publication_timestamp,
            "text": doc.text,
        })

    return analyze_cross_source_syndication(records)

