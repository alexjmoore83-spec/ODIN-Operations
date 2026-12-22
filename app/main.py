"""
Main Application Entrypoint for Streamlit UI.
ODIN Operations (Beta v0.1).
Integrates the 14 analytical workspace pages into one authenticated workstation shell.
"""

import os
import streamlit as st
import sys
from pathlib import Path
from typing import List, Optional, Dict

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.database.session import init_db, SessionLocal
from app.database.models import Investigation
from app.ui.theme import apply_custom_css, get_theme_mode, set_theme_mode
from app.ui.dashboard import render_home_dashboard
from app.ui.narratives import render_narratives_view
from app.ui.networks import render_networks_view
from app.ui.timeline import render_propagation_view
from app.ui.investigations import render_investigations_view
from app.ui.evidence import render_evidence_view
from app.ui.collection_view import render_collection_view
from app.ui.osint_view import render_osint_view
from app.ui.ai_assistant import render_ai_assistant_view
from app.ui.reports import render_reports_view
from app.ui.settings_view import render_settings_view
from app.ui.geospatial import render_geospatial_view
from app.ui.workspace import render_multi_panel_workspace
from app.ui.integrity import render_integrity_view
from app.auth import (
    require_authenticated_user,
    render_user_sidebar_controls,
    Role,
)
from app.investigations.access import get_accessible_investigations
from app.ui.context import set_ui_user
from app.ui.components import (
    esc,
    render_brand_block,
    render_scope_card,
    render_sidebar_label,
)

# Navigation Mappings & Canonical Slugs
NAV_OPTIONS = [
    "🏠 HOME",
    "🔬 WORKSPACE",
    "🧪 INTEGRITY",
    "📢 NARRATIVES",
    "🕸️ NETWORKS",
    "🌊 PROPAGATION",
    "🗺️ GEOSPATIAL",
    "🔎 INVESTIGATIONS",
    "📁 EVIDENCE",
    "📡 COLLECTION",
    "🛰️ OSINT TOOLS",
    "🤖 AI ANALYST",
    "📑 REPORTS",
    "⚙️ SETTINGS",
]

NAV_SLUG_MAP: Dict[str, str] = {
    "🏠 HOME": "home",
    "🔬 WORKSPACE": "workspace",
    "🧪 INTEGRITY": "integrity",
    "📢 NARRATIVES": "narratives",
    "🕸️ NETWORKS": "networks",
    "🌊 PROPAGATION": "propagation",
    "🗺️ GEOSPATIAL": "geospatial",
    "🔎 INVESTIGATIONS": "investigations",
    "📁 EVIDENCE": "evidence",
    "📡 COLLECTION": "collection",
    "🛰️ OSINT TOOLS": "osint",
    "🤖 AI ANALYST": "ai_analyst",
    "📑 REPORTS": "reports",
    "⚙️ SETTINGS": "settings",
}

SLUG_ALIASES: Dict[str, str] = {
    "home": "🏠 HOME",
    "workspace": "🔬 WORKSPACE",
    "integrity": "🧪 INTEGRITY",
    "integrity_analysis": "🧪 INTEGRITY",
    "claims": "🧪 INTEGRITY",
    "attribution": "🧪 INTEGRITY",
    "narratives": "📢 NARRATIVES",
    "narrative": "📢 NARRATIVES",
    "networks": "🕸️ NETWORKS",
    "network": "🕸️ NETWORKS",
    "propagation": "🌊 PROPAGATION",
    "geospatial": "🗺️ GEOSPATIAL",
    "geo": "🗺️ GEOSPATIAL",
    "investigations": "🔎 INVESTIGATIONS",
    "investigation": "🔎 INVESTIGATIONS",
    "evidence": "📁 EVIDENCE",
    "collection": "📡 COLLECTION",
    "collect": "📡 COLLECTION",
    "osint": "🛰️ OSINT TOOLS",
    "osint_tools": "🛰️ OSINT TOOLS",
    "osint tools": "🛰️ OSINT TOOLS",
    "tools": "🛰️ OSINT TOOLS",
    "ai": "🤖 AI ANALYST",
    "ai_analyst": "🤖 AI ANALYST",
    "ai analyst": "🤖 AI ANALYST",
    "analyst": "🤖 AI ANALYST",
    "reports": "📑 REPORTS",
    "report": "📑 REPORTS",
    "settings": "⚙️ SETTINGS",
    "setting": "⚙️ SETTINGS",
}


