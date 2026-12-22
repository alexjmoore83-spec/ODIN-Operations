"""
Deterministic Change Detection Engine.
Evaluates Watchlist monitoring streams against historical baselines to produce COMPUTED change signals.
Strictly epistemic: never infers intent, coordination, attribution, or causality.
"""

from typing import List, Dict, Any, Optional, Set, Tuple
from datetime import datetime, timezone, timedelta
from sqlalchemy.orm import Session
from sqlalchemy import or_

from app.database.models import (
    Watchlist,
    WatchlistRun,
    WatchlistMatch,
    Document,
    DocumentAppearance,
    Source,
    Evidence,
    Narrative,
    NarrativeDocument,
    Detection,
    utcnow,
)
from app.watchlists.models import MatchState
from app.change_detection.models import DetectionType, DetectionStatus, DetectionRuleConfig
from app.nlp.entities import extract_entities_from_text
from app.core.logging import get_logger

logger = get_logger("change_detection.engine")


class ChangeDetectionEngine:
    """
    Deterministic change detection engine executing 6 transparent signals:
    1. VOLUME_SPIKE
    2. NEW_SOURCE
    3. NEW_ENTITY
    4. PLATFORM_SHIFT
    5. NARRATIVE_ACTIVITY
    6. CONTENT_UPDATE
    """

    def __init__(self, session: Session, config: Optional[DetectionRuleConfig] = None):
        self.session = session
        self.config = config or DetectionRuleConfig()

    def detect_volume_spike(
        self,
        watchlist: Watchlist,
        runs: List[WatchlistRun],
    ) -> Optional[Detection]:
        """
        Detect meaningful volume surge compared to historical baseline.
        Requires at least 2 runs (baseline + current). Never triggers false spike on first run.
        """
        if len(runs) < 2:
            return None

        latest_run = runs[-1]
        prior_runs = runs[:-1]

        prior_volumes = [r.items_discovered for r in prior_runs]
        baseline = sum(prior_volumes) / len(prior_volumes)
        current = latest_run.items_discovered

        if baseline <= 0:
            return None

        ratio = current / baseline
        diff = current - baseline

        if ratio >= self.config.volume_spike_ratio and diff >= self.config.volume_spike_min_diff:
            pct = round(((current - baseline) / baseline) * 100.0, 1)
            title = f"Volume Spike: +{pct}% items discovered"
            description = (
                f"Current run volume ({current} items) exceeded historical baseline ({baseline:.1f} items/run) "
                f"by +{pct}% (ratio {ratio:.2f}x >= {self.config.volume_spike_ratio:.1f}x threshold, "
                f"min diff {diff:.1f} >= {self.config.volume_spike_min_diff:.1f}). Classification: COMPUTED."
            )
            det = Detection(
                watchlist_id=watchlist.id,
                investigation_id=watchlist.investigation_id,
                detection_type=DetectionType.VOLUME_SPIKE.value,
                title=title,
                description=description,
                baseline_value=f"{baseline:.1f} items/run",
                current_value=f"{current} items",
                change_value=f"+{diff:.1f} items",
                change_percent=pct,
                window_start=latest_run.started_at,
                window_end=latest_run.completed_at,
                status=DetectionStatus.NEW.value,
            )
            det.set_metadata({
                "latest_run_id": latest_run.run_id,
                "prior_runs_count": len(prior_runs),
                "threshold_ratio": self.config.volume_spike_ratio,
            })
            return det

        return None

    def detect_new_sources(
        self,
        watchlist: Watchlist,
        current_matches: List[WatchlistMatch],
        prior_matches: List[WatchlistMatch],
    ) -> List[Detection]:
        """
        Detect previously unseen source domains appearing in a watchlist.
        """
        if not prior_matches or not current_matches:
            return []

        def get_source_label(m: WatchlistMatch) -> str:
            if m.document and m.document.source and m.document.source.name:
                return m.document.source.name
            return m.matched_provider

        prior_sources = {get_source_label(m) for m in prior_matches if get_source_label(m)}
        current_sources = {get_source_label(m) for m in current_matches if get_source_label(m)}

        new_sources = current_sources - prior_sources
        detections: List[Detection] = []

        for src in sorted(new_sources):
            # Gather associated document IDs
            matching_docs = [m.document_id for m in current_matches if get_source_label(m) == src]
            ev_ids = self._get_existing_evidence_ids(matching_docs)

            title = f"New Source Domain Observed: {src}"
            description = (
                f"Source domain/publisher '{src}' was observed for the first time in Watchlist #{watchlist.id} "
                f"({len(matching_docs)} items). Historical baseline contained {len(prior_sources)} sources. "
                f"Classification: COMPUTED."
            )
            det = Detection(
                watchlist_id=watchlist.id,
                investigation_id=watchlist.investigation_id,
                detection_type=DetectionType.NEW_SOURCE.value,
                title=title,
                description=description,
                baseline_value=f"{len(prior_sources)} sources",
                current_value=src,
                change_value="+1 new source",
                change_percent=None,
                status=DetectionStatus.NEW.value,
            )
            det.set_evidence_ids(ev_ids)
            det.set_metadata({
                "source": src,
                "document_ids": matching_docs,
            })
            detections.append(det)

        return detections

    def detect_new_entities(
        self,
        watchlist: Watchlist,
        current_matches: List[WatchlistMatch],
        prior_matches: List[WatchlistMatch],
    ) -> List[Detection]:
        """
        Detect newly observed named entities associated with collected material.
        Uses deterministic gazetteer & regex extractor without neural models.
        """
        if not prior_matches or not current_matches:
            return []

        prior_entities: Set[Tuple[str, str]] = set()
        for m in prior_matches:
            if m.document and m.document.text:
                for ent in extract_entities_from_text(m.document.text):
                    prior_entities.add((ent["canonical_name"], ent["type"]))

        current_entities: Dict[Tuple[str, str], List[int]] = {}
        for m in current_matches:
            if m.document and m.document.text:
                for ent in extract_entities_from_text(m.document.text):
                    key = (ent["canonical_name"], ent["type"])
                    if key not in current_entities:
                        current_entities[key] = []
                    current_entities[key].append(m.document_id)

        new_entity_keys = set(current_entities.keys()) - prior_entities
        detections: List[Detection] = []

        # Sort and take top 10 to keep signals high-value
        for cname, etype in sorted(new_entity_keys)[:10]:
            doc_ids = current_entities[(cname, etype)]
            ev_ids = self._get_existing_evidence_ids(doc_ids)

            title = f"New Entity Observed: {cname} ({etype})"
            description = (
                f"Entity '{cname}' ({etype}) was observed for the first time in Watchlist #{watchlist.id} "
                f"across {len(doc_ids)} items. Historical baseline contained {len(prior_entities)} distinct entities. "
                f"Classification: COMPUTED."
            )
            det = Detection(
                watchlist_id=watchlist.id,
                investigation_id=watchlist.investigation_id,
                detection_type=DetectionType.NEW_ENTITY.value,
                title=title,
                description=description,
                baseline_value=f"{len(prior_entities)} entities",
                current_value=f"{cname} ({etype})",
                change_value="+1 new entity",
                change_percent=None,
                status=DetectionStatus.NEW.value,
            )
            det.set_evidence_ids(ev_ids)
            det.set_metadata({
                "canonical_name": cname,
                "entity_type": etype,
                "document_ids": doc_ids,
            })
            detections.append(det)

        return detections

    def detect_platform_shifts(
        self,
        watchlist: Watchlist,
        current_matches: List[WatchlistMatch],
        prior_matches: List[WatchlistMatch],
    ) -> List[Detection]:
        """
        Detect meaningful change in platform/source distribution.
        """
        if (
            len(prior_matches) < self.config.platform_shift_min_items
            or len(current_matches) < self.config.platform_shift_min_items
        ):
            return []

        def get_platform(m: WatchlistMatch) -> str:
            if m.matched_provider:
                return m.matched_provider
            if m.document and m.document.platform:
                return m.document.platform
            return "unknown"

        prior_counts: Dict[str, int] = {}
        for m in prior_matches:
            p = get_platform(m)
            prior_counts[p] = prior_counts.get(p, 0) + 1

        current_counts: Dict[str, int] = {}
        for m in current_matches:
            p = get_platform(m)
            current_counts[p] = current_counts.get(p, 0) + 1

        total_prior = sum(prior_counts.values())
        total_current = sum(current_counts.values())

        all_platforms = set(prior_counts.keys()) | set(current_counts.keys())
        detections: List[Detection] = []

        for p in sorted(all_platforms):
            p_prior = prior_counts.get(p, 0) / total_prior
            p_curr = current_counts.get(p, 0) / total_current
            shift = p_curr - p_prior

            if abs(shift) >= self.config.platform_shift_threshold:
                pct_shift = round(shift * 100.0, 1)
                title = f"Platform Shift: {p} ({pct_shift:+.1f}%)"
                description = (
                    f"Platform/source '{p}' shifted from {p_prior:.1%} of baseline matches to "
                    f"{p_curr:.1%} of current run matches ({pct_shift:+.1f} percentage points; "
                    f"threshold +/-{self.config.platform_shift_threshold * 100:.0f}%). Classification: COMPUTED."
                )
                det = Detection(
                    watchlist_id=watchlist.id,
                    investigation_id=watchlist.investigation_id,
                    detection_type=DetectionType.PLATFORM_SHIFT.value,
                    title=title,
                    description=description,
                    baseline_value=f"{p_prior:.1%}",
                    current_value=f"{p_curr:.1%}",
                    change_value=f"{pct_shift:+.1f} pp",
                    change_percent=pct_shift,
                    status=DetectionStatus.NEW.value,
                )
                det.set_metadata({
                    "platform": p,
                    "baseline_share": round(p_prior, 4),
                    "current_share": round(p_curr, 4),
                })
                detections.append(det)

        return detections

    def detect_narrative_activity(
        self,
        watchlist: Watchlist,
        current_matches: List[WatchlistMatch],
        prior_matches: List[WatchlistMatch],
    ) -> List[Detection]:
        """
        Detect meaningful increase in activity associated with an existing narrative.
        """
        if not current_matches:
            return []

        prior_narratives: Dict[str, int] = {}
        for m in prior_matches:
            if m.document and m.document.narrative_associations:
                for assoc in m.document.narrative_associations:
                    n_name = assoc.narrative.name if assoc.narrative else f"Narrative #{assoc.narrative_id}"
                    prior_narratives[n_name] = prior_narratives.get(n_name, 0) + 1

        current_narratives: Dict[str, List[int]] = {}
        for m in current_matches:
            if m.document and m.document.narrative_associations:
                for assoc in m.document.narrative_associations:
                    n_name = assoc.narrative.name if assoc.narrative else f"Narrative #{assoc.narrative_id}"
                    if n_name not in current_narratives:
                        current_narratives[n_name] = []
                    current_narratives[n_name].append(m.document_id)

        detections: List[Detection] = []
        for n_name, doc_ids in sorted(current_narratives.items()):
            curr_cnt = len(doc_ids)
            prior_cnt = prior_narratives.get(n_name, 0)

            # Check threshold: min docs in current run AND surge over baseline
            is_surge = False
            if curr_cnt >= self.config.narrative_surge_min_docs:
                if prior_cnt == 0:
                    is_surge = True
                elif curr_cnt >= self.config.narrative_surge_ratio * prior_cnt:
                    is_surge = True

            if is_surge:
                diff = curr_cnt - prior_cnt
                pct = round((diff / max(1, prior_cnt)) * 100.0, 1) if prior_cnt > 0 else 100.0
                ev_ids = self._get_existing_evidence_ids(doc_ids)

                title = f"Narrative Activity Increase: {n_name}"
                description = (
                    f"Activity for narrative '{n_name}' increased to {curr_cnt} documents in current run "
                    f"(baseline: {prior_cnt} documents, change: +{diff} docs). "
                    f"Threshold: >={self.config.narrative_surge_min_docs} docs and "
                    f">={self.config.narrative_surge_ratio:.1f}x baseline. Classification: COMPUTED."
                )
                det = Detection(
                    watchlist_id=watchlist.id,
                    investigation_id=watchlist.investigation_id,
                    detection_type=DetectionType.NARRATIVE_ACTIVITY.value,
                    title=title,
                    description=description,
                    baseline_value=f"{prior_cnt} documents",
                    current_value=f"{curr_cnt} documents",
                    change_value=f"+{diff} documents",
                    change_percent=pct,
                    status=DetectionStatus.NEW.value,
                )
                det.set_evidence_ids(ev_ids)
                det.set_metadata({
                    "narrative_name": n_name,
                    "document_ids": doc_ids,
                })
                detections.append(det)

        return detections

    def detect_content_updates(
        self,
        watchlist: Watchlist,
        current_matches: List[WatchlistMatch],
    ) -> List[Detection]:
        """
        Detect meaningful document/content revisions or syndication republications.
        Triggers when WatchlistMatch indicates match_state == 'UPDATED'.
        """
        updated_matches = [m for m in current_matches if m.match_state == MatchState.UPDATED.value]
        detections: List[Detection] = []

        for m in updated_matches:
            doc = m.document
            title_text = doc.title if doc and doc.title else f"Doc #{m.document_id}"
            short_title = title_text[:50] + ("..." if len(title_text) > 50 else "")
            ev_ids = self._get_existing_evidence_ids([m.document_id])

            title = f"Content Appearance Update: {short_title}"
            description = (
                f"Document #{m.document_id} ('{short_title}') recorded an appearance update or syndication reprint "
                f"(seen count: {m.seen_count}, hash: {m.content_hash[:16]}...). Classification: COMPUTED."
            )
            det = Detection(
                watchlist_id=watchlist.id,
                investigation_id=watchlist.investigation_id,
                detection_type=DetectionType.CONTENT_UPDATE.value,
                title=title,
                description=description,
                baseline_value=f"Seen {m.seen_count - 1} times",
                current_value=f"Seen {m.seen_count} times",
                change_value="+1 appearance update",
                change_percent=None,
                status=DetectionStatus.NEW.value,
            )
            det.set_evidence_ids(ev_ids)
            det.set_metadata({
                "document_id": m.document_id,
                "appearance_id": m.appearance_id,
                "content_hash": m.content_hash,
                "seen_count": m.seen_count,
            })
            detections.append(det)

        return detections

    def evaluate_watchlist(self, watchlist_id: int) -> List[Detection]:
        """
        Run all 6 deterministic detectors for a watchlist.
        Saves new detections idempotently and commits transaction.
        """
        watchlist = self.session.query(Watchlist).filter_by(id=watchlist_id).first()
        if not watchlist:
            raise ValueError(f"Watchlist #{watchlist_id} not found.")

        runs = (
            self.session.query(WatchlistRun)
            .filter_by(watchlist_id=watchlist_id)
            .order_by(WatchlistRun.started_at.asc())
            .all()
        )
        if not runs:
            return []

        latest_run = runs[-1]
        all_matches = (
            self.session.query(WatchlistMatch)
            .filter_by(watchlist_id=watchlist_id)
            .all()
        )

        current_matches = [m for m in all_matches if m.last_seen_at >= latest_run.started_at]
        prior_matches = [m for m in all_matches if m.last_seen_at < latest_run.started_at]

        candidates: List[Detection] = []

        # 1. VOLUME_SPIKE
        vol_det = self.detect_volume_spike(watchlist, runs)
        if vol_det:
            candidates.append(vol_det)

        # 2. NEW_SOURCE
        candidates.extend(self.detect_new_sources(watchlist, current_matches, prior_matches))

        # 3. NEW_ENTITY
        candidates.extend(self.detect_new_entities(watchlist, current_matches, prior_matches))

        # 4. PLATFORM_SHIFT
        candidates.extend(self.detect_platform_shifts(watchlist, current_matches, prior_matches))

        # 5. NARRATIVE_ACTIVITY
        candidates.extend(self.detect_narrative_activity(watchlist, current_matches, prior_matches))

        # 6. CONTENT_UPDATE
        candidates.extend(self.detect_content_updates(watchlist, current_matches))

        persisted: List[Detection] = []
        for det in candidates:
            # Deterministic idempotency: check if identical detection already exists for this watchlist
            existing = (
                self.session.query(Detection)
                .filter(
                    Detection.watchlist_id == watchlist.id,
                    Detection.detection_type == det.detection_type,
                    Detection.title == det.title,
                )
                .first()
            )
            if not existing:
                self.session.add(det)
                persisted.append(det)

        self.session.commit()
        logger.info(f"Change detection evaluated for Watchlist #{watchlist_id}: {len(persisted)} new detections created.")
        return persisted

    def _get_existing_evidence_ids(self, document_ids: List[int]) -> List[str]:
        """Safely fetch existing Evidence IDs for documents without creating new evidence."""
        if not document_ids:
            return []
        evs = (
            self.session.query(Evidence)
            .filter(Evidence.document_id.in_(document_ids))
            .all()
        )
        return [e.evidence_id for e in evs]
