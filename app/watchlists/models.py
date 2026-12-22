"""
Watchlists Domain Models & Enums.
Defines deterministic lifecycle states and monitoring classification types.
"""

from enum import Enum
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Any, List, Optional


class WatchlistStatus(str, Enum):
    NEVER_RUN = "NEVER_RUN"
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    ERROR = "ERROR"
    DISABLED = "DISABLED"


class MatchState(str, Enum):
    NEW = "NEW"
    PREVIOUSLY_SEEN = "PREVIOUSLY_SEEN"
    UPDATED = "UPDATED"


@dataclass
class WatchlistSummary:
    id: int
    name: str
    investigation_id: Optional[int]
    enabled: bool
    status: WatchlistStatus
    queries: List[str]
    providers: List[str]
    schedule: str
    last_run_at: Optional[datetime]
    next_run_at: Optional[datetime]
    new_items_count: int
    total_matches_count: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "investigation_id": self.investigation_id,
            "enabled": self.enabled,
            "status": self.status.value,
            "queries": self.queries,
            "providers": self.providers,
            "schedule": self.schedule,
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "next_run_at": self.next_run_at.isoformat() if self.next_run_at else None,
            "new_items_count": self.new_items_count,
            "total_matches_count": self.total_matches_count,
        }