def resolve_nav_option(nav_param: Optional[str], options: List[str]) -> str:
    """Resolve an incoming query parameter string to an allowed navigation option.
    Safely falls back to options[0] (Home) if missing, invalid, or unauthorized.
    """
    if not nav_param:
        return options[0]
    clean = str(nav_param).lower().strip()
    if clean in SLUG_ALIASES:
        target = SLUG_ALIASES[clean]
        if target in options:
            return target
    normalized = clean.replace("_", " ").replace("-", " ")
    for opt in options:
        if normalized in opt.lower():
            return opt
    return options[0]


# Page Config
st.set_page_config(
    page_title="ODIN Operations · OSINT Analytics Workstation",
    page_icon=str(BASE_DIR / "app" / "ui" / "assets" / "app_icon_256.png"),
    layout="wide",
    initial_sidebar_state="expanded",
)

# Apply analytical theme styling
current_theme_mode = get_theme_mode()
apply_custom_css(current_theme_mode)


@st.cache_resource(show_spinner=False)
def _ensure_schema_once() -> bool:
    """Create any *missing* tables once per server process (Alembic remains authoritative)."""
    init_db()
    return True


_ensure_schema_once()


def get_session():
    """
    Retrieve the per-browser-session SQLAlchemy session.

    The session lives in st.session_state so ORM objects held in widget state stay attached,
    but every rerun starts from fresh database state (expire_all) and recovers from a failed
    transaction left by a previous rerun (rollback) instead of surfacing stale data or
    PendingRollbackError.
    """
    if "db_session" not in st.session_state:
        st.session_state.db_session = SessionLocal()
    session = st.session_state.db_session
    try:
        if session.in_transaction() and not session.is_active:
            session.rollback()
        session.expire_all()
    except Exception:
        try:
            session.rollback()
        except Exception:
            st.session_state.db_session = SessionLocal()
            session = st.session_state.db_session
    return session


def main():
    session = get_session()
    try:
        _run_app(session)
    finally:
        # Return the pooled connection at the end of EVERY rerun (including st.stop() paths). Without this each browser session keeps
        # a transaction open between reruns, which is harmless on SQLite but exhausts the PostgreSQL pool (QueuePool limit) as
        # sessions accumulate. Objects stay attached (rollback expires them; get_session() already expires on every rerun).
        try:
            if session.in_transaction():
                session.rollback()
        except Exception:
            pass


