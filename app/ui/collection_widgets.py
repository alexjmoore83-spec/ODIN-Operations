"""
Shared building blocks for the Collection workspace (and the OSINT tools pointer).

* ``CollectionAccessPolicy`` — one place that decides what the current operator may *see* and
  *operate* in the collection workspace (jobs, watchlists, runs, detections, promotion).
  Authorization for investigation-attached items always goes through
  ``app.investigations.access.can_view_investigation``; the services re-check at their own
  boundary (``authorize_collection_operator``).
* Run transparency: reconciled per-run metrics (``reconcile_collection_run_metrics``) rendered
  as KPI tiles, an outcome stacked bar (theme categorical palette) and a table, with an explicit
  distinction between *HTTP retrieval* and *analytical ingestion*.
* Collection exception -> user-facing message mapping.

All dynamic text is escaped via ``app.ui.components`` helpers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

import pandas as pd
import streamlit as st

from app.core.config import settings
from app.ui.components import (
    clean_html,
    esc,
    kpi_html,
    render_callout,
    render_kpi_grid,
    status_badge_html,
)

# Kept in sync with the service-boundary ceiling (app.collection.orchestrator).
try:  # pragma: no cover - import guard only
    from app.collection.orchestrator import MAX_ALLOWED_NEW_DOCUMENTS as HARD_MAX_NEW_DOCUMENTS
except Exception:  # pragma: no cover
    HARD_MAX_NEW_DOCUMENTS = 10

HARD_MAX_NEW_DOCUMENTS = min(int(HARD_MAX_NEW_DOCUMENTS), 10)


# ---------------------------------------------------------------------------
# Access policy
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CollectionAccessPolicy:
    """
    What the current operator may see/operate in the collection workspace.

    mode: ``local_dev`` (AUTH_ENABLED=false), ``admin``, ``unscoped_analyst``,
    ``scoped_analyst``, ``viewer`` (authenticated but no collection role) or ``no_access``.
    ``allowed_ids`` is ``None`` for "all investigations".
    """

    mode: str
    user: Any
    allowed_ids: Optional[FrozenSet[int]]
    role_can_operate: bool

    # -- visibility -------------------------------------------------------
    def can_view(self, investigation_id: Optional[int]) -> bool:
        if investigation_id is None:
            return True  # global (unscoped) items are visible, possibly read-only
        if self.mode == "no_access":
            return False
        if self.allowed_ids is None:
            return True
        return int(investigation_id) in self.allowed_ids

    # -- operations -------------------------------------------------------
    @property
    def can_operate_global(self) -> bool:
        return self.role_can_operate and self.mode in ("local_dev", "admin", "unscoped_analyst")

    def can_act(self, investigation_id: Optional[int]) -> bool:
        """Run / schedule / delete / promote / review for an item attached to ``investigation_id``."""
        if not self.role_can_operate:
            return False
        if investigation_id is None:
            return self.can_operate_global
        from app.investigations.access import can_view_investigation

        return bool(can_view_investigation(self.user, int(investigation_id)))

    def denial_reason(self, investigation_id: Optional[int]) -> str:
        if self.can_act(investigation_id):
            return ""
        if self.mode == "no_access":
            return "Sign-in required: actions are disabled."
        if not self.role_can_operate:
            return "Your role cannot operate collection (analyst or admin required)."
        if investigation_id is None:
            return "Global (unscoped) items are read-only for case-scoped analysts."
        return f"You are not authorized for Investigation #{investigation_id}."

    @property
    def is_scoped(self) -> bool:
        return self.mode == "scoped_analyst"

    def policy_text(self) -> Tuple[str, str]:
        """(title, message) describing the scoping policy in force."""
        if self.mode == "local_dev":
            return (
                "Open access (no sign-in)",
                "All items are visible. Runs are attributed to an explicit, auditable SystemContext "
                "('local_dev_operator') rather than an anonymous caller.",
            )
        if self.mode == "admin":
            return (
                "Administrator scope",
                "You can see and operate collection items for every investigation and the global catalog.",
            )
        if self.mode == "unscoped_analyst":
            return (
                "Unscoped analyst",
                "Your account is not restricted to specific cases: all investigations and global items are visible and operable.",
            )
        if self.mode == "scoped_analyst":
            ids = ", ".join(f"#{i}" for i in sorted(self.allowed_ids or [])) or "none"
            return (
                "Case-scoped analyst",
                f"You see collection items attached to your authorized investigations ({ids}), which you can operate, "
                "plus global (unscoped) items read-only. Items attached to other investigations are hidden.",
            )
        if self.mode == "viewer":
            return ("Read-only", "Your role cannot run or modify collection. Items are shown read-only.")
        return ("Not signed in", "Read-only view of global items; every action is disabled.")


def build_access_policy(session: Any, user: Any = None) -> CollectionAccessPolicy:
    """Derive the collection access policy for ``user`` (defaults to the UI user)."""
    from app.auth.rbac import can_manage_collection_and_watchlists, is_admin
    from app.investigations.access import accessible_investigation_ids
    from app.ui.context import auth_disabled, get_ui_user

    if user is None:
        user = get_ui_user()
    if user is None:
        if auth_disabled():
            return CollectionAccessPolicy("local_dev", None, None, True)
        return CollectionAccessPolicy("no_access", None, frozenset(), False)
    if not getattr(user, "is_active", False):
        return CollectionAccessPolicy("no_access", user, frozenset(), False)

    allowed = accessible_investigation_ids(session, user)
    allowed_fs = None if allowed is None else frozenset(int(i) for i in allowed)
    can_op = bool(can_manage_collection_and_watchlists(user))
    if is_admin(user):
        mode = "admin"
    elif not can_op:
        mode = "viewer"
    elif allowed_fs is None:
        mode = "unscoped_analyst"
    else:
        mode = "scoped_analyst"
    return CollectionAccessPolicy(mode, user, allowed_fs, can_op)


def scope_label(investigation_id: Optional[int]) -> str:
    return f"Investigation #{investigation_id}" if investigation_id else "Global (unscoped)"


# ---------------------------------------------------------------------------
# Guardrail status
# ---------------------------------------------------------------------------

def kill_switch_engaged() -> bool:
    return bool(getattr(settings, "COLLECTION_KILL_SWITCH", False))


def render_guardrail_strip(policy: CollectionAccessPolicy, provider_summary: Optional[Mapping[str, int]] = None) -> None:
    """Prominent kill-switch / hard-limit / policy strip shown above the collection tabs."""
    engaged = kill_switch_engaged()
    ks_badge = (
        status_badge_html("danger", "KILL SWITCH ENGAGED · collection refused")
        if engaged else status_badge_html("success", "Kill switch released")
    )
    limit_badge = status_badge_html("info", f"Hard limit · max {HARD_MAX_NEW_DOCUMENTS} new canonical docs / run")
    title, _ = policy.policy_text()
    policy_badge = status_badge_html("computed" if policy.role_can_operate else "not_established", title)
    prov_html = ""
    if provider_summary:
        prov_html = status_badge_html(
            "observed",
            f"{provider_summary.get('available', 0)}/{provider_summary.get('zero_auth', 0)} zero-auth providers available",
        )
    st.markdown(
        clean_html(f"""
        <div class="neo-panel accent" role="region" aria-label="Collection guardrails">
            <div class="neo-panel-title"><span>Collection guardrails</span><span>settings.COLLECTION_KILL_SWITCH = {esc(str(engaged).lower())}</span></div>
            <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">{ks_badge}{limit_badge}{policy_badge}{prov_html}</div>
        </div>
        """),
        unsafe_allow_html=True,
    )
    if engaged:
        render_callout(
            "The global collection kill switch is engaged. Jobs, watchlists and on-demand collection are refused at the "
            "service boundary until an administrator releases COLLECTION_KILL_SWITCH.",
            kind="danger",
            title="Collection halted.",
        )


# ---------------------------------------------------------------------------
# Exceptions -> messages
# ---------------------------------------------------------------------------

def describe_collection_error(exc: BaseException) -> Tuple[str, str, str]:
    """Map a collection exception to (callout kind, title, message). Messages never echo secrets."""
    from app.collection.orchestrator import CollectionKillSwitchEngagedError, InvalidCollectionLimitError
    from app.collection.security import UnauthorizedCollectionError
    from app.investigations.access import InvestigationAccessDenied
    from app.collection.policies import scrub_secrets

    detail = scrub_secrets(str(exc))[:400]
    if isinstance(exc, CollectionKillSwitchEngagedError):
        return ("danger", "Kill switch engaged.", "Collection was refused because COLLECTION_KILL_SWITCH is on. Nothing was retrieved or stored.")
    if isinstance(exc, (UnauthorizedCollectionError, InvestigationAccessDenied)):
        return ("danger", "Not authorized.", f"The service refused this operation: {detail}")
    if isinstance(exc, InvalidCollectionLimitError):
        return ("warning", "Invalid limit.", f"{detail} (allowed range 1-{HARD_MAX_NEW_DOCUMENTS}).")
    if isinstance(exc, ValueError):
        return ("warning", "Request rejected.", detail)
    return ("danger", "Collection failed.", f"{type(exc).__name__}: {detail}")


# ---------------------------------------------------------------------------
# Run reconciliation
# ---------------------------------------------------------------------------

# (metric key, label, explanation) — order is the stacked-bar order.
OUTCOME_CATEGORIES: Sequence[Tuple[str, str, str]] = (
    ("new_full_text_documents", "New · full text", "New canonical documents with full article text"),
    ("new_snippet_only_documents", "New · snippet only", "New canonical documents holding only a feed snippet/summary"),
    ("new_unsplit", "New · split not recorded", "New documents from runs that pre-date full-text/snippet tracking"),
    ("duplicates_reconciled", "Duplicates reconciled", "Matched an existing canonical document (appearance recorded, no new doc)"),
    ("rejected", "Rejected", "Failed validation/normalisation; not stored"),
    ("unprocessed_due_to_limit", "Unprocessed (hard limit)", "Left untouched after the new-document limit was reached"),
    ("filtered_out", "Filtered out", "Excluded by watchlist domain/platform filters"),
    ("rolled_back", "Rolled back", "Processed, but the final commit failed so nothing persisted"),
    ("unaccounted", "Unaccounted (discrepancy)", "Discovered records not explained by any bucket"),
)


def outcome_breakdown(metrics: Mapping[str, Any]) -> List[Tuple[str, str, int, str]]:
    """[(key, label, count, explanation)] partitioning discovered records into outcome buckets."""
    values: Dict[str, int] = {}
    if metrics.get("snippet_split_available"):
        values["new_full_text_documents"] = int(metrics.get("new_full_text_documents") or 0)
        values["new_snippet_only_documents"] = int(metrics.get("new_snippet_only_documents") or 0)
        values["new_unsplit"] = 0
    else:
        values["new_full_text_documents"] = 0
        values["new_snippet_only_documents"] = 0
        values["new_unsplit"] = int(metrics.get("new_documents") or 0)
    for key in ("duplicates_reconciled", "rejected", "unprocessed_due_to_limit", "filtered_out", "rolled_back"):
        values[key] = int(metrics.get(key) or 0)
    disc = int(metrics.get("discrepancy") or 0)
    values["unaccounted"] = disc if disc > 0 else 0
    return [(k, label, values.get(k, 0), expl) for k, label, expl in OUTCOME_CATEGORIES]


def status_explanation(metrics: Mapping[str, Any], meta: Mapping[str, Any]) -> Tuple[str, str]:
    """(badge kind, plain-language explanation) for the run status."""
    status = str(metrics.get("status") or "UNKNOWN").upper()
    attempted = int(meta.get("source_requests_attempted") or 0)
    failed = int(meta.get("failed_retrievals") or 0)
    if status == "SUCCESS":
        return ("success", "Every provider request succeeded, no records were rejected and the run stayed under its limit.")
    if status == "PARTIAL_SUCCESS":
        reasons = []
        if metrics.get("limit_reached") and int(metrics.get("unprocessed_due_to_limit") or 0) > 0:
            reasons.append(
                f"the hard limit of {metrics.get('max_new_documents') or HARD_MAX_NEW_DOCUMENTS} new documents was reached and "
                f"{metrics.get('unprocessed_due_to_limit')} discovered record(s) were deliberately left unprocessed"
            )
        if failed:
            reasons.append(f"{failed} of {attempted} provider request(s) failed")
        if int(metrics.get("rejected") or 0):
            reasons.append(f"{metrics.get('rejected')} record(s) were rejected during normalisation")
        why = "; ".join(reasons) or "some providers or records did not complete"
        return ("warning", f"Partial success: {why}. Everything that was stored is complete and auditable.")
    if status == "FAILED":
        if int(metrics.get("rolled_back") or 0):
            return ("danger", "Failed: retrieval worked but the final ingestion commit failed, so nothing from this run persisted.")
        return ("danger", "Failed: no provider request succeeded or the run was refused; no new documents were stored.")
    if status == "RUNNING":
        return ("not_established", "Still running, or interrupted before completion (counts may be incomplete).")
    return ("not_established", f"Status '{status}' has no recorded explanation.")


def build_outcome_figure(rows: Sequence[Tuple[str, Mapping[str, Any]]], theme_mode: Optional[str] = None):
    """Horizontal stacked bar: one bar per run (label, metrics) split into outcome buckets."""
    import plotly.graph_objects as go

    from app.ui.theme import categorical_colors, style_plotly_figure

    colors = categorical_colors(theme_mode)
    labels = [str(lbl) for lbl, _ in rows]
    breakdowns = [outcome_breakdown(m) for _, m in rows]
    fig = go.Figure()
    for idx, (key, label, _expl) in enumerate(OUTCOME_CATEGORIES):
        counts = [next(c for k, _l, c, _e in bd if k == key) for bd in breakdowns]
        if not any(counts):
            continue
        fig.add_trace(go.Bar(
            name=label,
            y=labels,
            x=counts,
            orientation="h",
            marker=dict(color=colors[idx % len(colors)]),
            hovertemplate=f"{label}: %{{x}} record(s)<extra>%{{y}}</extra>",
        ))
    fig.update_layout(
        barmode="stack",
        height=max(170, 70 + 34 * len(labels)),
        margin=dict(l=10, r=10, t=40, b=40),
        title=dict(text="Where every discovered record went", font=dict(size=13)),
        legend=dict(orientation="h", yanchor="bottom", y=-0.55, x=0),
        xaxis_title="Discovered records (count)",
        yaxis_title=None,
    )
    fig.update_yaxes(autorange="reversed", type="category")
    return style_plotly_figure(fig, theme_mode)


def render_run_reconciliation(
    metrics: Mapping[str, Any],
    meta: Optional[Mapping[str, Any]] = None,
    *,
    key: str,
    show_chart: bool = True,
) -> None:
    """Full transparency panel for one collection run."""
    meta = dict(meta or {})
    status = str(metrics.get("status") or "UNKNOWN")
    kind, explanation = status_explanation(metrics, meta)
    legacy = bool(metrics.get("legacy_run"))

    badges = [status_badge_html(kind, status)]
    if legacy:
        badges.append(status_badge_html("not_established", "Legacy run · no audit metadata"))
    if metrics.get("identity_holds"):
        badges.append(status_badge_html("computed", "Identity holds · discovered = accounted"))
    else:
        badges.append(status_badge_html("unsupported", f"Identity violated · discrepancy {int(metrics.get('discrepancy') or 0):+d}"))
    cap = metrics.get("max_new_documents")
    if metrics.get("limit_reached"):
        badges.append(status_badge_html("warning", f"Limit reached ({metrics.get('new_documents')}/{cap or HARD_MAX_NEW_DOCUMENTS})"))
    elif cap is not None:
        badges.append(status_badge_html("info", f"Under limit ({metrics.get('new_documents')}/{cap})"))
    else:
        badges.append(status_badge_html("not_established", "Limit not recorded"))

    operator = meta.get("initiated_by") or "not recorded"
    st.markdown(
        clean_html(f"""
        <div class="neo-panel" role="region" aria-label="Collection run reconciliation">
            <div class="neo-panel-title"><span>Run {esc(metrics.get('run_id') or 'n/a')}</span><span>Operator {esc(operator)}</span></div>
            <div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:8px;">{''.join(badges)}</div>
            <div style="font-size:0.82rem; color: var(--text-secondary);">{esc(explanation)}</div>
        </div>
        """),
        unsafe_allow_html=True,
    )

    # HTTP retrieval vs analytical ingestion (two different questions).
    attempted = meta.get("source_requests_attempted")
    succeeded = meta.get("successful_retrievals")
    failed = meta.get("failed_retrievals")
    retrieval_value = f"{succeeded}/{attempted}" if attempted is not None and succeeded is not None else "n/a"
    new_docs = int(metrics.get("new_documents") or 0)
    if metrics.get("snippet_split_available"):
        ingest_sub = f"{metrics.get('new_full_text_documents')} full text · {metrics.get('new_snippet_only_documents')} snippet-only"
    else:
        ingest_sub = "full-text vs snippet split not recorded"
    render_kpi_grid([
        kpi_html("HTTP retrieval succeeded", retrieval_value,
                 f"{failed if failed is not None else 'n/a'} request(s) failed · transport only, says nothing about content",
                 kind="audit log" if attempted is not None else "n/a", accent="var(--accent-blue)"),
        kpi_html("Analytical ingestion · new docs", new_docs, ingest_sub, kind="reconciled", accent="var(--accent-cyan)"),
        kpi_html("Discovered", metrics.get("discovered", 0), f"accounted {metrics.get('accounted', 0)}", kind="reconciled"),
        kpi_html("Duplicates reconciled", metrics.get("duplicates_reconciled", 0), "existing docs re-observed", kind="reconciled", accent="var(--accent-teal)"),
        kpi_html("Rejected", metrics.get("rejected", 0), "not stored", kind="audit log" if not legacy else "unknown", accent="var(--danger-crimson)"),
        kpi_html("Unprocessed · limit", metrics.get("unprocessed_due_to_limit", 0), "left untouched by design", kind="audit log" if not legacy else "unknown", accent="var(--accent-amber)"),
        kpi_html("Filtered out", metrics.get("filtered_out", 0), "watchlist filters", kind="audit log" if not legacy else "unknown", accent="var(--text-dim)"),
        kpi_html("Rolled back", metrics.get("rolled_back", 0), "commit failed", kind="audit log" if not legacy else "unknown", accent="var(--danger-crimson)"),
    ])

    breakdown = outcome_breakdown(metrics)
    if show_chart and any(c for _k, _l, c, _e in breakdown):
        st.plotly_chart(build_outcome_figure([(str(metrics.get("run_id") or "run"), metrics)]), width="stretch", key=f"{key}_chart")
    table = pd.DataFrame(
        [{"Outcome": label, "Records": count, "Meaning": expl} for _k, label, count, expl in breakdown
         if count or _k not in ("new_unsplit", "unaccounted")],
    )
    st.dataframe(table, width="stretch", hide_index=True, key=f"{key}_table")
    for note in metrics.get("notes") or []:
        st.caption(f"Note: {note}")
    if legacy:
        render_callout(
            "This run pre-dates audit metadata: rejected, unprocessed, filtered and rolled-back counts were never recorded, "
            "so only discovered/new/duplicate columns are reliable.",
            kind="warning",
            title="Legacy run.",
        )
    st.caption(
        "New documents are plain collected records for analysis — they are not evidence and not validated findings until an "
        "analyst promotes and a human validates them."
    )


def metrics_table_rows(runs: Sequence[Any], metrics_by_run: Mapping[str, Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Flat, display-ready rows for a runs dataframe (plain values only)."""
    rows = []
    for r in runs:
        m = metrics_by_run.get(r.run_id) or {}
        meta = r.get_audit_metadata() if hasattr(r, "get_audit_metadata") else {}
        tid = getattr(r, "target_investigation_id", None)
        if m.get("snippet_split_available"):
            new_txt = f"{m.get('new_documents', 0)} ({m.get('new_full_text_documents')} full / {m.get('new_snippet_only_documents')} snippet)"
        else:
            new_txt = f"{m.get('new_documents', 0)} (split n/a)"
        rows.append({
            "Run ID": r.run_id,
            "Type": "watchlist" if meta.get("run_type") == "watchlist" else ("job" if getattr(r, "job_id", None) else "on-demand"),
            "Scope": f"#{tid}" if tid else "Global",
            "Operator": meta.get("initiated_by") or "not recorded",
            "Status": r.status,
            "Discovered": m.get("discovered", 0),
            "New": new_txt,
            "Duplicates": m.get("duplicates_reconciled", 0),
            "Rejected": m.get("rejected", 0),
            "Unprocessed (limit)": m.get("unprocessed_due_to_limit", 0),
            "Filtered": m.get("filtered_out", 0),
            "Rolled back": m.get("rolled_back", 0),
            "Identity": "✓ holds" if m.get("identity_holds") else f"✕ {int(m.get('discrepancy') or 0):+d}",
            "Limit": (f"{'REACHED' if m.get('limit_reached') else 'under'} ({m.get('max_new_documents')})"
                      if m.get("max_new_documents") is not None else "not recorded"),
            "Audit": "legacy" if m.get("legacy_run") else "audited",
            "Started (UTC)": r.started_at.strftime("%Y-%m-%d %H:%M:%S") if getattr(r, "started_at", None) else "-",
        })
    return rows
