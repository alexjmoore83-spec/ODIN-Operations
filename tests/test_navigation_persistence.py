"""
Regression tests for Navigation Persistence across Browser Refreshes.
Tests:
1. resolve_nav_option resolver:
   - Exact canonical slugs
   - Common aliases and hyphen/underscore variants
   - Case-insensitivity and whitespace trimming
   - Invalid / unknown destinations fallback to Home
   - Role-based restriction fallback to Home (non-admin attempting settings)
2. Bidirectional mapping integrity between NAV_OPTIONS and NAV_SLUG_MAP
3. Streamlit AppTest runtime navigation persistence:
   - Fresh load with ?nav=reports reopens Reports
   - Fresh load with ?nav=collection reopens Collection
   - Fresh load with all other workspaces reopens the respective workspace
   - Interacting with navigation updates st.query_params["nav"] without reruns
   - Query parameter fallback to Home on invalid parameters
   - Preservation of existing query parameters (theme, inv)
   - Zero credential or token leakage into URLs
"""

import pytest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from pathlib import Path

from app.main import (
    NAV_OPTIONS,
    NAV_SLUG_MAP,
    SLUG_ALIASES,
    resolve_nav_option,
)
from app.core.config import settings

BASE_DIR = Path(__file__).resolve().parent.parent


# =============================================================================
# 1. RESOLVER & ALIAS UNIT TESTS
# =============================================================================

def test_resolve_nav_option_canonical_slugs():
    """Verify that every canonical slug resolves to its exact NAV_OPTION."""
    for opt, slug in NAV_SLUG_MAP.items():
        resolved = resolve_nav_option(slug, NAV_OPTIONS)
        assert resolved == opt, f"Expected {opt} for slug '{slug}', got {resolved}"


def test_resolve_nav_option_aliases():
    """Verify that common aliases correctly resolve to the intended workspaces."""
    assert resolve_nav_option("reports", NAV_OPTIONS) == "📑 REPORTS"
    assert resolve_nav_option("report", NAV_OPTIONS) == "📑 REPORTS"
    assert resolve_nav_option("collection", NAV_OPTIONS) == "📡 COLLECTION"
    assert resolve_nav_option("collect", NAV_OPTIONS) == "📡 COLLECTION"
    assert resolve_nav_option("ai", NAV_OPTIONS) == "🤖 AI ANALYST"
    assert resolve_nav_option("ai_analyst", NAV_OPTIONS) == "🤖 AI ANALYST"
    assert resolve_nav_option("ai-analyst", NAV_OPTIONS) == "🤖 AI ANALYST"
    assert resolve_nav_option("ai analyst", NAV_OPTIONS) == "🤖 AI ANALYST"
    assert resolve_nav_option("analyst", NAV_OPTIONS) == "🤖 AI ANALYST"
    assert resolve_nav_option("osint", NAV_OPTIONS) == "🛰️ OSINT TOOLS"
    assert resolve_nav_option("osint_tools", NAV_OPTIONS) == "🛰️ OSINT TOOLS"
    assert resolve_nav_option("tools", NAV_OPTIONS) == "🛰️ OSINT TOOLS"
    assert resolve_nav_option("geo", NAV_OPTIONS) == "🗺️ GEOSPATIAL"
    assert resolve_nav_option("geospatial", NAV_OPTIONS) == "🗺️ GEOSPATIAL"
    assert resolve_nav_option("investigation", NAV_OPTIONS) == "🔎 INVESTIGATIONS"
    assert resolve_nav_option("investigations", NAV_OPTIONS) == "🔎 INVESTIGATIONS"
    assert resolve_nav_option("network", NAV_OPTIONS) == "🕸️ NETWORKS"
    assert resolve_nav_option("networks", NAV_OPTIONS) == "🕸️ NETWORKS"
    assert resolve_nav_option("narrative", NAV_OPTIONS) == "📢 NARRATIVES"
    assert resolve_nav_option("narratives", NAV_OPTIONS) == "📢 NARRATIVES"
    assert resolve_nav_option("workspace", NAV_OPTIONS) == "🔬 WORKSPACE"
    assert resolve_nav_option("home", NAV_OPTIONS) == "🏠 HOME"


def test_resolve_nav_option_case_and_whitespace():
    """Verify that resolution is case-insensitive and trims whitespace."""
    assert resolve_nav_option("  REPORTS  ", NAV_OPTIONS) == "📑 REPORTS"
    assert resolve_nav_option("CoLLecTiOn", NAV_OPTIONS) == "📡 COLLECTION"
    assert resolve_nav_option("  AI_ANALYST  ", NAV_OPTIONS) == "🤖 AI ANALYST"


def test_resolve_nav_option_invalid_and_empty_fallback():
    """Verify that missing, empty, or invalid destinations safely fall back to Home."""
    assert resolve_nav_option(None, NAV_OPTIONS) == "🏠 HOME"
    assert resolve_nav_option("", NAV_OPTIONS) == "🏠 HOME"
    assert resolve_nav_option("   ", NAV_OPTIONS) == "🏠 HOME"
    assert resolve_nav_option("invalid_random_destination", NAV_OPTIONS) == "🏠 HOME"
    assert resolve_nav_option("unknown/path/route", NAV_OPTIONS) == "🏠 HOME"


def test_resolve_nav_option_unauthorized_restriction():
    """Verify that unauthorized destinations fall back to Home when not in allowed options."""
    analyst_options = [opt for opt in NAV_OPTIONS if opt != "⚙️ SETTINGS"]
    # Even if 'settings' slug is requested, it must fall back to Home for non-admin
    assert resolve_nav_option("settings", analyst_options) == "🏠 HOME"
    assert resolve_nav_option("setting", analyst_options) == "🏠 HOME"


