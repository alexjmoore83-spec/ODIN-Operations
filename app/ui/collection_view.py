"""
Public Collection workspace.

Analysts configure collection jobs and watchlists, run controlled on-demand collection, audit
every run with reconciled metrics and promote collected documents to evidence.

Safety & authorization contract (see docs/_workstreams/UI-3_collection_osint_settings.md):
* Every run passes ``**collection_actor_kwargs()`` so the service authorizes the operator
  (active analyst/admin with access to the item's investigation, or an explicit SystemContext
  when authentication is disabled for local development).
* Lists are scoped by ``CollectionAccessPolicy``: admins/unscoped analysts see everything;
  case-scoped analysts see their cases' items plus global items read-only.
* The kill switch and the hard limit (max 10 new canonical documents per run) are shown up-front;
  values above 10 are never offered.
* All dynamic text is escaped through ``app.ui.components``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.collection.metrics import reconcile_collection_run_metrics
from app.collection.orchestrator import CollectionOrchestrator
from app.collection.policies import DIRECT_FEED_COLLECTION_ENABLED
from app.collection.registry import get_collection_registry
from app.collection.scheduler import CollectionScheduler
from app.collection.status import global_health_registry
from app.change_detection.models import DetectionType
from app.change_detection.service import ChangeDetectionService
from app.database.models import (
    CollectionJob,
    CollectionRun,
    Document,
    Evidence,
    Watchlist,
    WatchlistMatch,
    WatchlistRun,
)
from app.evidence.provenance import create_evidence_item
from app.investigations.scoping import get_investigation_documents, get_operational_catalog_documents
from app.ui.collection_widgets import (
    HARD_MAX_NEW_DOCUMENTS,
    CollectionAccessPolicy,
    build_access_policy,
    build_outcome_figure,
    describe_collection_error,
    kill_switch_engaged,
    metrics_table_rows,
    render_guardrail_strip,
    render_run_reconciliation,
    scope_label,
)
from app.ui.components import (
    clean_html,
    esc,
    kpi_html,
    render_ai_output_html,
    render_callout,
    render_empty_state,
    render_kpi_grid,
    render_section_header,
    render_workspace_header,
    safe_url,
    status_badge_html,
)
from app.ui.context import accessible_investigations, collection_actor_kwargs, get_active_investigation, get_ui_user
from app.ui.multilingual import is_multilingual_document, render_multilingual_content_view
from app.watchlists.service import WatchlistService

_FLASH_KEY = "_collection_flash"
_RUN_LIST_LIMIT = 200
_RUN_TABLE_LIMIT = 25
_DETECTION_LIMIT = 25
DEFAULT_ON_DEMAND_LIMIT = min(5, HARD_MAX_NEW_DOCUMENTS)
SCHEDULE_OPTIONS = ["manual", "hourly", "daily", "interval_30"]
LIVE_CONFIRM_LABEL = "I understand this performs live public-source collection"


def _md(html_text: str) -> None:
    st.markdown(clean_html(html_text), unsafe_allow_html=True)


def _fmt_ts(ts: Any, fmt: str = "%Y-%m-%d %H:%M UTC") -> str:
    try:
        return ts.strftime(fmt) if ts else "—"
    except Exception:
        return "—"


def _scope_filter(column, policy: CollectionAccessPolicy):
    """SQL filter: global items + items for accessible investigations (None = no filter)."""
    if policy.allowed_ids is None:
        return None
    if not policy.allowed_ids:
        return column.is_(None)
    return or_(column.is_(None), column.in_(sorted(policy.allowed_ids)))


def _visible_jobs(session: Session, policy: CollectionAccessPolicy) -> List[CollectionJob]:
    q = session.query(CollectionJob)
    flt = _scope_filter(CollectionJob.investigation_id, policy)
    if flt is not None:
        q = q.filter(flt)
    return q.order_by(CollectionJob.id.desc()).all()


def _visible_watchlists(session: Session, policy: CollectionAccessPolicy) -> List[Watchlist]:
    q = session.query(Watchlist)
    flt = _scope_filter(Watchlist.investigation_id, policy)
    if flt is not None:
        q = q.filter(flt)
    return q.order_by(Watchlist.id.desc()).all()


def _visible_runs(session: Session, policy: CollectionAccessPolicy, limit: int = _RUN_LIST_LIMIT) -> List[CollectionRun]:
    runs = (
        session.query(CollectionRun)
        .options(joinedload(CollectionRun.job))
        .order_by(CollectionRun.id.desc())
        .limit(limit)
        .all()
    )
    return [r for r in runs if policy.can_view(r.target_investigation_id)]


def _set_flash(kind: str, title: str, message: str, metrics: Optional[Dict[str, Any]] = None,
               meta: Optional[Dict[str, Any]] = None) -> None:
    st.session_state[_FLASH_KEY] = {
        "kind": kind, "title": title, "message": message,
        "metrics": dict(metrics) if metrics else None,
        "meta": dict(meta) if meta else None,
    }


def _render_flash() -> None:
    flash = st.session_state.get(_FLASH_KEY)
    if not flash:
        return
    st.session_state[_FLASH_KEY] = None
    render_callout(flash.get("message", ""), kind=flash.get("kind", "info"), title=flash.get("title"))
    if flash.get("metrics"):
        with st.expander("Latest run · reconciled outcome", expanded=True):
            render_run_reconciliation(flash["metrics"], flash.get("meta"), key="flash_run")


def _report_run(kind_label: str, run: Any, meta: Optional[Dict[str, Any]] = None, metrics_source: Any = None) -> None:
    """Store a flash summary for a completed run (plain dicts only) and rerun to refresh lists."""
    source = metrics_source if metrics_source is not None else run
    try:
        metrics = reconcile_collection_run_metrics(source)
    except Exception:
        metrics = None
    if meta is None:
        try:
            meta = source.get_audit_metadata() if hasattr(source, "get_audit_metadata") else {}
        except Exception:
            meta = {}
    status = str(getattr(run, "status", "UNKNOWN"))
    kind = "success" if status == "SUCCESS" else ("warning" if status.startswith("PARTIAL") else "danger")
    _set_flash(
        kind,
        f"{kind_label} run {getattr(run, 'run_id', '')} finished: {status}.",
        f"{getattr(run, 'items_discovered', 0)} discovered · {getattr(run, 'items_new', 0)} new canonical document(s). "
        "See the reconciled breakdown below.",
        metrics,
        meta,
    )
    st.rerun()


def _report_error(exc: BaseException) -> None:
    kind, title, message = describe_collection_error(exc)
    render_callout(message, kind=kind, title=title)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def render_collection_view(session: Session):
    render_workspace_header(
        title="Public Collection",
        subtitle="Controlled, audited discovery from zero-key public sources — capped, attributable and reconciled.",
        badge="PUBLIC-SOURCE COLLECTION",
        eyebrow="Collection workspace",
    )

    policy = build_access_policy(session)
    registry = get_collection_registry()
    providers_meta = registry.list_providers()
    zero_auth = [p for p in providers_meta if p.get("unauthenticated_capable")]
    render_guardrail_strip(
        policy,
        {"zero_auth": len(zero_auth), "available": sum(1 for p in zero_auth if p.get("status") == "AVAILABLE")},
    )
    p_title, p_msg = policy.policy_text()
    render_callout(p_msg, kind="info", title=f"{p_title}.")
    _render_flash()

    c_tab1, c_tab2, c_tab3, c_tab4, c_tab5 = st.tabs([
        "📡 Source Health",
        "⚙️ Collection Jobs",
        "👁️ Watchlists & Signals",
        "🚀 On-Demand Collection",
        "📋 Run Audit & Provenance",
    ])
    # Scoped lists are queried once per rerun and shared by the tabs.
    runs = _visible_runs(session, policy)
    jobs = _visible_jobs(session, policy)
    watchlists = _visible_watchlists(session, policy)
    with c_tab1:
        _render_sources_tab(policy, providers_meta, runs, jobs, watchlists)
    with c_tab2:
        _render_jobs_tab(session, policy, registry, jobs)
    with c_tab3:
        _render_watchlists_tab(session, policy, registry, watchlists)
    with c_tab4:
        _render_on_demand_tab(session, policy, registry)
    with c_tab5:
        _render_audit_tab(session, policy, runs)


# ---------------------------------------------------------------------------
# Tab 1 — source health
# ---------------------------------------------------------------------------

def _render_sources_tab(policy: CollectionAccessPolicy, providers_meta: List[Dict[str, Any]], runs: List[CollectionRun],
                        jobs: List[CollectionJob], watchlists: List[Watchlist]) -> None:
    latest = runs[0] if runs else None
    last_ok = next((r for r in runs if r.status in ("SUCCESS", "PARTIAL_SUCCESS")), None)
    enabled_jobs = sum(1 for j in jobs if j.enabled)
    enabled_wls = sum(1 for w in watchlists if w.enabled)

    render_kpi_grid([
        kpi_html("Recorded runs (visible)", len(runs), f"latest {_RUN_LIST_LIMIT} runs, scoped to your access", kind="DB count"),
        kpi_html("Latest attempted run", _fmt_ts(latest.started_at) if latest else "none", latest.status if latest else "no recorded run", kind="DB"),
        kpi_html("Last successful retrieval", _fmt_ts(last_ok.completed_at) if last_ok else "none",
                 "SUCCESS or PARTIAL_SUCCESS", kind="DB", accent="var(--success-emerald)"),
        kpi_html("Enabled schedules", enabled_jobs + enabled_wls, f"{enabled_jobs} job(s) · {enabled_wls} watchlist(s)",
                 kind="DB count", accent="var(--accent-amber)"),
    ])

    render_section_header(
        "Zero-key public providers",
        "Status comes from this server process's in-memory health registry (updated by real runs; resets on restart). It is not a live probe.",
    )
    status_kind = {
        "AVAILABLE": "success", "DEGRADED": "warning", "RATE_LIMITED": "warning",
        "AUTH_REQUIRED": "not_established", "NOT_AVAILABLE": "danger", "ERROR": "danger",
    }
    rows = []
    for p in providers_meta:
        if not p.get("unauthenticated_capable"):
            continue
        health = global_health_registry.get_health(p["provider_key"])
        rows.append({
            "Provider": p["provider_name"],
            "Key": p["provider_key"],
            "Type": p["source_type"],
            "Status": p["status"],
            "Last success (UTC)": _fmt_ts(getattr(health, "last_success", None), "%Y-%m-%d %H:%M:%S") if health else "no run this process",
            "Last failure (UTC)": _fmt_ts(getattr(health, "last_failure", None), "%Y-%m-%d %H:%M:%S") if health else "—",
            "Latency (ms)": round(float(p.get("latency_ms") or 0.0), 1),
            "Message": p.get("message") or "",
        })
    if rows:
        badges = " ".join(
            status_badge_html(status_kind.get(r["Status"], "info"), f"{r['Key']} · {r['Status']}") for r in rows
        )
        _md(f'<div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:10px;">{badges}</div>')
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True, key="col_provider_health_table")
    else:
        render_empty_state("No zero-key providers registered", "The collection registry has no unauthenticated providers.", "📡")

    render_section_header(
        "Restricted connectors (not usable)",
        "Require official API approval. Unauthenticated scraping of these platforms is prohibited by project source policy.",
    )
    restricted = [p for p in providers_meta if not p.get("unauthenticated_capable")]
    if restricted:
        st.dataframe(
            pd.DataFrame([{"Connector": p["provider_name"], "Key": p["provider_key"], "Status": "AUTH REQUIRED · disabled"} for p in restricted]),
            width="stretch", hide_index=True, key="col_restricted_table",
        )


# ---------------------------------------------------------------------------
# Tab 2 — collection jobs
# ---------------------------------------------------------------------------

def _investigation_options(session: Session, policy: CollectionAccessPolicy, allow_global: bool):
    invs = accessible_investigations(session)
    inv_map = {inv.id: inv for inv in invs}
    options: List[int] = ([0] if allow_global else []) + [inv.id for inv in invs]

    def fmt(x: int) -> str:
        if x == 0:
            return "Global (unscoped catalog)"
        inv = inv_map.get(x)
        return f"#{x}: {inv.title[:60]}" if inv else f"Investigation #{x}"

    return options, fmt, inv_map


def _render_jobs_tab(session: Session, policy: CollectionAccessPolicy, registry: Any, jobs: List[CollectionJob]) -> None:
    render_section_header("Collection jobs", "Saved query/provider bundles. Each run is capped at the hard limit and audited.")
    orchestrator = CollectionOrchestrator(session, registry)
    scheduler = CollectionScheduler(session)
    ks = kill_switch_engaged()

    if not jobs:
        render_empty_state("No collection jobs visible", "Create a job below, or ask an administrator for case access.", "⚙️")
    for job in jobs:
        can_act = policy.can_act(job.investigation_id)
        ro = "" if can_act else " · read-only"
        with st.expander(f"Job #{job.id}: {job.name} [{job.status}] — {scope_label(job.investigation_id)}{ro}", expanded=False):
            queries = ", ".join(job.get_queries()) or "—"
            provs = ", ".join(job.get_providers()) or "—"
            _md(f"""
            <div class="telemetry-box">
                <div>QUERIES <code>{esc(queries)}</code></div>
                <div>PROVIDERS <code>{esc(provs)}</code></div>
                <div>SCHEDULE <code>{esc(job.schedule)}</code> · ENABLED <code>{esc(job.enabled)}</code></div>
                <div>LAST RUN {esc(_fmt_ts(job.last_run_at))} · CAP {esc(HARD_MAX_NEW_DOCUMENTS)} new docs/run</div>
            </div>
            """)
            if not can_act:
                st.caption(f"🔒 {policy.denial_reason(job.investigation_id)}")
            c_run, c_sched = st.columns([2, 2])
            with c_run:
                run_clicked = st.button(
                    f"▶ Run Job #{job.id} now", key=f"btn_run_job_{job.id}", type="primary",
                    disabled=(not can_act) or ks,
                    help="Live public-source collection (max 10 new canonical documents)." if not ks else "Kill switch engaged.",
                )
            with c_sched:
                toggle_label = "Disable schedule" if job.enabled else "Enable schedule"
                sched_clicked = st.button(toggle_label, key=f"btn_toggle_sched_{job.id}", disabled=not can_act)
            if run_clicked and can_act and not ks:
                try:
                    with st.spinner("Executing collection across providers…"):
                        run_res = orchestrator.run_job(job.id, **collection_actor_kwargs())
                except Exception as exc:  # noqa: BLE001 - mapped to a user-facing message
                    _report_error(exc)
                else:
                    _report_run(f"Job #{job.id}", run_res)
            if sched_clicked and can_act:
                try:
                    if job.enabled:
                        scheduler.disable_job_schedule(job.id)
                    else:
                        scheduler.enable_job_schedule(job.id, job.schedule)
                except Exception as exc:  # noqa: BLE001
                    _report_error(exc)
                else:
                    st.rerun()

    render_section_header("Create collection job", "Jobs are saved disabled; nothing is collected until you run or schedule them.")
    if not policy.role_can_operate:
        render_callout(policy.denial_reason(None), kind="warning", title="Read-only.")
        return
    options, fmt, _ = _investigation_options(session, policy, allow_global=policy.can_operate_global)
    if not options:
        render_callout("You have no authorized investigations to attach a job to.", kind="warning")
        return
    active = get_active_investigation(session)
    default_idx = options.index(active.id) if active and active.id in options else 0
    with st.form("form_create_collection_job"):
        job_name = st.text_input("Job name", placeholder="e.g. Baltic Sea maritime infrastructure")
        selected_inv = st.selectbox("Attach to investigation scope", options=options, index=default_idx, format_func=fmt)
        raw_queries = st.text_area("Target queries (one per line)", placeholder="Baltic Sea\nundersea cable", height=90)
        available_keys = registry.list_available_keys()
        default_keys = [k for k in ("google_news", "gdelt") if k in available_keys]
        selected_providers = st.multiselect("Public providers", options=available_keys, default=default_keys)
        schedule_opt = st.selectbox("Schedule (saved disabled; enable explicitly)", options=SCHEDULE_OPTIONS, index=0)
        if st.form_submit_button("Save collection job", type="primary"):
            q_list = [q.strip() for q in raw_queries.splitlines() if q.strip()]
            target = selected_inv if selected_inv != 0 else None
            if not job_name.strip() or not q_list:
                st.error("Job name and at least one query are required.")
            elif not policy.can_act(target):
                st.error(policy.denial_reason(target))
            else:
                new_job = CollectionJob(
                    name=job_name.strip(), investigation_id=target, schedule=schedule_opt, enabled=False,
                )
                new_job.set_queries(q_list)
                new_job.set_providers(selected_providers or default_keys or ["google_news"])
                session.add(new_job)
                session.commit()
                _set_flash("success", "Job saved.", f"Created collection job #{new_job.id} ({scope_label(target)}), disabled.")
                st.rerun()


# ---------------------------------------------------------------------------
# Tab 3 — watchlists, matches & change detection
# ---------------------------------------------------------------------------

def _render_watchlists_tab(session: Session, policy: CollectionAccessPolicy, registry: Any, watchlists: List[Watchlist]) -> None:
    render_section_header(
        "Persistent watchlists",
        "Monitoring profiles that classify discoveries as NEW, PREVIOUSLY SEEN or UPDATED. Each run is capped and audited.",
    )
    wl_service = WatchlistService(session, registry)
    scheduler = CollectionScheduler(session)
    wl_ids = [w.id for w in watchlists]
    ks = kill_switch_engaged()

    if wl_ids:
        total_matches = session.query(func.count(WatchlistMatch.id)).filter(WatchlistMatch.watchlist_id.in_(wl_ids)).scalar() or 0
        total_runs = session.query(func.count(WatchlistRun.id)).filter(WatchlistRun.watchlist_id.in_(wl_ids)).scalar() or 0
    else:
        total_matches = total_runs = 0
    render_kpi_grid([
        kpi_html("Visible watchlists", len(watchlists), "scoped to your access", kind="DB count"),
        kpi_html("Enabled schedules", sum(1 for w in watchlists if w.enabled), kind="DB count", accent="var(--accent-teal)"),
        kpi_html("Match records", total_matches, "across visible watchlists", kind="DB count", accent="var(--accent-amber)"),
        kpi_html("Watchlist runs", total_runs, "across visible watchlists", kind="DB count", accent="var(--accent-purple)"),
    ])

    if not watchlists:
        render_empty_state("No watchlists visible", "Create one below, or ask an administrator for case access.", "👁️")
    for wl in watchlists:
        can_act = policy.can_act(wl.investigation_id)
        ro = "" if can_act else " · read-only"
        with st.expander(f"👁️ #{wl.id}: {wl.name} [{wl.status}] — {scope_label(wl.investigation_id)}{ro}", expanded=False):
            _md(f"""
            <div class="telemetry-box">
                <div>QUERIES <code>{esc(', '.join(wl.get_queries()) or '—')}</code></div>
                <div>PROVIDERS <code>{esc(', '.join(wl.get_providers()) or '—')}</code></div>
                <div>SCHEDULE <code>{esc(wl.schedule)}</code> · ENABLED <code>{esc(wl.enabled)}</code></div>
                <div>LAST RUN {esc(_fmt_ts(wl.last_run_at))} · NEXT RUN {esc(_fmt_ts(wl.next_run_at))}</div>
            </div>
            """)
            if not can_act:
                st.caption(f"🔒 {policy.denial_reason(wl.investigation_id)}")
            c1, c2, c3 = st.columns([2, 2, 2])
            with c1:
                run_clicked = st.button(
                    f"▶ Run Watchlist #{wl.id}", key=f"btn_run_wl_{wl.id}", type="primary",
                    disabled=(not can_act) or ks,
                    help="Live public-source collection (max 10 new canonical documents)." if not ks else "Kill switch engaged.",
                )
            with c2:
                sched_clicked = st.button(
                    "Disable schedule" if wl.enabled else "Enable schedule",
                    key=f"btn_toggle_wl_sched_{wl.id}", disabled=not can_act,
                )
            with c3:
                confirm_del = st.checkbox("Confirm delete", key=f"chk_delete_wl_{wl.id}", disabled=not can_act)
                del_clicked = st.button("🗑️ Delete", key=f"btn_delete_wl_{wl.id}", disabled=(not can_act) or (not confirm_del))
            if run_clicked and can_act and not ks:
                try:
                    with st.spinner("Executing watchlist monitoring across providers…"):
                        run_res = wl_service.run_watchlist(wl.id, **collection_actor_kwargs())
                except Exception as exc:  # noqa: BLE001
                    _report_error(exc)
                else:
                    audit = session.query(CollectionRun).filter_by(run_id=getattr(run_res, "run_id", None)).first()
                    meta = wl_service.get_run_audit(run_res) if audit is not None else {}
                    _report_run(f"Watchlist #{wl.id}", run_res, meta=meta, metrics_source=audit if audit is not None else run_res)
            if sched_clicked and can_act:
                try:
                    if wl.enabled:
                        scheduler.disable_watchlist_schedule(wl.id, **collection_actor_kwargs())
                    else:
                        scheduler.enable_watchlist_schedule(wl.id, wl.schedule, **collection_actor_kwargs())
                except Exception as exc:  # noqa: BLE001
                    _report_error(exc)
                else:
                    st.rerun()
            if del_clicked and can_act and confirm_del:
                try:
                    wl_service.delete_watchlist(wl.id, **collection_actor_kwargs())
                except Exception as exc:  # noqa: BLE001
                    _report_error(exc)
                else:
                    _set_flash("success", "Watchlist deleted.", f"Deleted watchlist #{wl.id}.")
                    st.rerun()

    _render_create_watchlist_form(session, policy, registry, wl_service)
    if watchlists:
        _render_match_inspector(session, policy, wl_service, watchlists)


def _render_create_watchlist_form(session: Session, policy: CollectionAccessPolicy, registry: Any, wl_service: WatchlistService) -> None:
    render_section_header("Create watchlist", "Saved disabled by default; enabling a schedule lets the scheduler run it (still capped).")
    if not policy.role_can_operate:
        render_callout(policy.denial_reason(None), kind="warning", title="Read-only.")
        return
    options, fmt, _ = _investigation_options(session, policy, allow_global=policy.can_operate_global)
    if not options:
        render_callout("You have no authorized investigations to attach a watchlist to.", kind="warning")
        return
    active = get_active_investigation(session)
    default_idx = options.index(active.id) if active and active.id in options else 0
    with st.form("form_create_watchlist"):
        wl_name = st.text_input("Watchlist name", placeholder="e.g. Baltic maritime critical infrastructure")
        selected_inv = st.selectbox("Attach to investigation scope", options=options, index=default_idx, format_func=fmt, key="sb_wl_scope")
        raw_queries = st.text_area("Target queries (exact strings, one per line)", placeholder="Baltic Sea cable\nNord Stream repair", height=90)
        available_keys = registry.list_available_keys()
        default_keys = [k for k in ("google_news", "gdelt") if k in available_keys]
        selected_providers = st.multiselect("Public providers", options=available_keys, default=default_keys, key="ms_wl_providers")
        schedule_opt = st.selectbox("Schedule", options=SCHEDULE_OPTIONS, index=0, key="sb_wl_schedule")
        enable_now = st.checkbox("Enable recurring schedule immediately", value=False)
        if st.form_submit_button("Save watchlist", type="primary"):
            q_list = [q.strip() for q in raw_queries.splitlines() if q.strip()]
            target = selected_inv if selected_inv != 0 else None
            if not wl_name.strip() or not q_list:
                st.error("Watchlist name and at least one target query are required.")
            elif not policy.can_act(target):
                st.error(policy.denial_reason(target))
            else:
                try:
                    created_by = getattr(policy.user, "username", None) or "local_dev_operator"
                    new_wl = wl_service.create_watchlist(
                        name=wl_name.strip(), queries=q_list, investigation_id=target,
                        providers=selected_providers or default_keys, schedule=schedule_opt,
                        enabled=enable_now, created_by=created_by,
                        **collection_actor_kwargs(),
                    )
                except (ValueError, PermissionError) as exc:
                    st.error(str(exc))
                else:
                    _set_flash("success", "Watchlist saved.", f"Created watchlist #{new_wl.id} ({scope_label(target)}).")
                    st.rerun()


def _render_match_inspector(session: Session, policy: CollectionAccessPolicy, wl_service: WatchlistService,
                            watchlists: List[Watchlist]) -> None:
    render_section_header("Match inspector & change detection", "Inspect matches, promote to evidence and review computed signals.")
    wl_map = {w.id: w for w in watchlists}
    c_sel, c_state = st.columns([3, 2])
    with c_sel:
        inspect_wl_id = st.selectbox(
            "Watchlist to inspect", options=list(wl_map), key="sb_inspect_wl",
            format_func=lambda x: f"#{x}: {wl_map[x].name} — {scope_label(wl_map[x].investigation_id)}",
        )
    with c_state:
        state_filter = st.radio("Match state", options=["ALL", "NEW", "PREVIOUSLY_SEEN", "UPDATED"], horizontal=True, key="radio_state_filter")
    wl = wl_map.get(inspect_wl_id)
    if wl is None:
        return
    target_inv = wl.investigation_id
    can_act = policy.can_act(target_inv)
    if not can_act:
        st.caption(f"🔒 Promotion and signal review disabled: {policy.denial_reason(target_inv)}")

    matches = wl_service.get_watchlist_matches(wl.id, state=None if state_filter == "ALL" else state_filter, limit=40)
    if matches:
        doc_ids = list({m.document_id for m in matches})
        docs = {d.id: d for d in session.query(Document).options(joinedload(Document.source)).filter(Document.id.in_(doc_ids)).all()}
        ev_q = session.query(Evidence.document_id).filter(Evidence.document_id.in_(doc_ids))
        ev_q = ev_q.filter(Evidence.investigation_id.is_(None) if target_inv is None else Evidence.investigation_id == target_inv)
        promoted = {row[0] for row in ev_q.all()}
        st.caption(f"Showing {len(matches)} match record(s) (max 40, most recently seen first).")
        state_kind = {"NEW": "observed", "UPDATED": "warning", "PREVIOUSLY_SEEN": "info"}
        for m in matches:
            doc = docs.get(m.document_id)
            if doc is None:
                continue
            _md(f"""
            <div class="neo-panel">
                <div class="neo-panel-title"><span>{esc(doc.title or 'Untitled item')}</span>{status_badge_html(state_kind.get(m.match_state, 'info'), m.match_state)}</div>
                <div class="telemetry-box">
                    <div>SOURCE <code>{esc(doc.source.name if doc.source else 'Unknown')}</code> · PROVIDER <code>{esc(m.matched_provider or doc.platform)}</code> · SEEN <code>{esc(m.seen_count)}</code></div>
                    <div>QUERY <code>{esc(m.matched_query or 'n/a')}</code></div>
                    <div>FIRST SEEN {esc(_fmt_ts(m.first_seen_at, '%Y-%m-%d %H:%M:%S'))} · LAST SEEN {esc(_fmt_ts(m.last_seen_at, '%Y-%m-%d %H:%M:%S'))} · HASH {esc((m.content_hash or '')[:16])}…</div>
                </div>
            </div>
            """)
            if doc.id in promoted:
                st.caption(f"✅ Already evidence in {scope_label(target_inv)}")
            elif st.button("Promote to evidence", key=f"btn_promote_match_{m.id}", disabled=not can_act):
                if policy.can_act(target_inv):
                    _promote_document(session, doc, target_inv, f"Promoted from Watchlist #{wl.id} ({m.match_state})")
    else:
        st.info("No matches for this watchlist under the selected filter.")

    render_section_header("Recent watchlist runs", "Latest 10 runs for this watchlist.")
    wl_runs = session.query(WatchlistRun).filter_by(watchlist_id=wl.id).order_by(WatchlistRun.id.desc()).limit(10).all()
    if wl_runs:
        st.dataframe(pd.DataFrame([{
            "Run ID": r.run_id, "Status": r.status, "Discovered": r.items_discovered, "New": r.items_new,
            "Seen": r.items_seen, "Updated": r.items_updated, "Failed": r.items_failed,
            "Duration (s)": r.duration_seconds, "Started (UTC)": _fmt_ts(r.started_at, "%Y-%m-%d %H:%M:%S"),
        } for r in wl_runs]), width="stretch", hide_index=True, key="col_wl_runs_table")
        st.caption("Full reconciled metrics for each run are in the Run Audit tab (same run ID).")
    else:
        st.info("No runs recorded for this watchlist yet.")

    _render_detections(session, policy, wl, can_act)


def _render_detections(session: Session, policy: CollectionAccessPolicy, wl: Watchlist, can_act: bool) -> None:
    render_section_header(
        "Observable change signals",
        "Deterministic COMPUTED signals from baseline comparisons. They do not establish intent, coordination or attribution.",
    )
    cd_service = ChangeDetectionService(session)
    _, c_eval = st.columns([3, 1])
    with c_eval:
        if st.button("⚡ Evaluate signals", key=f"btn_eval_cd_{wl.id}", type="primary", disabled=not can_act):
            if policy.can_act(wl.investigation_id):
                try:
                    new_dets = cd_service.evaluate_watchlist(wl.id, user=get_ui_user())
                except Exception as exc:  # noqa: BLE001
                    _report_error(exc)
                else:
                    _set_flash("success", "Signals evaluated.", f"{len(new_dets)} new change signal(s) computed for watchlist #{wl.id}.")
                    st.rerun()
    c_t, c_s = st.columns(2)
    with c_t:
        det_type = st.selectbox("Signal type", options=["ALL"] + [t.value for t in DetectionType], key="sb_det_type_filter")
    with c_s:
        det_status = st.radio("Status", options=["ALL", "NEW", "REVIEWED", "DISMISSED"], horizontal=True, key="radio_det_status_filter")

    dets = cd_service.list_detections(watchlist_id=wl.id, status=det_status, detection_type=det_type)
    if not dets:
        st.info("No change signals recorded for this watchlist under the selected filters.")
        return
    st.caption(f"Showing {min(len(dets), _DETECTION_LIMIT)} of {len(dets)} signal(s).")
    for d in dets[:_DETECTION_LIMIT]:
        d_inv = d.investigation_id if d.investigation_id is not None else wl.investigation_id
        d_can_act = can_act and policy.can_act(d_inv)
        _md(f"""
        <div class="neo-panel">
            <div class="neo-panel-title"><span>{esc(d.title)}</span><span style="display:flex; gap:6px;">{status_badge_html('computed', d.detection_type)}{status_badge_html('info', d.status)}</span></div>
            <div class="telemetry-box">BASELINE <code>{esc(d.baseline_value)}</code> · CURRENT <code>{esc(d.current_value)}</code> · CHANGE <code>{esc(d.change_value)}</code></div>
            <div style="font-size:0.78rem; color: var(--text-muted); margin-top:6px;">{esc(d.description)}</div>
        </div>
        """)
        c_rev, c_dis, c_exp = st.columns([2, 2, 6])
        with c_rev:
            if d.status == "NEW" and st.button("Mark reviewed", key=f"btn_rev_det_{d.id}", disabled=not d_can_act):
                if policy.can_act(d_inv):
                    _update_detection(cd_service, d.id, "REVIEWED")
        with c_dis:
            if d.status != "DISMISSED" and st.button("Dismiss", key=f"btn_dsm_det_{d.id}", disabled=not d_can_act):
                if policy.can_act(d_inv):
                    _update_detection(cd_service, d.id, "DISMISSED")
        with c_exp:
            if st.button("🤖 Explain signal (AI)", key=f"btn_exp_det_{d.id}", disabled=not d_can_act):
                if policy.can_act(d_inv):
                    with st.spinner("Synthesizing grounded explanation…"):
                        explanation = cd_service.explain_detection(d.id, user=get_ui_user())
                    st.session_state[f"exp_det_text_{d.id}"] = explanation.get("synthesis", "")
        exp_text = st.session_state.get(f"exp_det_text_{d.id}")
        if exp_text and d_can_act:
            with st.expander(f"AI explanation for signal #{d.id}", expanded=True):
                st.markdown(render_ai_output_html(exp_text, scope_label=scope_label(d_inv)), unsafe_allow_html=True)


def _update_detection(cd_service: ChangeDetectionService, detection_id: int, status: str) -> None:
    try:
        cd_service.update_status(detection_id, status, user=get_ui_user())
    except Exception as exc:  # noqa: BLE001
        _report_error(exc)
    else:
        st.rerun()


def _promote_document(session: Session, doc: Document, investigation_id: Optional[int], notes: str) -> None:
    text = doc.text or doc.title or ""
    try:
        ev_item = create_evidence_item(
            session=session,
            document_id=doc.id,
            excerpt=text[:220],
            analyst_notes=notes,
            investigation_id=investigation_id,
            user=get_ui_user(),
            require_excerpt_in_source=True,
        )
    except Exception as exc:  # noqa: BLE001
        render_callout(f"Promotion failed: {type(exc).__name__}: {exc}", kind="danger")
        return
    _set_flash(
        "success", "Promoted to evidence.",
        f"Created {ev_item.evidence_id} in {scope_label(investigation_id)}. It is evidence, not a validated finding.",
    )
    st.rerun()


# ---------------------------------------------------------------------------
# Tab 4 — on-demand collection
# ---------------------------------------------------------------------------

def _render_on_demand_tab(session: Session, policy: CollectionAccessPolicy, registry: Any) -> None:
    render_section_header(
        "On-demand public-source collection",
        f"Live retrieval from curated public sources. Hard limit: at most {HARD_MAX_NEW_DOCUMENTS} new canonical documents per run.",
    )
    ks = kill_switch_engaged()
    if not policy.role_can_operate:
        render_callout(policy.denial_reason(None), kind="warning", title="Operator authorization required.")

    # Target scope must be chosen explicitly: an authorized investigation, or explicit global.
    invs = accessible_investigations(session)
    inv_map = {inv.id: inv for inv in invs}
    scope_options: List[int] = [-1] + [inv.id for inv in invs] + ([0] if policy.can_operate_global else [])

    def fmt_scope(x: int) -> str:
        if x == -1:
            return "— Choose a target scope —"
        if x == 0:
            return "Global catalog (explicit, not bound to a case)"
        inv = inv_map.get(x)
        return f"Investigation #{x}: {inv.title[:60]}" if inv else f"Investigation #{x}"

    active = get_active_investigation(session)
    default_idx = scope_options.index(active.id) if active and active.id in scope_options else 0
    target_choice = st.selectbox("Target scope", options=scope_options, index=default_idx, format_func=fmt_scope,
                                 key="sb_ondemand_scope", help="Collected documents are bound to this investigation.")
    if policy.is_scoped:
        st.caption("Case-scoped analysts can collect only into their authorized investigations.")

    col_mode = st.radio(
        "Collection mode",
        options=["Public News Search (Google News RSS)", "Direct Public RSS / Atom Feed URL"],
        horizontal=True, key="radio_ondemand_col_mode",
    )
    params: Dict[str, Any] = {}
    queries_to_run: List[str] = []
    providers_to_run: List[str] = []
    feed_blocked = False
    if "Google News" in col_mode:
        c_q, c_lang = st.columns([7, 3])
        with c_q:
            search_query = st.text_input("Search query (Google News RSS)", value="", placeholder="e.g. Baltic Sea subsea pipeline",
                                         key="input_ondemand_query")
        with c_lang:
            lang_region = st.selectbox("Language & region", options=["en-US", "de-DE", "ru-RU", "zh-CN"], index=0, key="sb_ondemand_lang")
        lang_code, country_code = lang_region.split("-")
        params = {"hl": lang_region, "gl": country_code, "ceid": f"{country_code}:{lang_code}"}
        queries_to_run = [search_query.strip()] if search_query.strip() else []
        providers_to_run = ["google_news"]
    else:
        if not DIRECT_FEED_COLLECTION_ENABLED:
            feed_blocked = True
            render_callout(
                "Direct arbitrary RSS/Atom collection is disabled by security policy (SEC-01/SEC-02). Use curated sources such as Google News RSS.",
                kind="warning", title="Disabled by policy.",
            )
        c_f, c_k = st.columns([7, 3])
        with c_f:
            feed_url = st.text_input("Public RSS / Atom feed URL", value="", placeholder="https://…", disabled=feed_blocked, key="input_ondemand_feed")
        with c_k:
            kw_filter = st.text_input("Optional keyword filter", value="", disabled=feed_blocked, key="input_ondemand_kw")
        params = {"feed_url": feed_url.strip()}
        queries_to_run = [kw_filter.strip()] if kw_filter.strip() else ["*"]
        providers_to_run = ["rss"]

    c_lim, c_lim_note = st.columns([5, 5])
    with c_lim:
        max_new_docs_ui = st.number_input(
            f"Max new canonical documents (1–{HARD_MAX_NEW_DOCUMENTS})",
            min_value=1, max_value=HARD_MAX_NEW_DOCUMENTS, value=DEFAULT_ON_DEMAND_LIMIT, step=1,
            key="input_ondemand_max_new_docs",
            help="Service-enforced ceiling. Discovered items beyond it are left unprocessed and reported.",
        )
    with c_lim_note:
        st.caption(
            f"🛡️ The service rejects any value above {HARD_MAX_NEW_DOCUMENTS}. Items beyond the limit are left untouched "
            "(no documents, no appearances) and counted as 'unprocessed (hard limit)'."
        )

    nonce = int(st.session_state.get("_ondemand_confirm_nonce", 0))
    confirmed = st.checkbox(LIVE_CONFIRM_LABEL, value=False, key=f"chk_ondemand_confirm_{nonce}")

    target_inv_id = None if target_choice in (-1, 0) else int(target_choice)
    scope_chosen = target_choice != -1
    query_ok = bool(queries_to_run) and (providers_to_run != ["rss"] or bool(params.get("feed_url")))
    can_act = scope_chosen and policy.can_act(target_inv_id)
    operator = getattr(policy.user, "username", None) or ("SYSTEM (local_dev_operator)" if policy.mode == "local_dev" else "not signed in")
    ep_summary = ", ".join(queries_to_run) or "—"
    if params.get("feed_url"):
        ep_summary += f" · endpoint {params['feed_url']}"
    _md(f"""
    <div class="neo-panel">
        <div class="neo-panel-title"><span>Pre-collection summary</span><span>{status_badge_html('warning', 'live network retrieval')}</span></div>
        <div class="telemetry-box">
            <div>TARGET <code>{esc(fmt_scope(target_choice))}</code></div>
            <div>OPERATOR <code>{esc(operator)}</code></div>
            <div>PROVIDER(S) <code>{esc(', '.join(providers_to_run))}</code></div>
            <div>QUERY / ENDPOINT <code>{esc(ep_summary)}</code></div>
            <div>LIMIT <code>{esc(int(max_new_docs_ui))} new canonical documents max (hard ceiling {esc(HARD_MAX_NEW_DOCUMENTS)})</code></div>
            <div>ACCESS POLICY zero-auth public endpoints only · polite rate limiting · no private data</div>
        </div>
    </div>
    """)

    blockers = []
    if ks:
        blockers.append("kill switch engaged")
    if not scope_chosen:
        blockers.append("choose a target scope")
    elif not can_act:
        blockers.append(policy.denial_reason(target_inv_id))
    if feed_blocked:
        blockers.append("direct feeds disabled by policy")
    if not query_ok:
        blockers.append("enter a query" if providers_to_run == ["google_news"] else "enter a feed URL")
    if not confirmed:
        blockers.append("tick the live-collection confirmation")
    if blockers:
        st.caption("Collection disabled until: " + "; ".join(blockers) + ".")

    clicked = st.button("Initiate On-Demand Collection", type="primary", disabled=bool(blockers), key="btn_ondemand_collect")
    if clicked and not blockers:
        orchestrator = CollectionOrchestrator(session, registry)
        try:
            with st.spinner("Executing on-demand public discovery and provenance reconciliation…"):
                run_rec = orchestrator.execute_collection(
                    queries=queries_to_run,
                    provider_keys=providers_to_run,
                    investigation_id=target_inv_id,
                    parameters=params,
                    max_new_documents=int(max_new_docs_ui),
                    **collection_actor_kwargs(),
                )
        except Exception as exc:  # noqa: BLE001
            _report_error(exc)
            return
        st.session_state["_ondemand_confirm_nonce"] = nonce + 1  # require re-confirmation for the next run
        _report_run("On-demand", run_rec)


# ---------------------------------------------------------------------------
# Tab 5 — run audit & document provenance
# ---------------------------------------------------------------------------

def _render_audit_tab(session: Session, policy: CollectionAccessPolicy, runs: List[CollectionRun]) -> None:
    render_section_header(
        "Auditable collection runs",
        "Reconciled metrics: every discovered record lands in exactly one outcome bucket (identity check).",
    )
    active = get_active_investigation(session)
    if active:
        choice = st.radio(
            "Run scope", options=[f"Investigation #{active.id} runs only", "All runs visible to me"],
            horizontal=True, key="radio_col_run_scope",
        )
        if choice.startswith("Investigation"):
            runs = [r for r in runs if r.target_investigation_id == active.id]
    shown = runs[:_RUN_TABLE_LIMIT]
    if not shown:
        render_empty_state("No collection runs", "No recorded runs are visible for this scope yet.", "📋")
    else:
        metrics_by_run = {r.run_id: reconcile_collection_run_metrics(r, session=session) for r in shown}
        st.caption(f"Showing {len(shown)} of {len(runs)} visible run(s) (newest first; scan window {_RUN_LIST_LIMIT}).")
        st.plotly_chart(
            build_outcome_figure([(r.run_id, metrics_by_run[r.run_id]) for r in shown[:12]]),
            width="stretch", key="col_audit_outcomes_chart",
        )
        st.caption("Chart: latest 12 runs; bar length = discovered records, segments = outcome buckets.")
        st.dataframe(pd.DataFrame(metrics_table_rows(shown, metrics_by_run)), width="stretch", hide_index=True, key="col_audit_runs_table")
        broken = [rid for rid, m in metrics_by_run.items() if not m.get("identity_holds")]
        if broken:
            render_callout(
                f"{len(broken)} run(s) violate the accounting identity: {', '.join(broken[:5])}. Inspect them below.",
                kind="danger", title="Discrepancy flagged.",
            )

        run_ids = [r.run_id for r in shown]
        selected_run_id = st.selectbox("Inspect run", options=run_ids, key="sb_inspect_run")
        selected = next((r for r in shown if r.run_id == selected_run_id), None)
        if selected is not None:
            meta = selected.get_audit_metadata()
            render_run_reconciliation(metrics_by_run[selected.run_id], meta, key=f"audit_{selected.id}")
            errors = selected.get_errors()
            if errors:
                with st.expander(f"Errors & failure details ({len(errors)})", expanded=False):
                    st.dataframe(pd.DataFrame([{
                        "Provider": str(e.get("provider", "")), "Error": str(e.get("error", ""))[:300], "Time": str(e.get("time", "")),
                    } for e in errors]), width="stretch", hide_index=True, key=f"col_run_errors_{selected.id}")
            with st.expander("Raw audit record (JSON)", expanded=False):
                st.json({
                    "run_id": selected.run_id, "status": selected.status,
                    "target_investigation_id": selected.target_investigation_id,
                    "started_at": selected.started_at.isoformat() if selected.started_at else None,
                    "completed_at": selected.completed_at.isoformat() if selected.completed_at else None,
                    "duration_seconds": selected.duration_seconds,
                    "providers_attempted": selected.get_providers_attempted(),
                    "audit_metadata": meta or "legacy run: none recorded",
                })

    _render_discovered_documents(session, policy, active)


def _render_discovered_documents(session: Session, policy: CollectionAccessPolicy, active: Any) -> None:
    render_section_header(
        "Collected documents & provenance",
        "Collected documents are raw material, not evidence. Promote explicitly; validation remains a human step.",
    )
    target_inv = active.id if active else None
    if active:
        docs = get_investigation_documents(session, active.id, limit=20)
        st.caption(f"Latest 20 documents associated with Investigation #{active.id}.")
    else:
        docs = get_operational_catalog_documents(session, limit=20, user=get_ui_user(), enforce_visibility=True)
        st.caption("Global catalog: latest 20 non-synthetic documents by publication time.")
    if not docs:
        render_empty_state("No documents", "No collected documents in this scope yet.", "🗂️")
        return

    can_act = policy.can_act(target_inv)
    if not can_act:
        st.caption(f"🔒 Promotion disabled: {policy.denial_reason(target_inv)}")
    doc_ids = [d.id for d in docs]
    ev_q = session.query(Evidence.document_id).filter(Evidence.document_id.in_(doc_ids))
    ev_q = ev_q.filter(Evidence.investigation_id.is_(None) if target_inv is None else Evidence.investigation_id == target_inv)
    promoted = {row[0] for row in ev_q.all()}

    for doc in docs:
        app_rec = doc.appearances[0] if doc.appearances else None
        meta = app_rec.get_metadata() if app_rec else {}
        coll_prov = meta.get("collection_provider") or doc.platform
        run_id_tag = meta.get("run_id")
        snippet = bool(meta.get("is_snippet_only", False))
        badges = [
            status_badge_html("not_established" if snippet else "observed", "snippet only" if snippet else "full text"),
            status_badge_html("info", f"run {run_id_tag}") if run_id_tag else status_badge_html("not_established", "pre-audit / legacy loader"),
        ]
        url = safe_url(doc.url)
        url_html = f'<a href="{url}" target="_blank" rel="noopener noreferrer nofollow">{esc((doc.url or "")[:70])}</a>' if url else esc(doc.url or "n/a")
        excerpt = (doc.text or "")[:160]
        _md(f"""
        <div class="neo-panel">
            <div class="neo-panel-title"><span>{esc(doc.title or 'Untitled')}</span><span>DOC #{esc(doc.id)} · {esc(doc.platform)}</span></div>
            <div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:6px;">{''.join(badges)}</div>
            <div class="telemetry-box">
                <div>SOURCE <code>{esc(doc.source.name if doc.source else 'Unknown')}</code> · COLLECTOR <code>{esc(coll_prov)}</code></div>
                <div>PUBLISHED {esc(_fmt_ts(doc.publication_timestamp))} · COLLECTED {esc(_fmt_ts(doc.collection_timestamp))}</div>
                <div>SHA-256 {esc((doc.content_hash or '')[:16])}… · URL {url_html}</div>
            </div>
            <div style="font-size:0.78rem; color: var(--text-muted); font-style: italic; margin-top:6px;">“{esc(excerpt)}{'…' if len(doc.text or '') > 160 else ''}”</div>
        </div>
        """)
        if is_multilingual_document(doc):
            render_multilingual_content_view(doc, key_prefix=f"col_doc_{doc.id}")
        if doc.id in promoted:
            st.caption(f"✅ Already evidence in {scope_label(target_inv)}")
        elif st.button("Promote to evidence", key=f"btn_promote_doc_{doc.id}", disabled=not can_act):
            if policy.can_act(target_inv):
                _promote_document(session, doc, target_inv, f"Promoted from public collector: {coll_prov} (run: {run_id_tag or 'legacy'})")
