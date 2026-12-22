"""
Watchlists Service & Orchestration Module.
Provides investigation-aware watchlist management, persistent monitoring state,
deterministic NEW vs PREVIOUSLY_SEEN vs UPDATED classification, and failure isolation.
"""

import time
import uuid
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from sqlalchemy import or_

from app.database.models import (
    Watchlist,
    WatchlistRun,
    WatchlistMatch,
    Investigation,
    Document,
    DocumentAppearance,
    CollectionRun,
    utcnow,
)
from app.collection.registry import get_collection_registry, CollectionProviderRegistry
from app.collection.deduplication import (
    ingest_collected_item,
    is_new_canonical_document,
    extract_canonical_text,
)
from app.collection.policies import scrub_secrets
from app.collection.scheduler import CollectionScheduler
from app.collection.orchestrator import (
    DEFAULT_MAX_NEW_DOCUMENTS,
    SystemContext,
    authorize_collection_operator,
    ensure_kill_switch_released,
    validate_max_new_documents,
)
from app.watchlists.models import WatchlistStatus, MatchState
from app.core.logging import get_logger

logger = get_logger("watchlists.service")


class WatchlistService:
    """
    Manages persistent analyst watchlists and executes continuous monitoring.
    Preserves exact queries, isolates investigation scopes, and audits executions.
    """

    def __init__(self, session: Session, registry: Optional[CollectionProviderRegistry] = None):
        self.session = session
        self.registry = registry or get_collection_registry()

    def create_watchlist(
        self,
        name: str,
        investigation_id: Optional[int] = None,
        queries: Optional[List[str]] = None,
        providers: Optional[List[str]] = None,
        domains: Optional[List[str]] = None,
        platforms: Optional[List[str]] = None,
        entities: Optional[List[str]] = None,
        narratives: Optional[List[str]] = None,
        schedule: str = "manual",
        enabled: bool = False,
        description: str = "",
        created_by: str = "analyst",
        user: Optional[Any] = None,
        *,
        system_context: Optional[SystemContext] = None,
    ) -> Watchlist:
        """
        Create a new analyst-defined Watchlist.
        Enabled defaults to False (conservative scheduling).

        Service-boundary authorization: an active user authorized for ``investigation_id`` (global
        watchlists need an admin or unscoped analyst) or an explicit ``SystemContext``; fails closed.
        """
        self._authorize_write(user, system_context, investigation_id, "create a watchlist")
        if not name or not name.strip():
            raise ValueError("Watchlist name cannot be empty.")

        clean_queries = [q.strip() for q in (queries or []) if q and q.strip()]
        if not clean_queries:
            raise ValueError("At least one exact query is required.")

        clean_providers = [p.strip().lower() for p in (providers or []) if p and p.strip()]
        if not clean_providers:
            # Default to baseline news providers
            clean_providers = ["google_news", "gdelt"]

        # Validate investigation if provided
        if investigation_id is not None:
            inv = self.session.query(Investigation).filter_by(id=investigation_id).first()
            if not inv:
                raise ValueError(f"Investigation ID {investigation_id} not found.")

        watchlist = Watchlist(
            name=name.strip(),
            investigation_id=investigation_id,
            description=description.strip(),
            enabled=enabled,
            schedule=schedule,
            status=WatchlistStatus.NEVER_RUN.value,
            created_by=created_by,
        )
        watchlist.set_queries(clean_queries)
        watchlist.set_providers(clean_providers)
        watchlist.set_domains(domains or [])
        watchlist.set_platforms(platforms or [])
        watchlist.set_entities(entities or [])
        watchlist.set_narratives(narratives or [])

        if enabled and schedule != "manual":
            watchlist.next_run_at = CollectionScheduler.calculate_next_run(schedule)

        self.session.add(watchlist)
        self.session.commit()
        logger.info(f"Created Watchlist #{watchlist.id}: '{watchlist.name}' (investigation={investigation_id})")
        return watchlist

    def _authorize_write(
        self,
        user: Optional[Any],
        system_context: Optional[SystemContext],
        investigation_id: Optional[int],
        action: str,
    ) -> None:
        """Fail-closed authorization for watchlist mutations (see app.investigations.access)."""
        from app.investigations.access import require_case_action

        require_case_action(
            user, investigation_id, action, system_context=isinstance(system_context, SystemContext)
        )

    def get_watchlist(self, watchlist_id: int) -> Optional[Watchlist]:
        return self.session.query(Watchlist).filter_by(id=watchlist_id).first()

    def list_watchlists(self, investigation_id: Optional[int] = None) -> List[Watchlist]:
        q = self.session.query(Watchlist)
        if investigation_id is not None:
            q = q.filter(Watchlist.investigation_id == investigation_id)
        return q.order_by(Watchlist.id.desc()).all()

    def enable_watchlist(
        self,
        watchlist_id: int,
        schedule: Optional[str] = None,
        user: Optional[Any] = None,
        *,
        system_context: Optional[SystemContext] = None,
    ) -> Watchlist:
        wl = self.get_watchlist(watchlist_id)
        if not wl:
            raise ValueError(f"Watchlist ID {watchlist_id} not found.")
        self._authorize_write(user, system_context, wl.investigation_id, "enable a watchlist schedule")

        wl.enabled = True
        if schedule:
            wl.schedule = schedule
        wl.next_run_at = CollectionScheduler.calculate_next_run(wl.schedule)
        wl.status = WatchlistStatus.IDLE.value
        self.session.commit()
        return wl

    def disable_watchlist(
        self,
        watchlist_id: int,
        user: Optional[Any] = None,
        *,
        system_context: Optional[SystemContext] = None,
    ) -> Watchlist:
        wl = self.get_watchlist(watchlist_id)
        if not wl:
            raise ValueError(f"Watchlist ID {watchlist_id} not found.")
        self._authorize_write(user, system_context, wl.investigation_id, "disable a watchlist schedule")

        wl.enabled = False
        wl.next_run_at = None
        wl.status = WatchlistStatus.DISABLED.value
        self.session.commit()
        return wl

    def delete_watchlist(
        self,
        watchlist_id: int,
        user: Optional[Any] = None,
        *,
        system_context: Optional[SystemContext] = None,
    ) -> bool:
        wl = self.get_watchlist(watchlist_id)
        if not wl:
            return False
        self._authorize_write(user, system_context, wl.investigation_id, "delete a watchlist")
        self.session.delete(wl)
        self.session.commit()
        return True

    def run_watchlist(
        self,
        watchlist_id: int,
        user: Optional[Any] = None,
        system_context: Optional[SystemContext] = None,
        max_new_documents: Optional[int] = None,
    ) -> WatchlistRun:
        """
        Execute an analyst-defined Watchlist across its configured providers.
        Tracks deterministic monitoring state: NEW vs PREVIOUSLY_SEEN vs UPDATED.
        Isolates provider errors and commits complete run audit history.

        Service-boundary guarantees (same as CollectionOrchestrator):
        * requires an active ``user`` allowed to manage collection (and authorized for the
          watchlist's investigation, if any) or an explicit ``SystemContext``; fails closed;
        * refuses to start while settings.COLLECTION_KILL_SWITCH is engaged;
        * creates at most ``max_new_documents`` (default/maximum 10) NEW canonical Documents
          across the whole run;
        * writes a companion CollectionRun audit record (same ``run_id`` as the WatchlistRun,
          ``audit_metadata.watchlist_id``/``initiated_by``); see ``get_run_audit``.
        """
        watchlist = self.get_watchlist(watchlist_id)
        if not watchlist:
            raise ValueError(f"Watchlist ID {watchlist_id} not found.")

        operator = authorize_collection_operator(
            user, system_context if user is None else None, watchlist.investigation_id
        )
        if max_new_documents is None:
            effective_cap = DEFAULT_MAX_NEW_DOCUMENTS
        else:
            effective_cap = validate_max_new_documents(max_new_documents)
        ensure_kill_switch_released()

        run_id = f"WLRUN-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        started_at = datetime.now(timezone.utc)
        start_t = time.time()

        queries = watchlist.get_queries()
        providers = watchlist.get_providers()
        domains = [d.lower().strip() for d in watchlist.get_domains() if d.strip()]
        platforms = [p.lower().strip() for p in watchlist.get_platforms() if p.strip()]

        watchlist.status = WatchlistStatus.RUNNING.value

        run_rec = WatchlistRun(
            run_id=run_id,
            watchlist_id=watchlist.id,
            investigation_id=watchlist.investigation_id,
            started_at=started_at,
            status="RUNNING",
            providers_attempted_json="[]",
            items_discovered=0,
            items_new=0,
            items_seen=0,
            items_updated=0,
            items_failed=0,
            errors_json="[]",
            duration_seconds=0.0,
        )
        self.session.add(run_rec)

        base_audit = {
            "run_type": "watchlist",
            "watchlist_id": watchlist.id,
            "watchlist_run_id": run_id,
            "investigation_id": watchlist.investigation_id,
            "initiated_by": operator,
            "queries": queries,
            "providers": providers,
            "max_new_documents": effective_cap,
        }
        audit_rec = CollectionRun(
            run_id=run_id,
            job_id=None,
            started_at=started_at,
            status="RUNNING",
            providers_attempted_json="[]",
            items_discovered=0,
            items_new=0,
            items_duplicate=0,
            items_failed=0,
            errors_json="[]",
            duration_seconds=0.0,
        )
        audit_rec.set_audit_data(errors=[], audit_metadata=base_audit)
        self.session.add(audit_rec)
        # Persist RUNNING audit state before any content is ingested.
        self.session.commit()
        run_pk, audit_pk = run_rec.id, audit_rec.id
        from app.core import audit as _audit

        _audit.record(self.session, "watchlist.run.start", actor=str(operator), target=f"run:{run_id}",
                      details={"watchlist": watchlist.id, "max_new_documents": effective_cap})

        providers_attempted: List[str] = []
        errors: List[Dict[str, Any]] = []
        items_discovered = 0
        items_new = 0
        items_seen = 0
        items_updated = 0
        items_failed = 0
        # Canonical-document accounting (shared identity with CollectionRun metrics)
        docs_new = 0
        docs_new_snippet_only = 0
        docs_dup = 0
        records_rejected = 0
        records_filtered_out = 0
        records_unprocessed = 0
        requests_attempted = 0
        requests_failed = 0
        limit_reached = False

        for prov_key in providers:
            if limit_reached:
                break
            providers_attempted.append(prov_key)
            provider = self.registry.get_provider(prov_key)
            if not provider:
                errors.append({
                    "provider": prov_key,
                    "error": f"Unknown provider key '{prov_key}'",
                    "time": datetime.now(timezone.utc).isoformat(),
                })
                items_failed += 1
                requests_attempted += 1
                requests_failed += 1
                continue

            for query in queries:
                if limit_reached:
                    break
                requests_attempted += 1
                try:
                    # Failure isolation per provider and query
                    discovered = provider.discover(query=query)
                    items_discovered += len(discovered)

                    for idx, item in enumerate(discovered):
                        # Domain filtering if specified by watchlist
                        if domains:
                            item_domain = (item.source or "").lower()
                            item_url = (item.item_url or item.source_url or "").lower()
                            if not any(d in item_domain or d in item_url for d in domains):
                                records_filtered_out += 1
                                continue

                        # Platform filtering if specified by watchlist
                        if platforms:
                            item_plat = (item.platform or "").lower()
                            if not any(p in item_plat for p in platforms):
                                records_filtered_out += 1
                                continue

                        if not (item.title or item.content or item.snippet or item.item_url):
                            records_rejected += 1
                            items_failed += 1
                            continue

                        # Hard cap on NEW canonical documents across the whole watchlist run.
                        if docs_new >= effective_cap and is_new_canonical_document(self.session, item):
                            limit_reached = True
                            records_unprocessed += len(discovered) - idx
                            logger.info(
                                f"Watchlist #{watchlist.id} reached max_new_documents={effective_cap}; "
                                f"{records_unprocessed} item(s) left unprocessed."
                            )
                            break

                        try:
                            # Reconcile into Document + DocumentAppearance (idempotent 2-step)
                            doc, app, is_new_doc, is_new_app = ingest_collected_item(
                                session=self.session,
                                item=item,
                                investigation_id=watchlist.investigation_id,
                                run_id=run_id,
                            )
                            if is_new_doc:
                                docs_new += 1
                                if extract_canonical_text(item)[1]:
                                    docs_new_snippet_only += 1
                            else:
                                docs_dup += 1

                            # Deterministic monitoring state: NEW vs PREVIOUSLY_SEEN vs UPDATED
                            existing_match = (
                                self.session.query(WatchlistMatch)
                                .filter(
                                    WatchlistMatch.watchlist_id == watchlist.id,
                                    WatchlistMatch.content_hash == doc.content_hash,
                                    or_(
                                        WatchlistMatch.appearance_id == app.id,
                                        WatchlistMatch.document_id == doc.id,
                                    ),
                                )
                                .first()
                            )

                            now_ts = datetime.now(timezone.utc)
                            if not existing_match:
                                # Brand new item for this watchlist
                                new_match = WatchlistMatch(
                                    watchlist_id=watchlist.id,
                                    document_id=doc.id,
                                    appearance_id=app.id,
                                    external_id=item.external_id,
                                    content_hash=doc.content_hash,
                                    first_seen_at=now_ts,
                                    last_seen_at=now_ts,
                                    seen_count=1,
                                    match_state=MatchState.NEW.value,
                                    matched_query=query,
                                    matched_provider=prov_key,
                                )
                                self.session.add(new_match)
                                items_new += 1
                            else:
                                # Match already observed in previous run(s)
                                # Check if headline, url, or content was updated
                                is_updated = is_new_app  # New appearance or updated metadata
                                existing_match.last_seen_at = now_ts
                                existing_match.seen_count += 1
                                if is_updated:
                                    existing_match.match_state = MatchState.UPDATED.value
                                    items_updated += 1
                                else:
                                    existing_match.match_state = MatchState.PREVIOUSLY_SEEN.value
                                    items_seen += 1

                            if is_new_doc and docs_new >= effective_cap:
                                remaining = len(discovered) - (idx + 1)
                                if remaining > 0:
                                    limit_reached = True
                                    records_unprocessed += remaining
                                    break

                        except Exception as ingest_ex:
                            items_failed += 1
                            records_rejected += 1
                            err_msg = scrub_secrets(str(ingest_ex))
                            errors.append({
                                "provider": prov_key,
                                "query": query,
                                "item_title": item.title,
                                "error": err_msg,
                                "time": datetime.now(timezone.utc).isoformat(),
                            })

                except Exception as prov_ex:
                    # Isolate provider error so remaining providers and queries continue
                    items_failed += 1
                    requests_failed += 1
                    err_msg = scrub_secrets(str(prov_ex))
                    logger.warning(f"Watchlist #{watchlist.id} provider '{prov_key}' error on '{query}': {err_msg}")
                    errors.append({
                        "provider": prov_key,
                        "query": query,
                        "error": err_msg,
                        "time": datetime.now(timezone.utc).isoformat(),
                    })

        # Commit ingested content; on failure the audit records committed above survive.
        commit_failed = False
        records_rolled_back = 0
        try:
            self.session.commit()
        except Exception as commit_err:
            self.session.rollback()
            commit_failed = True
            records_rolled_back = docs_new + docs_dup
            docs_new = docs_new_snippet_only = docs_dup = 0
            items_new = items_seen = items_updated = 0
            err_msg = scrub_secrets(str(commit_err))
            logger.error(f"WatchlistRun {run_id}: ingestion commit failed and was rolled back: {err_msg}")
            errors.append({
                "provider": "database",
                "error": err_msg,
                "time": datetime.now(timezone.utc).isoformat(),
            })
            run_rec = self.session.get(WatchlistRun, run_pk) or run_rec
            audit_rec = self.session.get(CollectionRun, audit_pk) or audit_rec
            watchlist = self.get_watchlist(watchlist_id) or watchlist

        # Calculate run status
        duration = time.time() - start_t
        completed_at = datetime.now(timezone.utc)

        if commit_failed:
            final_status = "ERROR"
        elif items_failed == 0 and (items_discovered > 0 or len(errors) == 0):
            final_status = "PARTIAL" if limit_reached else "SUCCESS"
        elif items_discovered > 0 and items_failed > 0:
            final_status = "PARTIAL"
        else:
            final_status = "ERROR" if items_failed > 0 else "SUCCESS"

        run_rec.completed_at = completed_at
        run_rec.status = final_status
        run_rec.set_providers_attempted(providers_attempted)
        run_rec.items_discovered = items_discovered
        run_rec.items_new = items_new
        run_rec.items_seen = items_seen
        run_rec.items_updated = items_updated
        run_rec.items_failed = items_failed
        run_rec.set_errors(errors)
        run_rec.duration_seconds = round(duration, 3)

        audit_metadata = dict(base_audit)
        audit_metadata.update({
            "source_requests_attempted": requests_attempted,
            "successful_retrievals": requests_attempted - requests_failed,
            "failed_retrievals": requests_failed,
            "records_discovered": items_discovered,
            "records_ingested_new": docs_new,
            "records_ingested_new_full_text": docs_new - docs_new_snippet_only,
            "records_ingested_new_snippet_only": docs_new_snippet_only,
            "records_deduplicated": docs_dup,
            "records_rejected": records_rejected,
            "records_filtered_out": records_filtered_out,
            "limit_reached": limit_reached,
            "records_unprocessed_due_to_limit": records_unprocessed,
            "ingestion_commit_failed": commit_failed,
            "records_rolled_back": records_rolled_back,
            "watchlist_matches_new": items_new,
            "watchlist_matches_seen": items_seen,
            "watchlist_matches_updated": items_updated,
        })
        audit_rec.completed_at = completed_at
        audit_rec.status = {"SUCCESS": "SUCCESS", "PARTIAL": "PARTIAL_SUCCESS"}.get(final_status, "FAILED")
        audit_rec.set_providers_attempted(providers_attempted)
        audit_rec.items_discovered = items_discovered
        audit_rec.items_new = docs_new
        audit_rec.items_duplicate = docs_dup
        audit_rec.items_failed = items_failed
        audit_rec.set_audit_data(errors=errors, audit_metadata=audit_metadata)
        audit_rec.duration_seconds = round(duration, 3)

        # Update Watchlist metadata
        watchlist.last_run_at = completed_at
        if watchlist.enabled and watchlist.schedule != "manual":
            watchlist.next_run_at = CollectionScheduler.calculate_next_run(
                watchlist.schedule, base_time=completed_at
            )
            watchlist.status = WatchlistStatus.IDLE.value
        else:
            watchlist.status = final_status

        try:
            self.session.commit()
        except Exception as final_err:
            self.session.rollback()
            logger.critical(
                f"WatchlistRun {run_id} (operator={operator}) could not record final audit state; "
                f"RUNNING audit records remain persisted: {scrub_secrets(str(final_err))}"
            )
            raise
        _audit.record(self.session, "watchlist.run.finish", actor=str(operator), target=f"run:{run_id}",
                      outcome=str(final_status).lower(),
                      details={"watchlist": watchlist.id, "new": items_new, "failed": items_failed})
        logger.info(
            f"WatchlistRun {run_id} complete for Watchlist #{watchlist.id} by {operator}: "
            f"status={final_status}, new={items_new}, seen={items_seen}, updated={items_updated}, "
            f"failed={items_failed}, new_docs={docs_new}/{effective_cap}"
        )

        # Trigger deterministic change detection evaluation
        try:
            from app.change_detection.engine import ChangeDetectionEngine
            ChangeDetectionEngine(self.session).evaluate_watchlist(watchlist.id)
        except Exception as cd_ex:
            logger.warning(f"Change detection evaluation failed for Watchlist #{watchlist.id}: {cd_ex}")

        return run_rec

    def get_run_audit(self, run: Any) -> Dict[str, Any]:
        """
        Return the operator audit metadata (initiated_by, max_new_documents, limit_reached,
        canonical-document counts, ...) recorded for a WatchlistRun (instance or run_id).
        Empty dict for legacy runs executed before audit records were written.
        """
        run_id = run if isinstance(run, str) else getattr(run, "run_id", None)
        if not run_id:
            return {}
        rec = self.session.query(CollectionRun).filter_by(run_id=run_id).first()
        return rec.get_audit_metadata() if rec else {}

    def get_watchlist_matches(
        self,
        watchlist_id: int,
        state: Optional[str] = None,
        limit: int = 50,
    ) -> List[WatchlistMatch]:
        """Fetch matched items for a watchlist, optionally filtering by state (NEW, PREVIOUSLY_SEEN, UPDATED)."""
        q = self.session.query(WatchlistMatch).filter_by(watchlist_id=watchlist_id)
        if state:
            q = q.filter(WatchlistMatch.match_state == state)
        return q.order_by(WatchlistMatch.last_seen_at.desc()).limit(limit).all()
