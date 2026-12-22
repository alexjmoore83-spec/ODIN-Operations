"""
Data layer for the Home page (and the shared, truthful system-status strip).

Rules followed here:
* Every number is produced by an aggregate SQL query or an explicit computation, and is returned
  together with what it is (DB count / computed / sample) so the UI can label it.
* Synthetic fixtures are excluded from operational metrics unless the active case is itself a
  synthetic fixture (in which case the UI shows an explicit synthetic notice).
* Heavy computations (theme clustering, narrative lifecycles) are wrapped in ``st.cache_data``
  keyed by primitive tuples; ORM objects and the Session are never cached.
* Samples are bounded and their size/date range are disclosed.
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import streamlit as st
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.ui.context import get_ui_user
from app.core.config import settings
from app.database.models import (
    AnalyticFinding,
    CollectionRun,
    Document,
    Evidence,
    Investigation,
    Narrative,
    NarrativeDocument,
    Source,
)
from app.investigations.scoping import (
    clean_text_for_nlp,
    exclude_synthetic_documents,
    get_investigation_document_ids,
    get_investigation_narratives,
    get_operational_narratives,
    is_synthetic_document,
    is_synthetic_investigation,
)

THEME_SAMPLE_LIMIT = 300
THEME_WINDOW_HOURS = 72
SMALL_SAMPLE_THRESHOLD = 30
HISTORICAL_AFTER_DAYS = 7
BACKFILL_LAG_DAYS = 7
NARRATIVE_LIMIT = 12
INTEGRITY_CHECK_LIMIT = 25

# Navigation targets for in-page entry points (labels mirror app/main.py NAV_OPTIONS).
NAV_TARGETS: Dict[str, str] = {
    "home": "🏠 HOME",
    "workspace": "🔬 WORKSPACE",
    "narratives": "📢 NARRATIVES",
    "networks": "🕸️ NETWORKS",
    "propagation": "🌊 PROPAGATION",
    "geospatial": "🗺️ GEOSPATIAL",
    "investigations": "🔎 INVESTIGATIONS",
    "evidence": "📁 EVIDENCE",
    "collection": "📡 COLLECTION",
    "osint": "🛰️ OSINT TOOLS",
    "ai_analyst": "🤖 AI ANALYST",
    "reports": "📑 REPORTS",
    "settings": "⚙️ SETTINGS",
}


def navigate_to(slug: str) -> None:
    """
    ``on_click`` callback for entry-point buttons. Runs before the next script run, so it may
    set the nav radio's state before that widget is instantiated; app/main.py also re-resolves
    the page from the changed ``nav`` query parameter. No explicit rerun is needed.
    """
    label = NAV_TARGETS.get(slug)
    if not label:
        return
    st.session_state["main_nav_selection"] = label
    st.query_params["nav"] = slug


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------

def _scalar(q) -> int:
    try:
        return int(q.scalar() or 0)
    except Exception:
        return 0


def _naive_utc(ts: Any) -> Optional[datetime]:
    if ts is None:
        return None
    if getattr(ts, "tzinfo", None) is not None:
        return ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts


def _fmt_date(ts: Optional[datetime]) -> str:
    return ts.strftime("%Y-%m-%d %H:%M UTC") if ts else "n/a"


def _operational_source_filter():
    return (
        or_(Source.source_type.is_(None), Source.source_type != "synthetic_social"),
        ~Source.name.like("%SYNTHETIC%"),
    )


# ---------------------------------------------------------------------------
# Scope counts
# ---------------------------------------------------------------------------

def catalog_fingerprint(session: Session) -> Tuple[int, int]:
    """(document count, max document id): a cheap cache key that changes whenever documents are added/removed."""
    n, mx = session.query(func.count(Document.id), func.max(Document.id)).one()
    return int(n or 0), int(mx or 0)


@st.cache_data(ttl=120, show_spinner=False, max_entries=8)
def _operational_aggregates(fingerprint: Tuple[int, int], _session: Session) -> Dict[str, Any]:
    """
    Synthetic-exclusion requires a LIKE scan over document text, so the operational count and
    platform breakdown are cached per catalog fingerprint (``_session`` is not hashed or cached).
    """
    operational = exclude_synthetic_documents(_session.query(Document.id)).count()
    rows = (
        exclude_synthetic_documents(_session.query(Document.platform, func.count(Document.id)))
        .group_by(Document.platform)
        .order_by(func.count(Document.id).desc())
        .limit(8)
        .all()
    )
    return {"operational_docs": int(operational), "platforms": [(p or "unknown", int(n)) for p, n in rows]}


def operational_aggregates(session: Session) -> Dict[str, Any]:
    return _operational_aggregates(catalog_fingerprint(session), session)

def global_scope_counts(session: Session, accessible: Sequence[Investigation]) -> Dict[str, Any]:
    """Aggregate counts for the unscoped catalog view, limited to investigations the user can access."""
    operational_case_ids = [i.id for i in accessible if not is_synthetic_investigation(i)]
    synthetic_case_ids = [i.id for i in accessible if is_synthetic_investigation(i)]
    accessible_ids = [i.id for i in accessible]

    from app.investigations.scoping import catalog_restricted, document_visibility

    restricted = catalog_restricted(get_ui_user())
    if restricted:
        # Corpus-wide totals would disclose the size of data the user may not see: count only visible documents.
        vis_ids = document_visibility(session, get_ui_user()).allow or set()
        total_docs = len(vis_ids)
        operational_docs = len(vis_ids)
        sources_operational = 0
    else:
        total_docs = catalog_fingerprint(session)[0]
        operational_docs = operational_aggregates(session)["operational_docs"]
        sources_operational = _scalar(
            session.query(func.count(Source.id)).filter(*_operational_source_filter())
        )

    def _ev(ids: List[int]) -> int:
        return _scalar(session.query(func.count(Evidence.id)).filter(Evidence.investigation_id.in_(ids))) if ids else 0

    def _f(ids: List[int], validated: Optional[bool] = None) -> int:
        if not ids:
            return 0
        q = session.query(func.count(AnalyticFinding.id)).filter(AnalyticFinding.investigation_id.in_(ids))
        if validated is not None:
            q = q.filter(AnalyticFinding.analyst_validated.is_(validated))
        return _scalar(q)

    return {
        "total_docs": total_docs,
        "operational_docs": operational_docs,
        "synthetic_docs": max(total_docs - operational_docs, 0),
        "sources_operational": sources_operational,
        "accessible_cases": len(accessible_ids),
        "operational_cases": len(operational_case_ids),
        "synthetic_cases": len(synthetic_case_ids),
        "evidence_operational": _ev(operational_case_ids),
        "evidence_synthetic_excluded": _ev(synthetic_case_ids),
        "evidence_unattached": 0 if restricted else _scalar(
            session.query(func.count(Evidence.id)).filter(Evidence.investigation_id.is_(None))
        ),
        "findings_operational": _f(operational_case_ids),
        "findings_validated": _f(operational_case_ids, True),
        "findings_synthetic_excluded": _f(synthetic_case_ids),
    }


def case_scope_counts(session: Session, inv: Investigation) -> Dict[str, Any]:
    """Aggregate counts for one (already authorized) investigation."""
    synthetic_case = is_synthetic_investigation(inv)
    doc_ids = get_investigation_document_ids(session, inv.id)
    if doc_ids and not synthetic_case:
        kept = {
            r[0]
            for r in exclude_synthetic_documents(session.query(Document.id)).filter(Document.id.in_(doc_ids)).all()
        }
    else:
        kept = set(doc_ids)
    evidence_docs = {
        r[0]
        for r in session.query(Evidence.document_id)
        .filter(Evidence.investigation_id == inv.id, Evidence.document_id.isnot(None))
        .all()
    }
    findings = _scalar(session.query(func.count(AnalyticFinding.id)).filter(AnalyticFinding.investigation_id == inv.id))
    validated = _scalar(
        session.query(func.count(AnalyticFinding.id)).filter(
            AnalyticFinding.investigation_id == inv.id, AnalyticFinding.analyst_validated.is_(True)
        )
    )
    platforms = (
        _scalar(session.query(func.count(func.distinct(Document.platform))).filter(Document.id.in_(kept)))
        if kept else 0
    )
    pub_min = pub_max = None
    from app.investigations.scoping import undated_document_ids

    dated = kept - undated_document_ids(session, kept) if kept else set()
    if dated:
        pub_min, pub_max = session.query(
            func.min(Document.publication_timestamp), func.max(Document.publication_timestamp)
        ).filter(Document.id.in_(dated)).one()
    return {
        "synthetic_case": synthetic_case,
        "doc_ids": sorted(kept),
        "documents": len(kept),
        "documents_synthetic_excluded": len(doc_ids) - len(kept),
        "documents_unregistered": len(kept - evidence_docs),
        "evidence": _scalar(session.query(func.count(Evidence.id)).filter(Evidence.investigation_id == inv.id)),
        "findings": findings,
        "validated": validated,
        "requires_validation": max(findings - validated, 0),
        "platforms": platforms,
        "pub_min": _naive_utc(pub_min),
        "pub_max": _naive_utc(pub_max),
    }


def platform_document_counts(session: Session, doc_ids: Optional[Iterable[int]]) -> List[Tuple[str, int]]:
    """(platform, document count) via GROUP BY. ``doc_ids=None`` -> operational global catalog."""
    if doc_ids is None:
        from app.investigations.scoping import catalog_restricted, document_visibility

        if catalog_restricted(get_ui_user()):
            doc_ids = document_visibility(session, get_ui_user()).allow or set()
        else:
            return list(operational_aggregates(session)["platforms"])
    ids = list(doc_ids)
    if not ids:
        return []
    q = session.query(Document.platform, func.count(Document.id)).filter(Document.id.in_(ids))
    rows = q.group_by(Document.platform).order_by(func.count(Document.id).desc()).limit(8).all()
    return [(p or "unknown", int(n)) for p, n in rows]


def platform_evidence_counts(session: Session, case_ids: Sequence[int]) -> List[Tuple[str, int]]:
    """(platform, evidence count) for evidence attached to the given cases (single grouped query)."""
    if not case_ids:
        return []
    rows = (
        session.query(Document.platform, func.count(Evidence.id))
        .select_from(Evidence)
        .outerjoin(Document, Evidence.document_id == Document.id)
        .filter(Evidence.investigation_id.in_(list(case_ids)))
        .group_by(Document.platform)
        .all()
    )
    return sorted(((p or "no linked document", int(n)) for p, n in rows), key=lambda x: -x[1])


# ---------------------------------------------------------------------------
# Emerging themes (computed, bounded sample, disclosed)
# ---------------------------------------------------------------------------

def load_theme_sample(
    session: Session,
    doc_ids: Optional[Sequence[int]],
    include_synthetic: bool,
    limit: int = THEME_SAMPLE_LIMIT,
) -> List[Tuple[int, str, str, str, Optional[str], Optional[str]]]:
    """
    Most recent ``limit`` documents (by publication time) as primitive tuples:
    (id, cleaned_text[:1500], platform, author, published_iso, collected_iso).
    ``doc_ids=None`` -> operational global catalog (synthetic excluded).
    """
    cols = (
        Document.id,
        Document.text,
        Document.platform,
        Document.author,
        Document.publication_timestamp,
        Document.collection_timestamp,
    )
    if doc_ids is None:
        q = exclude_synthetic_documents(session.query(*cols))
    else:
        if not doc_ids:
            return []
        q = session.query(*cols).filter(Document.id.in_(list(doc_ids)))
        if not include_synthetic:
            q = exclude_synthetic_documents(q)
    rows = q.order_by(Document.publication_timestamp.desc()).limit(limit).all()
    # Sources that state no publication date carry a collection-time placeholder: never use it as
    # a publication time (it would become the "latest publication" and distort velocity windows).
    from app.investigations.scoping import undated_document_ids

    undated = undated_document_ids(session, [r[0] for r in rows])
    out = []
    for d_id, text, platform, author, pub, coll in rows:
        pub_n, coll_n = (None if d_id in undated else _naive_utc(pub)), _naive_utc(coll)
        out.append((
            int(d_id),
            clean_text_for_nlp(text or "")[:1500],
            platform or "unknown",
            author or "unknown",
            pub_n.isoformat() if pub_n else None,
            coll_n.isoformat() if coll_n else None,
        ))
    return out


def describe_sample(rows: Sequence[Tuple], scope_total: Optional[int] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Size, publication range, collection lag and the warnings the UI must show for a theme sample."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    pubs = [datetime.fromisoformat(r[4]) for r in rows if r[4]]
    lags = [
        (datetime.fromisoformat(r[5]) - datetime.fromisoformat(r[4])).total_seconds() / 86400.0
        for r in rows if r[4] and r[5]
    ]
    earliest = min(pubs) if pubs else None
    latest = max(pubs) if pubs else None
    median_lag = statistics.median(lags) if lags else None
    warnings: List[str] = []
    n = len(rows)
    if n and n < SMALL_SAMPLE_THRESHOLD:
        warnings.append(
            f"Small sample ({n} documents): theme clusters and window counts are unstable and should not be generalised."
        )
    if len(pubs) < n:
        warnings.append(f"{n - len(pubs)} document(s) lack a publication timestamp and cannot be placed in a window.")
    if latest and (now - latest) > timedelta(days=HISTORICAL_AFTER_DAYS):
        warnings.append(
            f"Historical sample: the latest publication is {_fmt_date(latest)}. Windows are anchored to that "
            "timestamp, not to the current time — this is not live activity."
        )
    if median_lag is not None and median_lag > BACKFILL_LAG_DAYS:
        warnings.append(
            f"Backfilled collection: median gap between publication and collection is {median_lag:.0f} days, "
            "so the sample reflects what was collected, not how content appeared over time."
        )
    return {
        "n": n,
        "scope_total": scope_total,
        "earliest": earliest,
        "latest": latest,
        "median_collection_lag_days": median_lag,
        "warnings": warnings,
    }


@st.cache_data(ttl=300, show_spinner=False, max_entries=24)
def compute_theme_profile(sample_key: Tuple, window_hours: int, _rows: Tuple) -> List[Dict[str, Any]]:
    """
    Cached theme clustering. ``sample_key`` (doc ids + publication timestamps) is the cache key;
    ``_rows`` carries the primitive payload and is not hashed. Returns plain dicts only.
    """
    from app.nlp.themes import detect_emerging_themes

    docs = [
        {"id": r[0], "text": r[1], "platform": r[2], "author": r[3], "published_at": r[4]}
        for r in _rows
    ]
    if len(docs) < 2:
        return []
    themes = detect_emerging_themes(docs, n_themes=min(5, len(docs)), time_window_hours=window_hours)
    return [
        {
            "title": str(t.get("title", "")),
            "keywords": [str(k) for k in (t.get("keywords") or [])[:4]],
            "total_volume": int(t.get("total_volume", 0)),
            "recent_volume": int(t.get("recent_volume", 0)),
            "prior_volume": int(t.get("prior_volume", 0)),
            "volume_delta": int(t.get("volume_delta", 0)),
            "velocity_display": str(t.get("velocity_display", "N/A")),
            "velocity_status": str(t.get("velocity_status", "")),
            "cross_platform_count": int(t.get("cross_platform_count", 0)),
            "sample_size_status": str(t.get("sample_size_status", "")),
            "emerging_score": float(t.get("emerging_score", 0.0)),
        }
        for t in themes
    ]


def theme_sample_key(rows: Sequence[Tuple]) -> Tuple:
    return tuple((r[0], r[4]) for r in rows)


# ---------------------------------------------------------------------------
# Narratives (bounded; lifecycles computed from publication timestamps)
# ---------------------------------------------------------------------------

@st.cache_data(ttl=300, show_spinner=False, max_entries=24)
def compute_narrative_lifecycles(table_key: Tuple, _payload: Tuple) -> List[Dict[str, Any]]:
    """``_payload`` = ((narrative_id, name, status, (iso_ts, ...)), ...). Returns plain dict rows."""
    from app.nlp.narratives import calculate_narrative_lifecycle

    rows = []
    for nid, name, status, stamps in _payload:
        docs = [{"published_at": datetime.fromisoformat(s)} for s in stamps]
        lc = calculate_narrative_lifecycle(docs) if docs else {}
        rows.append({
            "Narrative": name,
            "Status": status,
            "Docs in scope": len(stamps),
            "Trajectory (computed)": str(lc.get("current_trajectory", "n/a")),
            "Phase (computed)": str(lc.get("lifecycle_phase", "n/a")),
            "Peak docs/day": int(lc.get("peak_volume", 0) or 0),
        })
    return rows


def narrative_table(session: Session, inv: Optional[Investigation], case_doc_ids: Optional[Sequence[int]]) -> Dict[str, Any]:
    """Narratives in scope with lifecycle metrics computed over in-scope documents only."""
    if inv is not None:
        narratives = get_investigation_narratives(session, inv.id)
    else:
        narratives = get_operational_narratives(session, user=get_ui_user(), enforce_visibility=True)
    total = len(narratives)
    narratives = sorted(narratives, key=lambda n: n.id)[:NARRATIVE_LIMIT]
    if not narratives:
        return {"rows": [], "total": total, "shown": 0}
    ids = [n.id for n in narratives]
    q = (
        session.query(NarrativeDocument.narrative_id, Document.publication_timestamp)
        .join(Document, NarrativeDocument.document_id == Document.id)
        .filter(NarrativeDocument.narrative_id.in_(ids))
    )
    if case_doc_ids is not None:
        q = q.filter(Document.id.in_(list(case_doc_ids)))
    stamps: Dict[int, List[str]] = {i: [] for i in ids}
    for nid, ts in q.limit(50000).all():
        ts_n = _naive_utc(ts)
        if ts_n:
            stamps[nid].append(ts_n.isoformat())
    payload = tuple((n.id, n.name, n.status, tuple(sorted(stamps[n.id]))) for n in narratives)
    key = tuple((p[0], p[1], p[2], len(p[3]), p[3][0] if p[3] else None, p[3][-1] if p[3] else None) for p in payload)
    return {"rows": compute_narrative_lifecycles(key, payload), "total": total, "shown": len(narratives)}


# ---------------------------------------------------------------------------
# Collection runs
# ---------------------------------------------------------------------------

def latest_collection_run(
    session: Session,
    investigation_id: Optional[int],
    allowed_ids: Optional[Set[int]],
) -> Optional[Dict[str, Any]]:
    """Most recent CollectionRun in scope, with reconciled metrics (plain dict) or None."""
    from app.collection.metrics import reconcile_collection_run_metrics

    runs = (
        session.query(CollectionRun)
        .options(joinedload(CollectionRun.job))
        .order_by(CollectionRun.started_at.desc())
        .limit(50)
        .all()
    )
    for run in runs:
        target = run.target_investigation_id
        if investigation_id is not None:
            if target != investigation_id:
                continue
        elif target is not None and allowed_ids is not None and target not in allowed_ids:
            continue
        metrics = reconcile_collection_run_metrics(run, session=session)
        new_docs = metrics.get("new_documents") or 0
        snippet = metrics.get("new_snippet_only_documents")
        metrics["snippet_only_share"] = (
            round(snippet / new_docs, 3) if (metrics.get("snippet_split_available") and new_docs) else None
        )
        metrics["started_at"] = _naive_utc(run.started_at)
        metrics["completed_at"] = _naive_utc(run.completed_at)
        metrics["providers"] = run.get_providers_attempted()
        metrics["target_investigation_id"] = target
        metrics["operator"] = run.operator
        return metrics
    return None


# ---------------------------------------------------------------------------
# Evidence integrity (on demand, bounded)
# ---------------------------------------------------------------------------

def run_integrity_check(session: Session, investigation_id: int, limit: int = INTEGRITY_CHECK_LIMIT) -> Dict[str, Any]:
    """Re-verify up to ``limit`` evidence items of a case. Returns a plain summary dict."""
    from app.evidence.provenance import verify_evidence_integrity

    tokens = [
        r[0]
        for r in session.query(Evidence.evidence_id)
        .filter(Evidence.investigation_id == investigation_id)
        .order_by(Evidence.id.asc())
        .limit(limit)
        .all()
    ]
    total = _scalar(session.query(func.count(Evidence.id)).filter(Evidence.investigation_id == investigation_id))
    results = [verify_evidence_integrity(session, t) for t in tokens]
    doc_ids = [r["document_id"] for r in results if r.get("document_id")]
    synthetic_docs: Set[int] = set()
    if doc_ids:
        docs = session.query(Document).options(joinedload(Document.source)).filter(Document.id.in_(doc_ids)).all()
        synthetic_docs = {d.id for d in docs if is_synthetic_document(d)}
    summary = {
        "checked": len(results),
        "total": total,
        "hash_verified": 0,
        "hash_mismatch": 0,
        "hash_mismatch_synthetic_scheme": 0,
        "hash_unavailable": 0,
        "excerpt_located": 0,
        "excerpt_not_found": 0,
        "excerpt_unchecked": 0,
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }
    for r in results:
        hs, xs = r.get("hash_status"), r.get("excerpt_status")
        if hs == "verified":
            summary["hash_verified"] += 1
        elif hs == "mismatch":
            if r.get("document_id") in synthetic_docs:
                summary["hash_mismatch_synthetic_scheme"] += 1
            else:
                summary["hash_mismatch"] += 1
        else:
            summary["hash_unavailable"] += 1
        if xs in ("exact", "normalized"):
            summary["excerpt_located"] += 1
        elif xs == "not_found":
            summary["excerpt_not_found"] += 1
        else:
            summary["excerpt_unchecked"] += 1
    return summary


# ---------------------------------------------------------------------------
# Truthful system status (shared by Home and Workspace)
# ---------------------------------------------------------------------------

def system_status(user: Any) -> Dict[str, str]:
    """User, role, auth mode and AI provider mode derived from settings / last telemetry (never hardcoded)."""
    auth_on = bool(getattr(settings, "AUTH_ENABLED", True))
    if user is not None:
        user_label = str(getattr(user, "username", "unknown"))
        role = getattr(user, "role", None)
        role_label = str(getattr(role, "value", role) or "unknown")
    else:
        user_label = "local analyst" if not auth_on else "not signed in"
        role_label = "open access" if not auth_on else "none"

    routing = str(getattr(settings, "AI_ROUTING_MODE", "fallback"))
    try:
        from app.ai.gateway import get_ai_gateway

        manifest = get_ai_gateway().get_provider_manifest()
        external = [m["name"] for m in manifest if m.get("enabled") and m.get("key") != "mock" and m.get("has_api_key")]
    except Exception:
        external = []
    if routing == "specific":
        provider_mode = f"specific provider: {getattr(settings, 'AI_ACTIVE_PROVIDER', 'mock')}"
    elif external:
        provider_mode = f"{routing}: " + " → ".join(external[:3]) + " → Mock"
    else:
        provider_mode = "Mock/offline (no external provider enabled)"

    last = st.session_state.get("last_ai_telemetry") or {}
    last_call = (
        f"{last.get('service') or last.get('provider_name') or 'unknown'} · {last.get('route') or last.get('route_badge') or 'n/a'}"
        if last else "no AI request this session"
    )
    return {
        "user": user_label,
        "role": role_label,
        "auth": "enabled" if auth_on else "open access (no sign-in)",
        "provider_mode": provider_mode,
        "last_ai_call": last_call,
        "kill_switch": "ENGAGED" if getattr(settings, "COLLECTION_KILL_SWITCH", False) else "off",
        "env": f"{getattr(settings, 'APP_ENV', 'unknown')} · v{getattr(settings, 'APP_VERSION', '?')}",
    }


def system_status_html(status: Dict[str, str], extra: Optional[List[Tuple[str, str]]] = None) -> str:
    """Escaped mono status strip."""
    from app.ui.components import esc

    items = [
        ("USER", status["user"]),
        ("ROLE", status["role"]),
        ("AUTH", status["auth"]),
        ("AI PROVIDER MODE", status["provider_mode"]),
        ("LAST AI CALL", status["last_ai_call"]),
        ("COLLECTION KILL SWITCH", status["kill_switch"]),
        ("ENV", status["env"]),
    ] + list(extra or [])
    cells = "".join(
        f'<span style="white-space:nowrap;">{esc(k)} <strong style="color: var(--text-secondary);">{esc(v)}</strong></span>'
        for k, v in items
    )
    return (
        '<div class="telemetry-box" role="status" aria-label="System status" '
        'style="display:flex; flex-wrap:wrap; gap:6px 18px; font-size:0.70rem; margin-top:16px;">'
        f"{cells}</div>"
    )
