"""
Watchlists Scheduler Module.
Evaluates due watchlists based on conservative schedules (disabled by default).
No unmanaged background daemon threads.
"""

from typing import List, Optional
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.database.models import Watchlist, WatchlistRun
from app.collection.scheduler import CollectionScheduler
from app.watchlists.service import WatchlistService
from app.collection.orchestrator import SystemContext
from app.core.logging import get_logger

logger = get_logger("watchlists.scheduler")


class WatchlistScheduler:
    """
    Lightweight schedule manager for persistent Watchlists.
    Recurring background execution is DISABLED by default.
    """

    def __init__(self, session: Session):
        self.session = session
        self.service = WatchlistService(session)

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

    def process_due_watchlists(self) -> List[WatchlistRun]:
        """
        Check for and execute any due watchlists deterministically.
        Updates next_run_at upon completion.
        """
        due_watchlists = self.get_due_watchlists()
        runs: List[WatchlistRun] = []
        for wl in due_watchlists:
            try:
                run_rec = self.service.run_watchlist(
                    wl.id, system_context=SystemContext(system_identity=f"watchlist_scheduler_{wl.id}")
                )
                runs.append(run_rec)
            except Exception as e:
                logger.error(f"Failed to process scheduled watchlist #{wl.id}: {e}")
        return runs
