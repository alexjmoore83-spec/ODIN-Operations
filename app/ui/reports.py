"""
Intelligence Reporting & Export.

Generates the 13-section Analyst Report and 8-section Executive Brief for the active (authorized)
investigation with ``user=get_ui_user()``, discloses the data scope each product was computed from,
separates human-validated from draft findings, previews the report markdown safely (no raw HTML),
and exports Markdown / HTML / JSON / CSV. Administrators can also export a portable case bundle.
"""

from __future__ import annotations

import streamlit as st
from sqlalchemy.orm import Session

from app.ui.case_widgets import (
    case_counts,
    render_case_bundle_export,
    render_case_selector,
    render_flash,
    render_report_panel,
)
from app.ui.components import (
    kpi_html,
    render_callout,
    render_empty_state,
    render_investigation_banner,
    render_kpi_grid,
    render_section_header,
    render_workspace_header,
)
from app.ui.context import accessible_investigations


def render_reports_view(session: Session):
    render_workspace_header(
        title="Intelligence Reporting & Export",
        subtitle="Structured analyst reports and executive briefs with explicit data-scope disclosure",
        badge="OSINT ASSESSMENTS",
        eyebrow="REPORTS · DISCLOSURE · EXPORT",
    )
    render_flash()

    active_inv = render_case_selector(session, key="reports_case_selector", label="Report on investigation")

    if active_inv is None:
        render_investigation_banner(None)
        if accessible_investigations(session):
            render_callout(
                "Formal reports are computed from one investigation's scope. Select a case above or in the sidebar.",
                kind="warning",
                title="No active investigation.",
            )
        else:
            render_empty_state(
                "No investigations available",
                "Open an investigation in 🔎 INVESTIGATIONS (or ask an administrator for access) before generating reports.",
                "📑",
            )
        return

    c = case_counts(active_inv)
    render_investigation_banner(active_inv, c["evidence"], c["findings"], c["validated"])
    render_kpi_grid([
        kpi_html("Attached evidence", c["evidence"], "evidence records in case", kind="DB count"),
        kpi_html("Findings", c["findings"], "recorded in case", kind="DB count", accent="var(--accent-purple)"),
        kpi_html("Human validated", c["validated"], "administrator sign-off", kind="DB count",
                 accent="var(--success-emerald)"),
        kpi_html("Requires validation", c["drafts"], "drafts (no analytic weight)", kind="DB count",
                 accent="var(--accent-amber)"),
    ])

    if c["findings"] == 0:
        render_callout(
            "No findings are recorded yet; reports will describe the collected scope only and state overall "
            "confidence as NOT ESTABLISHED.",
            kind="info",
        )
    elif c["drafts"]:
        render_callout(
            f"{c['drafts']} finding(s) are pending administrator validation and will be marked [REQUIRES VALIDATION] "
            "in the products.",
            kind="warning",
            title="Drafts present.",
        )
    else:
        render_callout(
            f"All {c['validated']} finding(s) are human-validated and will be marked [HUMAN VALIDATED].",
            kind="success",
        )
    if c["evidence"] == 0:
        st.caption("ℹ No evidence is attached to this investigation yet.")

    render_section_header("Generate structured assessment", "Products are computed on demand from the case scope")
    render_report_panel(session, active_inv, key_prefix="reports_page")

    with st.expander("📦 Case bundle export (administrator)", expanded=False):
        render_case_bundle_export(session, active_inv, key_prefix="reports_page")