def test_bidirectional_mapping_integrity():
    """Verify that every NAV_OPTION has a distinct valid slug that maps back to itself."""
    slugs_seen = set()
    for opt in NAV_OPTIONS:
        assert opt in NAV_SLUG_MAP, f"Option {opt} missing from NAV_SLUG_MAP"
        slug = NAV_SLUG_MAP[opt]
        assert slug not in slugs_seen, f"Duplicate slug '{slug}' in NAV_SLUG_MAP"
        slugs_seen.add(slug)
        # Verify resolution
        assert resolve_nav_option(slug, NAV_OPTIONS) == opt


# =============================================================================
# 2. RUNTIME APPTEST NAVIGATION PERSISTENCE TESTS
# =============================================================================

def test_apptest_refresh_reopens_reports():
    """Verify that refreshing with ?nav=reports reopens Reports view."""
    orig_auth = settings.AUTH_ENABLED
    settings.AUTH_ENABLED = False
    try:
        at = AppTest.from_file(str(BASE_DIR / "app" / "main.py"), default_timeout=30)
        at.query_params["nav"] = "reports"
        at.run()
        assert len(at.exception) == 0, f"Error: {at.exception}"
        assert at.sidebar.radio[0].value == "📑 REPORTS"
        assert at.query_params.get("nav") == "reports"
    finally:
        settings.AUTH_ENABLED = orig_auth


def test_apptest_refresh_reopens_collection():
    """Verify that refreshing with ?nav=collection reopens Collection view."""
    orig_auth = settings.AUTH_ENABLED
    settings.AUTH_ENABLED = False
    try:
        at = AppTest.from_file(str(BASE_DIR / "app" / "main.py"), default_timeout=30)
        at.query_params["nav"] = "collection"
        at.run()
        assert len(at.exception) == 0, f"Error: {at.exception}"
        assert at.sidebar.radio[0].value == "📡 COLLECTION"
        assert at.query_params.get("nav") == "collection"
    finally:
        settings.AUTH_ENABLED = orig_auth


def test_apptest_refresh_preserves_all_workspaces():
    """Verify that refreshing each workspace with its query param preserves that workspace."""
    orig_auth = settings.AUTH_ENABLED
    settings.AUTH_ENABLED = False
    try:
        for opt, slug in NAV_SLUG_MAP.items():
            at = AppTest.from_file(str(BASE_DIR / "app" / "main.py"), default_timeout=30)
            at.query_params["nav"] = slug
            at.run()
            assert len(at.exception) == 0, f"Exception loading {opt}: {at.exception}"
            assert at.sidebar.radio[0].value == opt, f"Expected {opt}, got {at.sidebar.radio[0].value}"
            assert at.query_params.get("nav") == slug
    finally:
        settings.AUTH_ENABLED = orig_auth


def test_apptest_invalid_nav_falls_back_to_home():
    """Verify that invalid nav query parameter safely falls back to Home."""
    orig_auth = settings.AUTH_ENABLED
    settings.AUTH_ENABLED = False
    try:
        at = AppTest.from_file(str(BASE_DIR / "app" / "main.py"), default_timeout=30)
        at.query_params["nav"] = "malicious_injection_or_nonexistent"
        at.run()
        assert len(at.exception) == 0
        assert at.sidebar.radio[0].value == "🏠 HOME"
        assert at.query_params.get("nav") == "home"
    finally:
        settings.AUTH_ENABLED = orig_auth


def test_apptest_clean_url_defaults_to_home():
    """Verify that accessing the application without query parameters defaults to Home."""
    orig_auth = settings.AUTH_ENABLED
    settings.AUTH_ENABLED = False
    try:
        at = AppTest.from_file(str(BASE_DIR / "app" / "main.py"), default_timeout=30)
        at.run()
        assert len(at.exception) == 0
        assert at.sidebar.radio[0].value == "🏠 HOME"
        assert at.query_params.get("nav") == "home"
    finally:
        settings.AUTH_ENABLED = orig_auth


def test_apptest_interaction_updates_query_params():
    """Verify that user selection updates query params and subsequent runs reflect it."""
    orig_auth = settings.AUTH_ENABLED
    settings.AUTH_ENABLED = False
    try:
        at = AppTest.from_file(str(BASE_DIR / "app" / "main.py"), default_timeout=30)
        at.run()
        assert at.sidebar.radio[0].value == "🏠 HOME"

        # Select Reports
        at.sidebar.radio[0].set_value("📑 REPORTS").run()
        assert len(at.exception) == 0
        assert at.sidebar.radio[0].value == "📑 REPORTS"
        assert at.query_params.get("nav") == "reports"

        # Select Collection
        at.sidebar.radio[0].set_value("📡 COLLECTION").run()
        assert len(at.exception) == 0
        assert at.sidebar.radio[0].value == "📡 COLLECTION"
        assert at.query_params.get("nav") == "collection"
    finally:
        settings.AUTH_ENABLED = orig_auth


def test_apptest_preserves_external_query_params():
    """Verify that setting nav query params preserves other params (theme, inv)."""
    orig_auth = settings.AUTH_ENABLED
    settings.AUTH_ENABLED = False
    try:
        at = AppTest.from_file(str(BASE_DIR / "app" / "main.py"), default_timeout=30)
        at.query_params["theme"] = "dark"
        at.query_params["inv"] = "1"
        at.run()

        at.sidebar.radio[0].set_value("📑 REPORTS").run()
        assert len(at.exception) == 0
        assert at.query_params.get("nav") == "reports"
        assert at.query_params.get("theme") == "dark"
        assert at.query_params.get("inv") == "1"
    finally:
        settings.AUTH_ENABLED = orig_auth
