"""
Per-rerun UI context shared by all pages.

``app/main.py`` authenticates the user once per rerun and publishes it here; pages must call
these helpers (not re-query investigations ad hoc) so that service-boundary authorization
(app.investigations.access) is applied consistently everywhere.
"""

from __future__ import annotations

from typing import Any, List, Optional

import streamlit as st
from sqlalchemy.orm import Session

from app.core.config import settings

_USER_KEY = "_ui_current_user"


def set_ui_user(user: Any) -> None:
    st.session_state[_USER_KEY] = user


def get_ui_user() -> Any:
    """Authenticated User for this rerun (None only when AUTH_ENABLED=false for local dev)."""
    return st.session_state.get(_USER_KEY)


def auth_disabled() -> bool:
    return not bool(getattr(settings, "AUTH_ENABLED", True))


def accessible_investigations(session: Session) -> List[Any]:
    from app.investigations.access import get_accessible_investigations

    return get_accessible_investigations(session, get_ui_user())


def get_active_investigation(session: Session) -> Optional[Any]:
    """Active investigation if (and only if) the current user may access it."""
    from app.database.models import Investigation
    from app.investigations.access import can_view_investigation

    inv_id = st.session_state.get("active_investigation_id")
    if not inv_id:
        return None
    if not can_view_investigation(get_ui_user(), inv_id):
        return None
    return session.query(Investigation).filter_by(id=inv_id).first()


def collection_actor_kwargs(identity: str = "local_dev_operator") -> dict:
    """
    Keyword arguments identifying who is running a collection/watchlist/job from the UI.
    Authenticated users are passed through (and authorized at the service boundary). When
    authentication is disabled for isolated local development, an explicit, auditable
    SystemContext is used instead of an anonymous call.
    """
    user = get_ui_user()
    if user is not None:
        return {"user": user}
    if auth_disabled():
        from app.collection.orchestrator import SystemContext

        return {"system_context": SystemContext(system_identity=identity)}
    return {"user": None}
