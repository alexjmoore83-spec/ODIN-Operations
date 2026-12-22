"""
Change Detection Service Module.
Coordinates evaluation, detection filtering, lifecycle updates, and grounded AI explanation.
"""

from typing import List, Optional, Dict, Any
from sqlalchemy.orm import Session

from app.database.models import Detection, Watchlist, Investigation
from app.change_detection.models import DetectionType, DetectionStatus, DetectionRuleConfig
from app.change_detection.engine import ChangeDetectionEngine
from app.ai.analyst_agent import AnalystAgent
from app.core.logging import get_logger
from app.investigations.access import require_case_action

logger = get_logger("change_detection.service")


class ChangeDetectionService:
    """
    High-level service managing deterministic change detections.
    """

    def __init__(self, session: Session, engine: Optional[ChangeDetectionEngine] = None):
        self.session = session
        self.engine = engine or ChangeDetectionEngine(session)

    def _authorize(self, user: Optional[Any], system_context: bool, investigation_id: Optional[int], action: str) -> None:
        """Fail-closed authorization resolved from the stored record's own case, never from a caller-supplied id."""
        require_case_action(user, investigation_id, action, system_context=system_context)

    def evaluate_watchlist(
        self, watchlist_id: int, user: Optional[Any] = None, *, system_context: bool = False
    ) -> List[Detection]:
        """Trigger change detection evaluation on a watchlist (requires access to the watchlist's case)."""
        wl = self.session.query(Watchlist).filter_by(id=watchlist_id).first()
        if wl is None:
            raise ValueError(f"Watchlist ID {watchlist_id} not found.")
        self._authorize(user, system_context, wl.investigation_id, "evaluate a watchlist")
        return self.engine.evaluate_watchlist(watchlist_id)

    def list_detections(
        self,
        watchlist_id: Optional[int] = None,
        investigation_id: Optional[int] = None,
        status: Optional[str] = None,
        detection_type: Optional[str] = None,
    ) -> List[Detection]:
        """
        List detections with optional filtering.
        Strictly preserves investigation scoping for investigation isolation.
        """
        q = self.session.query(Detection)

        if investigation_id is not None:
            q = q.filter(Detection.investigation_id == investigation_id)
        if watchlist_id is not None:
            q = q.filter(Detection.watchlist_id == watchlist_id)
        if status and status != "ALL":
            q = q.filter(Detection.status == status)
        if detection_type and detection_type != "ALL":
            q = q.filter(Detection.detection_type == detection_type)

        return q.order_by(Detection.id.desc()).all()

    def get_detection(self, detection_id: int) -> Optional[Detection]:
        """Retrieve a detection by primary key."""
        return self.session.query(Detection).filter_by(id=detection_id).first()

    def update_status(
        self, detection_id: int, new_status: str, user: Optional[Any] = None, *, system_context: bool = False
    ) -> Detection:
        """
        Update detection status (NEW -> REVIEWED -> DISMISSED). Requires access to the detection's case.
        """
        det = self.get_detection(detection_id)
        if not det:
            raise ValueError(f"Detection #{detection_id} not found.")
        self._authorize(user, system_context, self._detection_case(det), "update a detection")

        valid_statuses = {s.value for s in DetectionStatus}
        if new_status not in valid_statuses:
            raise ValueError(f"Invalid status '{new_status}'. Must be one of {valid_statuses}.")

        det.status = new_status
        self.session.commit()
        logger.info(f"Updated Detection #{det.id} status to {new_status}")
        return det

    def _detection_case(self, det: Detection) -> Optional[int]:
        """The case a detection belongs to: its own investigation, else its watchlist's."""
        if det.investigation_id is not None:
            return det.investigation_id
        wl = self.session.query(Watchlist).filter_by(id=det.watchlist_id).first()
        return wl.investigation_id if wl is not None else None

    def explain_detection(
        self, detection_id: int, user: Optional[Any] = None, *, system_context: bool = False
    ) -> Dict[str, Any]:
        """
        Produce a grounded AI explanation of a detection using the existing AnalystAgent.
        Preserves 4-part structure: OBSERVED, COMPUTED, INTERPRETED, NOT ESTABLISHED.
        Never invents EVID tokens.
        """
        det = self.get_detection(detection_id)
        if not det:
            raise ValueError(f"Detection #{detection_id} not found.")
        self._authorize(user, system_context, self._detection_case(det), "explain a detection")

        ev_tokens = ", ".join(det.get_evidence_ids()) if det.get_evidence_ids() else "None"
        query = (
            f"Explain this detection using only the available evidence:\n\n"
            f"Detection ID: DETECTION-{det.id:06d}\n"
            f"Type: {det.detection_type}\n"
            f"Title: {det.title}\n"
            f"Baseline: {det.baseline_value}\n"
            f"Current: {det.current_value}\n"
            f"Change: {det.change_value} ({det.change_percent or 'N/A'}%)\n"
            f"Computation Details: {det.description}\n"
            f"Associated Verified Evidence: {ev_tokens}\n\n"
            f"Strictly format your response with the 4 analytical sections:\n"
            f"1. OBSERVED (Primary Evidence Records)\n"
            f"2. COMPUTED (Deterministic Platform Metrics)\n"
            f"3. INTERPRETED (Plausible Analytical Hypotheses)\n"
            f"4. NOT ESTABLISHED (Epistemic Boundaries & Gaps)\n"
            f"Do not invent evidence tokens. Do not make definitive claims of intent or attribution."
        )

        agent = AnalystAgent(self.session)
        result = agent.answer_question(query, investigation_id=det.investigation_id, user=user)
        return {
            "detection_id": det.id,
            "detection_type": det.detection_type,
            "title": det.title,
            "synthesis": result.get("synthesis", ""),
            "citations": result.get("citations", []),
            "telemetry": result.get("routing_telemetry", {}),
        }
