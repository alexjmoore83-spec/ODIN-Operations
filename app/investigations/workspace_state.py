"""
Multi-Panel Investigation Workspace State Engine.
Manages persistent session state keys, object selections across panels,
and handles clean state transitions when switching investigations.
"""

from typing import Optional, Dict, Any

WORKSPACE_STATE_DEFAULTS = {
    "active_investigation_id": None,
    "last_workspace_investigation_id": None,
    "selected_evidence_id": None,
    "selected_network_node": None,
    "selected_geo_feature": None,
    "selected_propagation_event": None,
    "active_analysis_canvas": "🕸️ NETWORK",
    "inspector_active_mode": "AUTO",
}


def init_workspace_state(state: Dict[str, Any]) -> None:
    """Ensure all required workspace keys exist in the session state dictionary."""
    for key, val in WORKSPACE_STATE_DEFAULTS.items():
        if key not in state:
            state[key] = val


def clear_workspace_selections(state: Dict[str, Any]) -> None:
    """Clear all object selections across panels."""
    state["selected_evidence_id"] = None
    state["selected_network_node"] = None
    state["selected_geo_feature"] = None
    state["selected_propagation_event"] = None
    state.pop("ws_inv_picker", None)


def switch_active_investigation(state: Dict[str, Any], new_inv_id: Optional[int]) -> bool:
    """
    Switch active investigation. If the investigation ID changed,
    clear incompatible object selections to prevent cross-case state leaks.
    Returns True if an investigation change occurred.
    """
    init_workspace_state(state)
    current_id = state.get("active_investigation_id")
    if current_id != new_inv_id:
        state["active_investigation_id"] = new_inv_id
        state["last_workspace_investigation_id"] = new_inv_id
        clear_workspace_selections(state)
        return True
    return False


def set_selected_evidence(state: Dict[str, Any], evidence_id: Optional[str]) -> None:
    """Set the selected evidence ID and set inspector focus."""
    init_workspace_state(state)
    state["selected_evidence_id"] = evidence_id
    if evidence_id:
        state["inspector_active_mode"] = "EVIDENCE"


def set_selected_network_node(state: Dict[str, Any], node_id: Optional[str]) -> None:
    """Set the selected network node and set inspector focus."""
    init_workspace_state(state)
    state["selected_network_node"] = node_id
    if node_id:
        state["inspector_active_mode"] = "NETWORK_NODE"


def set_selected_geo_feature(state: Dict[str, Any], feature: Optional[Dict[str, Any]]) -> None:
    """Set the selected geospatial locus and set inspector focus."""
    init_workspace_state(state)
    state["selected_geo_feature"] = feature
    if feature:
        state["inspector_active_mode"] = "GEO_FEATURE"


def set_selected_propagation_event(state: Dict[str, Any], event: Optional[Dict[str, Any]]) -> None:
    """Set the selected propagation event and set inspector focus."""
    init_workspace_state(state)
    state["selected_propagation_event"] = event
    if event:
        state["inspector_active_mode"] = "PROPAGATION_EVENT"


def set_active_analysis_canvas(state: Dict[str, Any], canvas_name: str) -> None:
    """Set the active central analysis canvas tab."""
    init_workspace_state(state)
    state["active_analysis_canvas"] = canvas_name
