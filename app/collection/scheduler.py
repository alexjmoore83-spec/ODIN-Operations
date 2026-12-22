"""
Collection Scheduler Module.
Manages job execution schedules with conservative defaults (disabled by default).
Supports manual trigger, hourly, daily, and custom interval evaluation.
"""

from typing import List, Optional, Any, Union
from datetime import datetime, timezone, timedelta
from sqlalchemy.orm import Session

from app.database.models import CollectionJob, CollectionRun, Watchlist, WatchlistRun, utcnow
from app.collection.orchestrator import CollectionOrchestrator, SystemContext
from app.core.logging import get_logger

logger = get_logger("collection.scheduler")


class CollectionScheduler:
    """
    Lightweight schedule manager for CollectionJobs and Watchlists.
    Recurring background execution is DISABLED by default.
    """

    def __init__(self, session: Session):
        self.session = session
        self.orchestrator = CollectionOrchestrator(session)

    @classmethod
    def calculate_next_run(cls, schedule: str, base_time: Optional[datetime] = None) -> Optional[datetime]:
        """
        Calculate next run timestamp based on schedule pattern.
        Supported: manual, hourly, daily, interval_N (minutes).
        """
        if not schedule or schedule.lower() == "manual":
            return None

        now = base_time or datetime.now(timezone.utc)
        sched_lower = schedule.lower().strip()

        if sched_lower == "hourly":
            return now + timedelta(hours=1)
        elif sched_lower == "daily":
            return now + timedelta(days=1)
        elif sched_lower.startswith("interval_"):
            try:
                mins = int(sched_lower.split("_")[1])
                return now + timedelta(minutes=mins)
            except Exception:
                return now + timedelta(hours=1)

        return None

    def get_due_jobs(self) -> List[CollectionJob]:
        """Return enabled jobs whose next_run_at timestamp has passed."""
        now = datetime.now(timezone.utc)
        return (
            self.session.query(CollectionJob)
            .filter(
                CollectionJob.enabled == True,
                CollectionJob.next_run_at <= now,
                CollectionJob.status != "RUNNING",
            )
            .all()
        )

    def trigger_job_manually(
        self,
        job_id: int,
        user: Optional[Any] = None,
        system_context: Optional[SystemContext] = None,
    ) -> CollectionRun:
        """Immediately execute a CollectionJob deterministically (attributed to ``user`` when given)."""
        return self.orchestrator.run_job(job_id, user=user, system_context=system_context)

    def enable_job_schedule(self, job_id: int, schedule: str) -> CollectionJob:
        """Enable recurring schedule for a job and calculate its first next_run_at."""
        job = self.session.query(CollectionJob).filter_by(id=job_id).first()
        if not job:
            raise ValueError(f"CollectionJob ID {job_id} not found.")

        job.schedule = schedule
        job.enabled = True
        job.next_run_at = self.calculate_next_run(schedule)
        job.status = "IDLE"
        self.session.commit()
        return job

    def disable_job_schedule(self, job_id: int) -> CollectionJob:
        """Disable recurring schedule for a job."""
        job = self.session.query(CollectionJob).filter_by(id=job_id).first()
        if not job:
            raise ValueError(f"CollectionJob ID {job_id} not found.")

        job.enabled = False
        job.next_run_at = None
        job.status = "DISABLED"
        self.session.commit()
        return job

    # ---------------------------------------------------------
    # Watchlist Scheduling Extensions
    # ---------------------------------------------------------

    def get_due_watchlists(self) -> List[Watchlist]:
        """Return enabled watchlists whose next_run_at timestamp has passed."""
        now = datetime.now(timezone.utc)
        return (
            self.session.query(Watchlist)
            .filter(
                Watchlist.enabled == True,
                Watchlist.next_run_at <= now,
                Watchlist.status != "RUNNING",
            )
            .all()
        )

    def enable_watchlist_schedule(
        self,
        watchlist_id: int,
        schedule: Optional[str] = None,
        user: Optional[Any] = None,
        system_context: Optional[SystemContext] = None,
    ) -> Watchlist:
        """Enable recurring schedule for a watchlist (authorized for the watchlist's case, fail closed)."""
        from app.watchlists.service import WatchlistService
        return WatchlistService(self.session).enable_watchlist(
            watchlist_id, schedule=schedule, user=user, system_context=system_context
        )

    def disable_watchlist_schedule(
        self,
        watchlist_id: int,
        user: Optional[Any] = None,
        system_context: Optional[SystemContext] = None,
    ) -> Watchlist:
        """Disable recurring schedule for a watchlist (authorized for the watchlist's case, fail closed)."""
        from app.watchlists.service import WatchlistService
        return WatchlistService(self.session).disable_watchlist(
            watchlist_id, user=user, system_context=system_context
        )

    def trigger_watchlist_manually(
        self,
        watchlist_id: int,
        user: Optional[Any] = None,
        system_context: Optional[SystemContext] = None,
    ) -> WatchlistRun:
        """Immediately execute a Watchlist. Requires an authorized ``user`` or explicit ``system_context``."""
        from app.watchlists.service import WatchlistService
        return WatchlistService(self.session).run_watchlist(
            watchlist_id, user=user, system_context=system_context
        )

    def process_due_watchlists(self) -> List[WatchlistRun]:
        """Check for and execute any due watchlists deterministically."""
        from app.watchlists.service import WatchlistService
        due_watchlists = self.get_due_watchlists()
        runs: List[WatchlistRun] = []
        service = WatchlistService(self.session)
        for wl in due_watchlists:
            try:
                run_rec = service.run_watchlist(
                    wl.id, system_context=SystemContext(system_identity=f"watchlist_scheduler_{wl.id}")
                )
                runs.append(run_rec)
            except Exception as e:
                logger.error(f"Failed to process scheduled watchlist #{wl.id}: {e}")
        return runs

    def process_due_jobs(self, include_watchlists: bool = True) -> List[Union[CollectionRun, WatchlistRun]]:
        """
        Check for and execute any due collection jobs and due watchlists.
        Safe to call from a scheduled cron or periodic check; does not run an unmanaged infinite loop.
        """
        due_jobs = self.get_due_jobs()
        runs: List[Union[CollectionRun, WatchlistRun]] = []
        for job in due_jobs:
            try:
                run_rec = self.orchestrator.run_job(job.id)
                runs.append(run_rec)
                # Reschedule next run
                job.next_run_at = self.calculate_next_run(job.schedule, base_time=run_rec.completed_at)
                self.session.commit()
            except Exception as e:
                logger.error(f"Failed to process scheduled job {job.id}: {e}")

        if include_watchlists:
            wl_runs = self.process_due_watchlists()
            runs.extend(wl_runs)

        return runs
