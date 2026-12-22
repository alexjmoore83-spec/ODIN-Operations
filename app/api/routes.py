"""
FastAPI Routes for programmatic OSINT and Information Operations analysis.

Authentication: every route except ``GET /api/health`` (liveness), ``GET /api/ready``
(readiness, no secrets/paths) and ``POST /api/auth/login`` requires
``Authorization: Bearer <token>`` (see app/api/security.py).
Investigation-scoped data (reports, investigation evidence, scoped AI queries) is
additionally gated by ``app.investigations.access``.
"""

import functools
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session
from typing import List, Dict, Any, Optional

from app.database.session import get_db
from app.database.models import Document, Narrative, Evidence, Investigation
from app.api.schemas import (
    HealthResponse,
    ReadinessResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    DocumentResponse,
    NarrativeSummary,
    AIQueryRequest,
    AIQueryResponse,
    ReportRequest,
)
from app.api.security import (
    ApiPrincipal,
    get_api_auth_service,
    internal_error,
    require_api_session,
    require_api_user,
)
from app.auth.models import User
from app.auth.service import AuthService, GENERIC_LOGIN_ERROR
from app.core.config import settings
from app.core.logging import get_logger
from app.investigations.access import (
    InvestigationAccessDenied,
    can_view_investigation,
    require_investigation_access,
)
from app.investigations.scoping import document_visibility

logger = get_logger("api.routes")
from app.nlp.themes import detect_emerging_themes
from app.nlp.narratives import calculate_narrative_lifecycle, analyze_narrative_profile
from app.network.graph_builder import build_network_graph
from app.network.centrality import calculate_centralities, find_bridging_nodes
from app.network.communities import detect_communities
from app.network.coordination import detect_coordination_patterns
from app.network.propagation import analyze_cross_platform_propagation
from app.evidence.provenance import get_evidence_provenance
from app.ai.analyst_agent import AnalystAgent
from app.reporting.analyst_report import generate_analyst_report
from app.reporting.executive_summary import generate_executive_brief

router = APIRouter()

ACCESS_DENIED_DETAIL = "Access denied for the requested investigation."
INVESTIGATION_NOT_FOUND_DETAIL = "Investigation not found."
EVIDENCE_NOT_FOUND_DETAIL = "Evidence not found."


def _require_access(user: User, investigation_id: int) -> None:
    try:
        require_investigation_access(user, investigation_id)
    except InvestigationAccessDenied:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED_DETAIL)


def _require_existing_investigation(db: Session, investigation_id: int) -> None:
    if db.query(Investigation.id).filter(Investigation.id == investigation_id).first() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=INVESTIGATION_NOT_FOUND_DETAIL)


def _visible_documents(db: Session, user: User):
    """
    Document query restricted to what ``user`` may see (cross-case isolation + catalog policy).
    Returns ``(query, visibility)``; ``visibility.allows(doc_id)`` answers per-document questions.
    """
    vis = document_visibility(db, user)
    return vis.apply(db.query(Document)), vis


def _max_page_size() -> int:
    return max(1, int(getattr(settings, "API_MAX_PAGE_SIZE", 500)))


# ---------------------------------------------------------------------------
# Unauthenticated probes
# ---------------------------------------------------------------------------
@router.get("/health", response_model=HealthResponse)
def health_check():
    """Liveness probe: verifies the process is alive. Intentionally exposes no internals."""
    return HealthResponse(status="healthy")


