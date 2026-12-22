"""
Collection Orchestrator Module.
Coordinates multi-provider execution with complete failure isolation,
idempotent deduplication/ingestion, and comprehensive CollectionRun audit logging.
"""

import time
import uuid
import json
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.database.models import CollectionJob, CollectionRun, utcnow
from app.collection.models import CollectionItem, CollectionResult, ProviderStatus
from app.collection.registry import get_collection_registry, CollectionProviderRegistry
from app.collection.deduplication import (
    ingest_collected_item,
    is_new_canonical_document,
    extract_canonical_text,
)
from app.collection.metrics import reconcile_collection_run_metrics  # noqa: F401 (re-exported contract)
from app.collection.policies import scrub_secrets
from app.collection.status import global_health_registry
from app.auth.models import User
from app.auth.rbac import can_manage_collection_and_watchlists
from app.collection.security import UnauthorizedCollectionError
from app.core.logging import get_logger

logger = get_logger("collection.orchestrator")

DEFAULT_MAX_NEW_DOCUMENTS = 10
MAX_ALLOWED_NEW_DOCUMENTS = 10  # Hard ceiling for user-initiated collections in Milestone 2B


class InvalidCollectionLimitError(ValueError):
    """Raised when max_new_documents is invalid, <= 0, > 10, or malformed."""
    pass


class CollectionKillSwitchEngagedError(RuntimeError):
    """Raised when settings.COLLECTION_KILL_SWITCH is engaged; no collection may start."""
    pass


def validate_max_new_documents(limit: Any) -> int:
    """
    Validate max_new_documents at the trusted service boundary.
    Rules:
    - Must be an integer (reject bool, float, str, None, etc.)
    - Must be >= 1 (reject <= 0)
    - Must be <= MAX_ALLOWED_NEW_DOCUMENTS (10)
    """
    if isinstance(limit, bool):
        raise InvalidCollectionLimitError("max_new_documents must be an integer, not boolean.")
    if not isinstance(limit, int):
        raise InvalidCollectionLimitError(
            f"max_new_documents must be an integer, got {type(limit).__name__}."
        )
    if limit <= 0:
        raise InvalidCollectionLimitError(
            f"max_new_documents must be a positive integer (>= 1), got {limit}."
        )
    if limit > MAX_ALLOWED_NEW_DOCUMENTS:
        raise InvalidCollectionLimitError(
            f"max_new_documents cannot exceed {MAX_ALLOWED_NEW_DOCUMENTS} for user-initiated collection, got {limit}."
        )
    return limit


class SystemContext:
    """Explicit internal system execution context for scheduled jobs and automated tasks."""
    def __init__(self, system_identity: str = "system_scheduler"):
        self.system_identity = system_identity


def kill_switch_engaged() -> bool:
    from app.core.config import settings

    return bool(getattr(settings, "COLLECTION_KILL_SWITCH", False))


def ensure_kill_switch_released() -> None:
    """Raise CollectionKillSwitchEngagedError when the global collection kill switch is on."""
    if kill_switch_engaged():
        from app.core import audit

        audit.record_default("collection.refused", actor="system:kill_switch", outcome="denied",
                             details={"reason": "kill_switch_engaged"})
        raise CollectionKillSwitchEngagedError(
            "Collection kill switch is engaged (COLLECTION_KILL_SWITCH=true); collection refused."
        )


def authorize_collection_operator(
    user: Optional[Any],
    system_context: Optional[SystemContext],
    investigation_id: Optional[int] = None,
) -> str:
    """
    Service-boundary authorization shared by collection jobs, on-demand collection and
    watchlists. Returns the operator label recorded in audit metadata.

    * ``user`` given: must be active, hold collection permissions and - when an
      investigation is targeted - be authorized for that investigation.
    * otherwise an explicit ``SystemContext`` is required. Anything else fails closed.
    """
    if user is not None:
        username = getattr(user, "username", "<unknown>")
        if not getattr(user, "is_active", False):
            raise UnauthorizedCollectionError(
                f"Inactive user '{username}' is not authorized to execute collection"
            )
        if not can_manage_collection_and_watchlists(user):
            raise UnauthorizedCollectionError(
                f"User '{username}' with role '{getattr(user, 'role', None)}' is not authorized to execute collection"
            )
        if investigation_id is not None:
            from app.investigations.access import can_view_investigation

            if not can_view_investigation(user, investigation_id):
                raise UnauthorizedCollectionError(
                    f"User '{username}' is not authorized for Investigation #{investigation_id}; "
                    "collection into that investigation is refused."
                )
        return username
    if isinstance(system_context, SystemContext):
        return f"SYSTEM ({system_context.system_identity})"
    raise UnauthorizedCollectionError(
        "Collection execution requires an authenticated, active User or explicit SystemContext. "
        "Unauthenticated invocation is strictly prohibited."
    )