def _run_app(session):
    # Enforce Authentication & Identity Guard (RC1 Phase 1)
    auth_on = bool(getattr(settings, "AUTH_ENABLED", True))
    if auth_on:
        current_user = require_authenticated_user()
    else:
        from app.auth.local import local_workstation_user

        current_user = local_workstation_user()
    set_ui_user(current_user)

    # Initialize Active Investigation Scope state
    if "active_investigation_id" not in st.session_state:
        inv_param = st.query_params.get("inv")
        if inv_param:
            try:
                st.session_state["active_investigation_id"] = int(inv_param)
            except (ValueError, TypeError):
                st.session_state["active_investigation_id"] = None
        else:
            st.session_state["active_investigation_id"] = None

    # Sidebar brand identity
    env_label = ("Desktop · offline" if os.environ.get("ODIN_DESKTOP") == "1" else settings.APP_ENV) + f" · v{settings.APP_VERSION}"
    render_brand_block(env_label, container=st.sidebar)

    # Render authenticated operator controls in sidebar
    if current_user and auth_on:
        render_user_sidebar_controls(current_user)

    # Theme Mode Selector in Sidebar
    active_theme = get_theme_mode()
    th_col1, th_col2 = st.sidebar.columns(2)
    with th_col1:
        if st.button("🌙 Dark", key="sb_btn_dark", type="primary" if active_theme == "dark" else "secondary", use_container_width=True):
            set_theme_mode("dark")
            st.rerun()
    with th_col2:
        if st.button("☀️ Light", key="sb_btn_light", type="primary" if active_theme == "light" else "secondary", use_container_width=True):
            set_theme_mode("light")
            st.rerun()

    nav_options = [
        "🏠 HOME",
        "🔬 WORKSPACE",
        "🧪 INTEGRITY",
        "📢 NARRATIVES",
        "🕸️ NETWORKS",
        "🌊 PROPAGATION",
        "🗺️ GEOSPATIAL",
        "🔎 INVESTIGATIONS",
        "📁 EVIDENCE",
        "📡 COLLECTION",
        "🛰️ OSINT TOOLS",
        "🤖 AI ANALYST",
        "📑 REPORTS",
    ]
    if not current_user or current_user.role == Role.ADMIN:
        nav_options.append("⚙️ SETTINGS")

    # Navigation State & Query Parameter Synchronization
    current_param = st.query_params.get("nav")
    last_synced_param = st.session_state.get("_last_synced_nav_param")

    if "main_nav_selection" not in st.session_state:
        # Browser refresh or initial load with empty session state
        target_option = resolve_nav_option(current_param, nav_options)
        st.session_state["main_nav_selection"] = target_option
        st.session_state["_last_synced_nav_param"] = current_param
    elif current_param and current_param != last_synced_param:
        # Query parameter changed externally (e.g. browser history or in-app link)
        target_option = resolve_nav_option(current_param, nav_options)
        st.session_state["main_nav_selection"] = target_option
        st.session_state["_last_synced_nav_param"] = current_param
    elif st.session_state.get("main_nav_selection") not in nav_options:
        # Safety fallback if stored option is no longer permitted (e.g. role change)
        st.session_state["main_nav_selection"] = nav_options[0]

    render_sidebar_label("Workspaces", container=st.sidebar)
    selected_nav = st.sidebar.radio(
        "Navigation Workspace:",
        nav_options,
        key="main_nav_selection",
        label_visibility="collapsed",
    )

    # Synchronize active selection back to query parameters without triggering rerun
    current_slug = NAV_SLUG_MAP.get(selected_nav, "home")
    if st.query_params.get("nav") != current_slug:
        st.query_params["nav"] = current_slug
    st.session_state["_last_synced_nav_param"] = current_slug

    # Active Investigation Workspace Scope Section
    render_sidebar_label("Investigation context", container=st.sidebar)

    # Service-level access control (admins: all; analysts: authorized cases only).
    all_investigations = get_accessible_investigations(session, current_user)
    inv_map = {inv.id: inv for inv in all_investigations}

    current_scope_id = st.session_state.get("active_investigation_id")
    inv_param = st.query_params.get("inv")
    if inv_param:
        try:
            param_id = int(inv_param)
            if param_id in inv_map:
                current_scope_id = param_id
                st.session_state["active_investigation_id"] = param_id
        except (ValueError, TypeError):
            pass

    if current_scope_id and current_scope_id not in inv_map:
        st.session_state["active_investigation_id"] = None
        current_scope_id = None

    scope_options = [0] + [inv.id for inv in all_investigations]
    scope_index = scope_options.index(current_scope_id) if current_scope_id in scope_options else 0

    def format_scope(val: int) -> str:
        if val == 0:
            return "Global (Unscoped Catalog)"
        inv = inv_map.get(val)
        if inv:
            return f"#{inv.id}: {inv.title[:24]} [{inv.status}]"
        return f"Investigation #{val}"

    selected_scope_val = st.sidebar.selectbox(
        "Active Scope:",
        options=scope_options,
        index=scope_index,
        format_func=format_scope,
        label_visibility="collapsed",
    )
    new_scope_id = selected_scope_val if selected_scope_val != 0 else None
    if new_scope_id != current_scope_id:
        st.session_state["active_investigation_id"] = new_scope_id
        st.session_state["selected_evidence_id"] = None
        st.session_state["selected_network_node"] = None
        st.session_state["selected_geo_feature"] = None
        st.session_state["selected_propagation_event"] = None
        if new_scope_id:
            st.query_params["inv"] = str(new_scope_id)
        elif "inv" in st.query_params:
            try:
                del st.query_params["inv"]
            except Exception:
                pass
        st.rerun()

    if current_scope_id and current_scope_id in inv_map:
        active_inv = inv_map[current_scope_id]
        render_scope_card(active_inv, len(active_inv.evidence_items), container=st.sidebar)
        if st.sidebar.button("✕ Clear Active Scope", key="btn_clear_active_scope", use_container_width=True):
            st.session_state["active_investigation_id"] = None
            st.session_state["selected_evidence_id"] = None
            st.session_state["selected_network_node"] = None
            st.session_state["selected_geo_feature"] = None
            st.session_state["selected_propagation_event"] = None
            if "inv" in st.query_params:
                try:
                    del st.query_params["inv"]
                except Exception:
                    pass
            st.rerun()
    else:
        render_scope_card(None, container=st.sidebar)

    # Sidebar system status indicators
    render_sidebar_label("AI telemetry", container=st.sidebar)

    last_tel = st.session_state.get("last_ai_telemetry")
    if last_tel:
        disp_provider = last_tel.get("service") or last_tel.get("provider_name") or last_tel.get("selected_provider", "Mock")
        disp_model = last_tel.get("model") or last_tel.get("model_used") or last_tel.get("selected_model", "default")
        disp_route = last_tel.get("route") or last_tel.get("route_badge", "Direct")
        disp_runtime = last_tel.get("runtime") or "Mock/offline"
    else:
        # Awaiting first query execution; display authoritative standby status
        disp_provider = "Standby (No Requests)"
        disp_model = "None (Awaiting Request)"
        disp_route = f"{settings.AI_ROUTING_MODE.title()} (Configured)"
        disp_runtime = "N/A"

    st.sidebar.markdown(
        f"""<div class="telemetry-box" style="font-size: 0.72rem;">
<div>PROVIDER <strong style="color: var(--text-primary);">{esc(disp_provider)}</strong></div>
<div>MODEL <span style="color: var(--text-secondary);">{esc(disp_model)}</span></div>
<div>ROUTE <span style="color: var(--accent-cyan);">{esc(disp_route)}</span></div>
<div>RUNTIME <span style="color: var(--text-dim);">{esc(disp_runtime)}</span></div>
</div>""",
        unsafe_allow_html=True,
    )

    # Route Views
    if "HOME" in selected_nav:
        render_home_dashboard(session)
    elif "WORKSPACE" in selected_nav:
        render_multi_panel_workspace(session)
    elif "INTEGRITY" in selected_nav:
        render_integrity_view(session)
    elif "NARRATIVES" in selected_nav:
        render_narratives_view(session)
    elif "NETWORKS" in selected_nav:
        render_networks_view(session)
    elif "PROPAGATION" in selected_nav:
        render_propagation_view(session)
    elif "GEOSPATIAL" in selected_nav:
        render_geospatial_view(session)
    elif "INVESTIGATIONS" in selected_nav:
        render_investigations_view(session)
    elif "EVIDENCE" in selected_nav:
        render_evidence_view(session)
    elif "COLLECTION" in selected_nav:
        render_collection_view(session)
    elif "OSINT TOOLS" in selected_nav:
        render_osint_view(session)
    elif "AI ANALYST" in selected_nav:
        render_ai_assistant_view(session)
    elif "REPORTS" in selected_nav:
        render_reports_view(session)
    elif "SETTINGS" in selected_nav:
        if current_user and current_user.role != Role.ADMIN:
            st.error("🔒 ACCESS RESTRICTED: Platform Settings and AI Provider configuration require Administrator privileges.")
        else:
            render_settings_view(session)


if __name__ == "__main__":
    main()
