"""
FastAPI application instance for headless/REST API serving.

Security posture (WS-A):
  * Bearer-token authentication on every route except liveness/readiness/login
    (app/api/security.py). ``API_REQUIRE_AUTH=false`` is refused in production.
  * CORS restricted to the explicit origins in ``API_CORS_ORIGINS`` (no wildcard, no credentials).
  * Interactive docs / OpenAPI schema only when ``API_DOCS_ENABLED=true``.
  * Database tables are created at application startup (lifespan), not at import time.
  * Unhandled errors return a generic message plus correlation id; details are logged server-side.
  * POST/PUT/PATCH request bodies are size-limited.
"""

from contextlib import asynccontextmanager
from typing import List

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes import router
from app.api.security import api_auth_required, get_api_auth_service, new_correlation_id, validate_api_security_settings
from app.core.config import settings
from app.core.logging import get_logger
from app.database.session import init_db

logger = get_logger("api.app")

DEFAULT_MAX_BODY_BYTES = 64 * 1024
_BODY_METHODS = {"POST", "PUT", "PATCH"}


def parse_cors_origins(raw: str) -> List[str]:
    """Parse comma-separated origins; wildcards are dropped (never combined with auth)."""
    origins: List[str] = []
    for item in (raw or "").split(","):
        origin = item.strip().rstrip("/")
        if not origin:
            continue
        if "*" in origin:
            logger.warning("Ignoring wildcard entry in API_CORS_ORIGINS; list explicit origins instead.")
            continue
        if origin not in origins:
            origins.append(origin)
    return origins


class BodySizeLimitMiddleware:
    """Pure-ASGI guard rejecting oversized request bodies with 413 (Content-Length and streamed)."""

    def __init__(self, app, max_bytes: int = DEFAULT_MAX_BODY_BYTES):
        self.app = app
        self.max_bytes = max(1024, int(max_bytes))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method", "").upper() not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    await self._reject(scope, receive, send, 400, "Invalid Content-Length header.")
                    return
                if declared > self.max_bytes:
                    await self._reject(scope, receive, send, 413, "Request body too large.")
                    return

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b"") or b"")
                if received > self.max_bytes:
                    raise StarletteHTTPException(status_code=413, detail="Request body too large.")
            return message

        await self.app(scope, limited_receive, send)

    @staticmethod
    async def _reject(scope, receive, send, status_code: int, detail: str) -> None:
        response = JSONResponse({"detail": detail}, status_code=status_code)
        await response(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_api_security_settings()
    # Idempotent safety net: creates missing tables only (Alembic remains authoritative).
    init_db()
    if api_auth_required():
        # Fail fast on insecure auth configuration (e.g. missing AUTH_SECRET_KEY in production).
        get_api_auth_service()
    yield


def create_api_app() -> FastAPI:
    docs_enabled = bool(getattr(settings, "API_DOCS_ENABLED", False))
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description="Analyst-assistance platform for public-source information analysis and OSINT.",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    # Middleware added last runs outermost. Order (outer -> inner): CORS, security headers, body limit,
    # so that even 413 responses carry CORS and security headers.
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=int(getattr(settings, "API_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES)),
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/") and request.url.path not in ("/api/health", "/api/ready"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=parse_cors_origins(getattr(settings, "API_CORS_ORIGINS", "")),
        allow_credentials=False,  # Bearer tokens only; no cookie-based cross-origin auth.
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["X-Correlation-ID", "Retry-After"],
        max_age=600,
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        cid = new_correlation_id()
        logger.error(
            f"[{cid}] Unhandled error on {request.method} {request.url.path}: {type(exc).__name__}: {exc}",
            exc_info=exc,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error.", "correlation_id": cid},
            headers={"X-Correlation-ID": cid},
        )

    app.include_router(router, prefix="/api")
    from app.api.integrity_routes import router as integrity_router

    app.include_router(integrity_router, prefix="/api/integrity")

    @app.get("/")
    def root():
        payload = {
            "platform": settings.APP_NAME,
            "health_url": "/api/health",
            "auth": "Authorization: Bearer <token> from POST /api/auth/login",
        }
        if docs_enabled:
            payload["docs_url"] = "/docs"
        return payload

    return app


api_app = create_api_app()