@router.get("/ready", response_model=ReadinessResponse)
def readiness_check(db: Session = Depends(get_db)):
    """Readiness probe: verifies system can safely serve requests without leaking secrets."""
    # 1. Verify database responsiveness safely
    try:
        from sqlalchemy import text
        db.execute(text("SELECT 1"))
        db_status = "connected"
    except Exception as e:
        logger.error(f"Readiness check failed - database unreachable: {type(e).__name__}")
        raise HTTPException(
            status_code=503,
            detail="Database service unavailable",
        )

    # 2. Verify schema readiness
    try:
        _ = db.query(Document.id).limit(1).all()
        schema_status = "valid"
    except Exception as e:
        logger.error(f"Readiness check failed - schema invalid: {type(e).__name__}")
        raise HTTPException(
            status_code=503,
            detail="Schema validation failed",
        )

    # 3. Verify storage accessibility
    try:
        storage_ok = settings.DATA_DIR.exists() and settings.DATA_DIR.is_dir()
        storage_status = "accessible" if storage_ok else "inaccessible"
    except Exception:
        storage_status = "inaccessible"

    auth_status = "enabled" if getattr(settings, "AUTH_ENABLED", True) else "disabled"

    return ReadinessResponse(
        status="ready",
        app_name=settings.APP_NAME,
        version=settings.APP_VERSION,
        database=db_status,
        schema_status=schema_status,
        auth=auth_status,
        storage=storage_status,
    )


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
@router.post("/auth/login", response_model=LoginResponse)
def api_login(
    req: LoginRequest,
    response: Response,
    request: Request,
    auth_service: AuthService = Depends(get_api_auth_service),
):
    """Exchange username/password for a platform session bearer token."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    try:
        # The socket peer address only: X-Forwarded-For is client-controlled and would let an attacker pick their bucket.
        client_ip = request.client.host if request.client else None
        result = auth_service.login(req.username, req.password, client_ip=client_ip)
    except Exception as e:
        raise internal_error("Sign-in", e)

    if result.is_locked_out:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(max(1, int(result.lockout_remaining_seconds or 1)))},
        )
    if not result.success or result.session is None or result.user is None or not result.user.is_active:
        # Uniform message: never reveal whether the account exists or is disabled.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=GENERIC_LOGIN_ERROR,
            headers={"WWW-Authenticate": "Bearer"},
        )

    session = result.session
    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    expires_in = max(0, int((expires_at - datetime.now(timezone.utc)).total_seconds()))
    return LoginResponse(
        access_token=session.token,
        token_type="bearer",
        expires_at=expires_at.isoformat(),
        expires_in=expires_in,
        username=result.user.username,
        role=result.user.role.value,
    )


@router.post("/auth/logout", response_model=LogoutResponse)
def api_logout(
    principal: ApiPrincipal = Depends(require_api_session),
    auth_service: AuthService = Depends(get_api_auth_service),
):
    """Revoke the presented session token (honoured by the API and the Streamlit workstation)."""
    auth_service.logout(principal.token)
    return LogoutResponse(status="logged_out")


# ---------------------------------------------------------------------------
# Corpus (catalog) endpoints - authenticated; not investigation-scoped
# ---------------------------------------------------------------------------
@router.get("/audit")
def get_audit_trail(
    limit: int = Query(100, ge=1, le=1000),
    action: Optional[str] = Query(None, max_length=96),
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """Administrator-only: newest audit events plus chain verification. Contains no credentials."""
    from app.auth.rbac import is_admin
    from app.core import audit

    if not is_admin(user):
        audit.record(db, "audit.view", actor=user.username, outcome="denied")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator privileges required.")
    try:
        verification = audit.verify(db)
        rows = audit.events(db, limit=limit, action=action)
    except Exception as exc:  # noqa: BLE001
        raise internal_error("Audit trail retrieval", exc)
    audit.record(db, "audit.view", actor=user.username, details={"limit": limit})
    return {"verification": verification, "events": rows, "write_failures_since_start": audit.audit_failures()}


@router.get("/documents", response_model=List[DocumentResponse])
def list_documents(
    limit: int = Query(50, ge=1, description="Capped at API_MAX_PAGE_SIZE."),
    platform: Optional[str] = Query(None, max_length=64),
    author: Optional[str] = Query(None, max_length=255),
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    effective_limit = min(limit, _max_page_size())
    query, _vis = _visible_documents(db, user)
    if platform:
        query = query.filter_by(platform=platform)
    if author:
        query = query.filter(Document.author.ilike(f"%{author}%"))
    docs = query.order_by(Document.publication_timestamp.desc()).limit(effective_limit).all()

    return [
        DocumentResponse(
            id=d.id,
            title=d.title,
            author=d.author,
            platform=d.platform,
            url=d.url,
            published_at=d.publication_timestamp.isoformat() if d.publication_timestamp else None,
            content_hash=d.content_hash,
            text_preview=d.text[:120] + "..." if len(d.text) > 120 else d.text,
        )
        for d in docs
    ]


@router.get("/narratives", response_model=List[NarrativeSummary])
def list_narratives(user: User = Depends(require_api_user), db: Session = Depends(get_db)):
    vis = document_visibility(db, user)
    results = []
    for n in db.query(Narrative).all():
        assocs = [a for a in n.document_associations if a.document and vis.allows(a.document_id)]
        if not vis.unrestricted and not assocs:
            continue  # exists only through documents this user may not see
        docs = [{"published_at": a.document.publication_timestamp} for a in assocs]
        lc = calculate_narrative_lifecycle(docs) if docs else {}
        results.append(NarrativeSummary(
            id=n.id,
            name=n.name,
            description=n.description,
            status=n.status,
            confidence=n.confidence,
            document_count=len(assocs),
            first_observed=lc.get("first_observed"),
            latest_observed=lc.get("latest_observed"),
            peak_volume=lc.get("peak_volume"),
            lifecycle_phase=lc.get("lifecycle_phase"),
        ))
    return results


@router.get("/themes")
def get_themes(
    time_window_hours: int = Query(72, ge=1, le=24 * 365),
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    query, _vis = _visible_documents(db, user)
    docs = query.order_by(Document.publication_timestamp.desc()).limit(1000).all()
    doc_dicts = [
        {"id": d.id, "text": d.text, "platform": d.platform, "author": d.author, "published_at": d.publication_timestamp}
        for d in docs
    ]
    return detect_emerging_themes(doc_dicts, n_themes=5, time_window_hours=time_window_hours)


@router.get("/network")
def get_network(
    min_weight: int = Query(1, ge=1, le=10000),
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    query, _vis = _visible_documents(db, user)
    docs = query.order_by(Document.publication_timestamp.desc()).limit(500).all()
    doc_dicts = [{"id": d.id, "author": d.author, "text": d.text, "platform": d.platform} for d in docs]
    G = build_network_graph(doc_dicts, min_edge_weight=min_weight)

    centralities = calculate_centralities(G)
    bridging = find_bridging_nodes(G, top_k=10)
    communities = detect_communities(G)

    # Format nodes and links for UI/JSON
    nodes = []
    for n, data in G.nodes(data=True):
        nodes.append({
            "id": n,
            "label": data.get("label", n),
            "type": data.get("node_type", "ACCOUNT"),
            "community": communities["node_to_community"].get(n, 0),
            "degree": centralities["degree"].get(n, 0.0),
            "betweenness": centralities["betweenness"].get(n, 0.0),
            "pagerank": centralities["pagerank"].get(n, 0.0),
        })

    edges = []
    for u, v, data in G.edges(data=True):
        edges.append({
            "source": u,
            "target": v,
            "weight": data.get("weight", 1),
            "rel_type": data.get("rel_type", "connected"),
        })

    return {
        "nodes": nodes,
        "edges": edges,
        "bridging_nodes": bridging,
        "modularity_score": communities["modularity_score"],
    }


@router.get("/coordination")
def get_coordination(user: User = Depends(require_api_user), db: Session = Depends(get_db)):
    query, _vis = _visible_documents(db, user)
    docs = query.order_by(Document.publication_timestamp.desc()).limit(1000).all()
    doc_dicts = [
        {"id": d.id, "author": d.author, "text": d.text, "platform": d.platform, "published_at": d.publication_timestamp,
         "source_type": d.declared_source_type}
        for d in docs
    ]
    return detect_coordination_patterns(doc_dicts)


@router.get("/propagation")
def get_propagation(
    narrative_id: Optional[int] = Query(None, ge=1),
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    q, vis = _visible_documents(db, user)
    if narrative_id:
        narrative = db.query(Narrative).filter_by(id=narrative_id).first()
        if not narrative:
            raise HTTPException(status_code=404, detail="Narrative not found")
        docs = [a.document for a in narrative.document_associations if a.document and vis.allows(a.document_id)]
        if narrative.document_associations and not docs:
            # Exists only through documents the caller may not see: indistinguishable from a missing narrative.
            raise HTTPException(status_code=404, detail="Narrative not found")
    else:
        docs = q.order_by(Document.publication_timestamp.desc()).limit(1000).all()

    doc_dicts = [
        {"id": d.id, "platform": d.platform, "published_at": d.publication_timestamp, "text": d.text}
        for d in docs
    ]
    return analyze_cross_platform_propagation(doc_dicts)


# ---------------------------------------------------------------------------
# Investigation-scoped endpoints
# ---------------------------------------------------------------------------
@router.get("/evidence/{evidence_id}")
def get_evidence(
    evidence_id: str = Path(..., min_length=1, max_length=32),
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """
    Evidence provenance. Returns 404 (not 403, to avoid confirming existence) unless the
    evidence belongs to an investigation the caller may access, or is unassigned catalog evidence.
    """
    not_found = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=EVIDENCE_NOT_FOUND_DETAIL)
    row = db.query(Evidence.investigation_id).filter(Evidence.evidence_id == evidence_id).first()
    if row is None:
        raise not_found
    owner_investigation_id = row[0]
    if owner_investigation_id is None:
        if not getattr(user, "is_active", False):
            raise not_found
    elif not can_view_investigation(user, owner_investigation_id):
        raise not_found

    prov = get_evidence_provenance(db, evidence_id)
    if not prov:
        raise not_found
    return prov


def _bind_user_scope(agent: Any, user: User) -> None:
    """
    Ensure every context build performed by the agent is evaluated for ``user``: scoped calls
    re-check investigation access, unscoped calls only expose evidence/findings from accessible
    investigations (plus unassigned catalog evidence).
    """
    builder = getattr(agent, "context_builder", None)
    build = getattr(builder, "build_context", None)
    if builder is not None and callable(build):
        builder.build_context = functools.partial(build, user=user)


@router.post("/ai/query", response_model=AIQueryResponse)
def query_ai_analyst(
    req: AIQueryRequest,
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    if req.investigation_id is not None:
        _require_access(user, req.investigation_id)
        _require_existing_investigation(db, req.investigation_id)

    try:
        agent = AnalystAgent(session=db)
        _bind_user_scope(agent, user)
        result = agent.answer_question(req.question, investigation_id=req.investigation_id)
    except InvestigationAccessDenied:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED_DETAIL)
    except Exception as e:
        raise internal_error("AI query", e)

    return AIQueryResponse(
        question=req.question,
        investigation_id=req.investigation_id,
        tool_used=result.get("tool_used", "unknown"),
        synthesis=result.get("synthesis", ""),
        retrieved_evidence_count=len(result.get("retrieved_evidence") or []),
    )


def _build_report(label: str, generator, req: ReportRequest, user: User, db: Session) -> Dict[str, Any]:
    _require_access(user, req.investigation_id)
    _require_existing_investigation(db, req.investigation_id)
    try:
        return jsonable_encoder(generator(db, req.investigation_id, user=user))
    except Exception as e:
        raise internal_error(label, e)


@router.post("/reports/analyst")
def build_analyst_report(
    req: ReportRequest,
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    return _build_report("Analyst report generation", generate_analyst_report, req, user, db)


@router.post("/reports/executive")
def build_executive_brief(
    req: ReportRequest,
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    return _build_report("Executive brief generation", generate_executive_brief, req, user, db)
