"""
AI Analyst — evidence-grounded conversational drafting with a visible epistemic audit trail.

* Queries run with the authenticated user and the active (authorized) investigation, so the
  service boundary enforces access and the citation audit is scoped to that case.
* Output is always rendered as AI-generated and unvalidated (``render_ai_output_html``), with
  the scope label, synthetic-data notice, excluded citations, uncited observed statements,
  unregistered (DOC-n) context, cited-evidence provenance and routing telemetry.
* Saving a synthesis creates a draft finding that REQUIRES VALIDATION.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import streamlit as st
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.ai.analyst_agent import AnalystAgent
from app.core.config import settings
from app.database.models import AnalyticFinding, Evidence
from app.investigations.access import InvestigationAccessDenied, can_view_investigation
from app.investigations.scoping import is_synthetic_investigation
from app.investigations.workflow import save_synthesis_as_finding
from app.ui import workspace_widgets as ww
from app.ui.components import (
    esc,
    render_callout,
    render_investigation_banner,
    render_workspace_header,
    status_badge_html,
)
from app.ui.context import auth_disabled, get_active_investigation, get_ui_user

HISTORY_KEY = "chat_history"

SUGGESTED = [
    "What does the attached evidence establish?",
    "Which claims are NOT ESTABLISHED by the evidence?",
    "Summarise the narratives in scope and their lifecycle.",
    "What alternative explanations should I consider?",
    "Show the network and bridging accounts.",
    "How did content move across platforms?",
    "What changed in the most recent material?",
    "Draft an executive overview with citations.",
]


def render_ai_assistant_view(session: Session):
    user = get_ui_user()
    active_inv = get_active_investigation(session)
    scope_key = f"case:{active_inv.id}" if active_inv is not None else "global"

    render_workspace_header(
        title="AI Analyst",
        subtitle="Drafts answers from scoped context; every citation is audited; nothing here is validated until a human signs off.",
        badge="OSINT SYNTHESIS",
        eyebrow="AI synthesis · human review required",
    )

    if active_inv is not None:
        ev_n = session.query(func.count(Evidence.id)).filter(Evidence.investigation_id == active_inv.id).scalar() or 0
        f_n = session.query(func.count(AnalyticFinding.id)).filter(AnalyticFinding.investigation_id == active_inv.id).scalar() or 0
        v_n = (
            session.query(func.count(AnalyticFinding.id))
            .filter(AnalyticFinding.investigation_id == active_inv.id, AnalyticFinding.analyst_validated.is_(True))
            .scalar() or 0
        )
        render_investigation_banner(active_inv, int(ev_n), int(f_n), int(v_n))
        if is_synthetic_investigation(active_inv):
            render_callout(
                "This case is a synthetic test fixture; answers describe generated data.", kind="synthetic", title="Synthetic case."
            )
    else:
        render_investigation_banner(None)
        render_callout(
            "Unscoped questions draw on the global catalog (synthetic fixtures excluded by default). Answers can cite only "
            "evidence you are authorized for, and cannot be saved as findings. Select an investigation in the sidebar for case-scoped work.",
            kind="info", title="Global scope.",
        )

    _render_gateway_strip()

    selected_prompt = _render_suggestions()

    history: List[Dict[str, Any]] = [
        m for m in st.session_state.get(HISTORY_KEY, []) if isinstance(m, dict) and m.get("scope_key") == scope_key
    ]
    with st.chat_message("assistant"):
        st.markdown(
            "I draft answers from the data in the current scope and cite evidence tokens (EVID-…). "
            "Citations I cannot back with evidence in scope are removed and flagged. Treat everything I write as "
            "**interpreted, unvalidated** until an analyst reviews it."
        )
    for idx, msg in enumerate(history):
        if msg.get("role") == "user":
            with st.chat_message("user"):
                st.markdown(msg.get("content", ""))
            continue
        with st.chat_message("assistant"):
            _render_telemetry_line(msg)
            ww.render_ai_message(session, msg, key_prefix=f"ai_{idx}")
            if active_inv is not None:
                _render_save(session, active_inv, user, msg, idx)

    user_input = st.chat_input("Ask a research question…") or selected_prompt
    if user_input:
        _ask(session, active_inv, user, user_input, scope_key)


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def _render_gateway_strip():
    mode = str(settings.AI_ROUTING_MODE)
    try:
        from app.ai.gateway import get_ai_gateway

        manifest = get_ai_gateway().get_provider_manifest()
    except Exception:
        manifest = []
    if mode == "specific":
        match = next((m for m in manifest if m.get("key") == settings.AI_ACTIVE_PROVIDER), None)
        route = f"specific → {match['name'] if match else settings.AI_ACTIVE_PROVIDER}"
    else:
        enabled = [m["name"] for m in manifest if m.get("enabled") and (m.get("has_api_key") or m.get("key") == "mock")]
        route = f"{mode} → " + (" → ".join(enabled[:4]) if enabled else "Mock")
    last = st.session_state.get("last_ai_telemetry") or {}
    last_txt = f"{last.get('service', 'n/a')} · {last.get('route_badge') or last.get('route', 'n/a')}" if last else "none this session"
    ww.md(
        f'<div class="neo-panel" style="padding:10px 14px;">'
        f'<div class="neo-panel-title" style="margin-bottom:6px;"><span>Gateway (configured)</span><span>LAST CALL {esc(last_txt)}</span></div>'
        f'<div class="mono" style="font-size:0.78rem; color: var(--text-secondary); margin-bottom:6px;">{esc(route)}</div>'
        f"{ww.taxonomy_legend_html()}</div>"
    )


def _render_suggestions() -> Optional[str]:
    selected = None
    per_row = 4
    for start in range(0, len(SUGGESTED), per_row):
        cols = st.columns(per_row)
        for i, prompt in enumerate(SUGGESTED[start:start + per_row]):
            with cols[i]:
                if st.button(prompt, key=f"sug_{start + i}", use_container_width=True):
                    selected = prompt
    return selected


def _render_telemetry_line(msg: Dict[str, Any]):
    cells = [
        ("PROVIDER", msg.get("provider")),
        ("MODEL", msg.get("model")),
        ("ROUTE", msg.get("route")),
        ("RUNTIME", msg.get("runtime")),
        ("LATENCY", f"{float(msg.get('latency_ms') or 0):.0f} ms"),
        ("CONTEXT EVIDENCE", msg.get("evidence_count")),
        ("CITATIONS KEPT", len((msg.get("audit") or {}).get("valid_citations") or [])),
    ]
    ww.md(
        '<div class="telemetry-box" style="display:flex; flex-wrap:wrap; gap:3px 14px; margin-bottom:6px;">'
        + "".join(f'<span>{esc(k)} <strong style="color: var(--text-secondary);">{esc(v)}</strong></span>' for k, v in cells)
        + "</div>"
    )


def _render_save(session: Session, active_inv: Any, user: Any, msg: Dict[str, Any], idx: int):
    if msg.get("investigation_id") != active_inv.id or not msg.get("success", True):
        return
    synth = (msg.get("synthesis") or "").strip()
    if not synth:
        return
    finding = None
    if msg.get("saved_finding_id"):
        finding = session.query(AnalyticFinding).filter_by(id=msg["saved_finding_id"], investigation_id=active_inv.id).first()
    if finding is None:
        finding = session.query(AnalyticFinding).filter_by(investigation_id=active_inv.id, finding=synth).first()
    if finding is not None:
        state = status_badge_html("validated") if finding.analyst_validated else status_badge_html("draft", "requires validation")
        ww.md(f'<div class="telemetry-box">SAVED TO CASE #{esc(active_inv.id)} AS FINDING <strong>#{esc(finding.id)}</strong> {state}</div>')
        return
    if st.button("📌 Save as finding (requires validation)", key=f"save_finding_btn_{idx}"):
        if not can_view_investigation(user, active_inv.id):
            st.error(f"Access denied: you are not authorized for Investigation #{active_inv.id}.")
            return
        new_f, created, text = save_synthesis_as_finding(
            session=session, investigation_id=active_inv.id, synthesis=synth, user=user, system_context=(user is None and auth_disabled())
        )
        if new_f is not None:
            msg["saved_finding_id"] = new_f.id
        if created:
            st.rerun()
        st.info(text)


def _ask(session: Session, active_inv: Any, user: Any, question: str, scope_key: str):
    inv_id = active_inv.id if active_inv is not None else None
    history = st.session_state.setdefault(HISTORY_KEY, [])
    with st.chat_message("user"):
        st.markdown(question)
    try:
        with st.spinner("Building scoped context and querying the AI gateway…"):
            result = AnalystAgent(session=session).answer_question(question, investigation_id=inv_id, user=user)
    except InvestigationAccessDenied as exc:
        st.error(str(exc))
        return
    except Exception as exc:  # provider/gateway failure is shown, never raised into the page
        msg = ww.ai_failure_message(question, scope_key, f"{type(exc).__name__}: {exc}", inv_id)
    else:
        msg = ww.ai_result_to_message(result, question, scope_key)
        msg["investigation_id"] = inv_id
        st.session_state["last_ai_telemetry"] = msg["routing_telemetry"]
    history.append({"role": "user", "content": question, "scope_key": scope_key})
    history.append(msg)
    st.rerun()