class CollectionOrchestrator:
    """
    Executes collection queries across providers with resilient failure isolation.
    If one provider fails, all other providers execute independently.
    Audits every run to the database via CollectionRun records.
    """

    def __init__(
        self,
        session: Session,
        registry: Optional[CollectionProviderRegistry] = None,
    ):
        self.session = session
        self.registry = registry or get_collection_registry()

    def run_job(
        self,
        job_id: int,
        user: Optional[User] = None,
        system_context: Optional[SystemContext] = None,
    ) -> CollectionRun:
        """
        Execute an existing saved CollectionJob by its primary key.

        ``user`` (UI-triggered runs): the run is attributed to and authorized for that user,
        including investigation access for the job's investigation.
        Without a user the run executes under ``system_context`` (default
        ``SystemContext("job_<id>")``), as used by the scheduler.
        """
        job = self.session.query(CollectionJob).filter_by(id=job_id).first()
        if not job:
            raise ValueError(f"CollectionJob ID {job_id} not found.")

        queries = job.get_queries()
        providers = job.get_providers()
        investigation_id = job.investigation_id

        if user is None and system_context is None:
            system_context = SystemContext(system_identity=f"job_{job.id}")

        # Authorize and check the kill switch BEFORE flipping the job to RUNNING so a
        # refused run never leaves the job stuck in RUNNING.
        authorize_collection_operator(user, system_context if user is None else None, investigation_id)
        ensure_kill_switch_released()

        job.status = "RUNNING"
        self.session.commit()

        try:
            run_rec = self.execute_collection(
                queries=queries,
                provider_keys=providers,
                job_id=job.id,
                investigation_id=investigation_id,
                user=user,
                system_context=system_context if user is None else None,
                max_new_documents=DEFAULT_MAX_NEW_DOCUMENTS,
            )
        except Exception:
            self.session.rollback()
            job = self.session.query(CollectionJob).filter_by(id=job_id).first()
            if job is not None:
                job.status = "FAILED"
                self.session.commit()
            raise

        job.last_run_at = run_rec.completed_at or utcnow()
        job.status = "IDLE" if job.enabled else "COMPLETED"
        self.session.commit()

        return run_rec

    def execute_collection(
        self,
        queries: List[str],
        provider_keys: List[str],
        job_id: Optional[int] = None,
        investigation_id: Optional[int] = None,
        parameters: Optional[Dict[str, Any]] = None,
        user: Optional[User] = None,
        system_context: Optional[SystemContext] = None,
        initiated_by: Optional[str] = None,
        max_new_documents: Optional[int] = None,
    ) -> CollectionRun:
        """
        Core multi-query, multi-provider execution loop with failure isolation,
        idempotent ingestion, hard ingestion limits, and comprehensive auditable lifecycle logging.
        Enforces fail-closed authorization and hard cap limits at the service boundary.
        """
        # Service boundary authorization: authenticated active User (with investigation
        # access when an investigation is targeted) or explicit SystemContext.
        operator = authorize_collection_operator(user, system_context, investigation_id)

        # Service boundary validation: enforce hard cap on newly created canonical documents
        if max_new_documents is None:
            effective_max_new_docs = DEFAULT_MAX_NEW_DOCUMENTS
        else:
            effective_max_new_docs = validate_max_new_documents(max_new_documents)

        ensure_kill_switch_released()

        run_id = f"RUN-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        started_at = datetime.now(timezone.utc)
        start_t = time.time()

        # Normalize queries
        clean_queries = [q.strip() for q in queries if q and q.strip()]
        if not clean_queries:
            clean_queries = ["*"]

        # Normalize provider keys
        clean_keys = [k.strip().lower() for k in provider_keys if k and k.strip()]
        if not clean_keys:
            # Default to primary free news collectors
            clean_keys = ["google_news", "gdelt"]

        # Ensure an auditable CollectionJob exists to track investigation linkage
        if job_id is None:
            job = CollectionJob(
                name=f"On-Demand ({operator})",
                investigation_id=investigation_id,
                queries_json=json.dumps(clean_queries),
                providers_json=json.dumps(clean_keys),
                schedule="manual",
                enabled=False,
                status="RUNNING",
            )
            self.session.add(job)
            self.session.flush()
            job_id = job.id

        base_audit = {
            "investigation_id": investigation_id,
            "initiated_by": operator,
            "queries": clean_queries,
            "parameters": scrub_secrets(parameters or {}),
            "max_new_documents": effective_max_new_docs,
        }

        run_rec = CollectionRun(
            run_id=run_id,
            job_id=job_id,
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
        run_rec.set_audit_data(errors=[], audit_metadata=base_audit)
        self.session.add(run_rec)
        # Persist the RUNNING audit record up front so that a later rollback of ingested
        # content can never erase the fact that this run happened (or who started it).
        self.session.commit()
        run_pk = run_rec.id
        from app.core import audit as _audit

        _audit.record(self.session, "collection.start", actor=str(operator), target=f"run:{run_id}",
                      details={"investigation": investigation_id, "providers": ",".join(clean_keys),
                               "queries": len(clean_queries), "max_new_documents": effective_max_new_docs})

        providers_attempted: List[str] = []
        errors: List[Dict[str, Any]] = []
        rejection_reasons: List[Dict[str, Any]] = []
        requests_attempted = 0
        requests_successful = 0
        requests_failed = 0
        records_rejected = 0
        total_discovered = 0
        total_new = 0
        total_new_snippet_only = 0
        total_dup = 0
        total_failed = 0
        limit_reached = False
        records_unprocessed_due_to_limit = 0

        for prov_key in clean_keys:
            if limit_reached:
                break
            providers_attempted.append(prov_key)
            provider = self.registry.get_provider(prov_key)

            if not provider:
                requests_attempted += 1
                requests_failed += 1
                total_failed += 1
                errors.append({
                    "provider": prov_key,
                    "error": f"Unknown provider key '{prov_key}'",
                    "time": datetime.now(timezone.utc).isoformat(),
                })
                continue

            for query in clean_queries:
                if limit_reached:
                    break
                requests_attempted += 1
                try:
                    # Failure isolation: individual provider discover wrapped in try/except
                    discovered_items = provider.discover(query=query, parameters=parameters)
                    requests_successful += 1
                    total_discovered += len(discovered_items)

                    for idx, item in enumerate(discovered_items):
                        if limit_reached:
                            records_unprocessed_due_to_limit += (len(discovered_items) - idx)
                            break

                        # Validate item has minimal usable identity
                        if not item or not (item.title or item.content or item.snippet or item.item_url):
                            records_rejected += 1
                            total_failed += 1
                            rejection_reasons.append({
                                "provider": prov_key,
                                "item_title": getattr(item, "title", "None"),
                                "reason": "Missing content, title, and URL",
                            })
                            continue

                        # Check whether this item would create a new canonical document
                        is_new_target = is_new_canonical_document(self.session, item)

                        # Enforce cap immediately before any operation that could create a new canonical document
                        if is_new_target and total_new >= effective_max_new_docs:
                            limit_reached = True
                            records_unprocessed_due_to_limit += (len(discovered_items) - idx)
                            logger.info(
                                f"Reached max_new_documents limit of {effective_max_new_docs}. "
                                f"Halting collection; {records_unprocessed_due_to_limit} items unprocessed."
                            )
                            break

                        try:
                            # Reconcile into Document + DocumentAppearance
                            doc, app, is_new_doc, is_new_app = ingest_collected_item(
                                session=self.session,
                                item=item,
                                investigation_id=investigation_id,
                                run_id=run_id,
                            )
                            if is_new_doc:
                                total_new += 1
                                if extract_canonical_text(item)[1]:
                                    total_new_snippet_only += 1
                                if total_new >= effective_max_new_docs:
                                    limit_reached = True
                                    remaining = len(discovered_items) - (idx + 1)
                                    records_unprocessed_due_to_limit += remaining
                                    logger.info(
                                        f"Reached max_new_documents limit of {effective_max_new_docs} "
                                        f"after ingesting item '{item.title}'. Halting collection; {remaining} items in feed unprocessed."
                                    )
                                    break
                            else:
                                total_dup += 1
                        except Exception as ingest_err:
                            total_failed += 1
                            records_rejected += 1
                            err_msg = scrub_secrets(str(ingest_err))
                            logger.error(f"Ingestion failed for item '{item.title}': {err_msg}")
                            errors.append({
                                "provider": prov_key,
                                "query": query,
                                "item_title": item.title,
                                "error": err_msg,
                                "time": datetime.now(timezone.utc).isoformat(),
                            })
                            rejection_reasons.append({
                                "provider": prov_key,
                                "item_title": item.title,
                                "reason": err_msg,
                            })

                except Exception as prov_err:
                    # Isolate provider error and continue loop
                    requests_failed += 1
                    total_failed += 1
                    sanitized_err = scrub_secrets(str(prov_err))
                    logger.warning(
                        f"Collection provider '{prov_key}' failed on query '{query}': {sanitized_err}"
                    )
                    errors.append({
                        "provider": prov_key,
                        "query": query,
                        "error": sanitized_err,
                        "time": datetime.now(timezone.utc).isoformat(),
                    })
                    global_health_registry.record_failure(
                        prov_key, sanitized_err, "EXECUTION_ERROR"
                    )

        # Commit ingested items. If this fails, everything ingested in this run is rolled back,
        # but the audit record (committed above) survives and is updated to FAILED below.
        commit_failed = False
        records_rolled_back = 0
        try:
            self.session.commit()
        except Exception as commit_err:
            self.session.rollback()
            commit_failed = True
            records_rolled_back = total_new + total_dup
            logger.error(
                f"Collection run {run_id}: final ingestion commit failed and was rolled back "
                f"({records_rolled_back} records discarded): {scrub_secrets(str(commit_err))}"
            )
            errors.append({
                "provider": "database",
                "error": scrub_secrets(str(commit_err)),
                "time": datetime.now(timezone.utc).isoformat(),
            })
            total_new = 0
            total_new_snippet_only = 0
            total_dup = 0

        # Calculate final run audit statistics
        duration = time.time() - start_t
        completed_at = datetime.now(timezone.utc)

        if commit_failed:
            final_status = "FAILED"
        elif limit_reached and records_unprocessed_due_to_limit > 0:
            final_status = "PARTIAL_SUCCESS"
        elif requests_failed == 0 and total_failed == 0 and records_rejected == 0:
            final_status = "SUCCESS"
        elif requests_successful > 0 or total_discovered > 0 or total_new > 0 or total_dup > 0:
            final_status = "PARTIAL_SUCCESS"
        else:
            final_status = "FAILED"

        audit_metadata = dict(base_audit)
        audit_metadata.update({
            "source_requests_attempted": requests_attempted,
            "successful_retrievals": requests_successful,
            "failed_retrievals": requests_failed,
            "records_discovered": total_discovered,
            "records_ingested_new": total_new,
            "records_ingested_new_full_text": total_new - total_new_snippet_only,
            "records_ingested_new_snippet_only": total_new_snippet_only,
            "records_deduplicated": total_dup,
            "records_rejected": records_rejected,
            "rejection_reasons": rejection_reasons,
            "limit_reached": limit_reached,
            "records_unprocessed_due_to_limit": records_unprocessed_due_to_limit,
            "ingestion_commit_failed": commit_failed,
            "records_rolled_back": records_rolled_back,
        })

        if commit_failed:
            # After rollback the instance may be expired/detached; reload it by primary key.
            run_rec = self.session.get(CollectionRun, run_pk) or run_rec

        run_rec.completed_at = completed_at
        run_rec.status = final_status
        run_rec.set_providers_attempted(providers_attempted)
        run_rec.items_discovered = total_discovered
        run_rec.items_new = total_new
        run_rec.items_duplicate = total_dup
        run_rec.items_failed = total_failed
        run_rec.set_audit_data(errors=errors, audit_metadata=audit_metadata)
        run_rec.duration_seconds = round(duration, 3)

        if job_id:
            parent_job = self.session.query(CollectionJob).filter_by(id=job_id).first()
            if parent_job:
                parent_job.last_run_at = completed_at
                parent_job.status = "IDLE" if parent_job.enabled else "COMPLETED"

        try:
            self.session.commit()
        except Exception as final_err:
            self.session.rollback()
            logger.critical(
                f"Collection run {run_id} (CollectionRun pk={run_pk}, operator={operator}) could not "
                f"record its final audit state; the RUNNING audit record remains persisted: "
                f"{scrub_secrets(str(final_err))}"
            )
            raise

        _audit.record(self.session, "collection.finish", actor=str(operator), target=f"run:{run_id}",
                      outcome=str(final_status).lower(),
                      details={"discovered": total_discovered, "new": total_new, "failed": total_failed})
        logger.info(
            f"Collection run {run_id} completed: status={final_status}, "
            f"requests={requests_successful}/{requests_attempted}, "
            f"discovered={total_discovered}, new={total_new}, dup={total_dup}, failed={total_failed}"
        )

        return run_rec
