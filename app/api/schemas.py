"""
Pydantic schemas for FastAPI endpoints.
"""

from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field, field_validator

from app.core.config import settings


class HealthResponse(BaseModel):
    """Unauthenticated liveness probe: intentionally exposes no internals."""
    status: str


class ReadinessResponse(BaseModel):
    status: str
    app_name: str
    version: str
    database: str
    schema_status: str
    auth: str
    storage: str


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=1024)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: str  # ISO-8601 UTC
    expires_in: int  # seconds until expiry
    username: str
    role: str


class LogoutResponse(BaseModel):
    status: str


class DocumentResponse(BaseModel):
    id: int
    title: Optional[str]
    author: str
    platform: str
    url: Optional[str]
    published_at: Optional[str]
    content_hash: str
    text_preview: str


class NarrativeSummary(BaseModel):
    id: int
    name: str
    description: str
    status: str
    confidence: float
    document_count: int
    first_observed: Optional[str] = None
    latest_observed: Optional[str] = None
    peak_volume: Optional[int] = None
    lifecycle_phase: Optional[str] = None


class AIQueryRequest(BaseModel):
    question: str = Field(..., min_length=1)
    investigation_id: Optional[int] = Field(default=None, ge=1)

    @field_validator("question")
    @classmethod
    def _bounded_question(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("question must not be empty")
        max_chars = int(getattr(settings, "API_MAX_QUERY_CHARS", 2000))
        if len(value) > max_chars:
            raise ValueError(f"question exceeds the maximum length of {max_chars} characters")
        return value


class AIQueryResponse(BaseModel):
    question: str
    investigation_id: Optional[int] = None
    tool_used: str
    synthesis: str
    retrieved_evidence_count: int


class ReportRequest(BaseModel):
    investigation_id: int = Field(..., ge=1)
