"""
Configuration management for ODIN Operations.
Loads environment variables and sets defaults for local and cloud deployments.
Supports multiple concurrent AI synthesis providers with priority-based fallback routing.
"""

from pathlib import Path
from dotenv import load_dotenv
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Literal, Optional

from app.core.credentials import discover_nvidia_api_key

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Populate environment variables from local .env if present
load_dotenv(dotenv_path=str(BASE_DIR / ".env"), override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Core Application Settings
    APP_NAME: str = "ODIN Operations"
    APP_VERSION: str = "0.1.1"
    APP_ENV: str = "development"
    LOG_LEVEL: str = "INFO"
    HOST: str = "127.0.0.1"
    PORT: int = 8000

    # Paths
    BASE_DIR: Path = BASE_DIR
    DATA_DIR: Path = BASE_DIR / "data"
    SAMPLE_DIR: Path = BASE_DIR / "data" / "sample"
    SYNTHETIC_DIR: Path = BASE_DIR / "data" / "synthetic"
    DATABASE_PATH: Path = BASE_DIR / "data" / "odin.db"
    CASES_DIR: Path = BASE_DIR / "data" / "cases"
    EXPORTS_DIR: Path = BASE_DIR / "data" / "exports"
    ARCHIVES_DIR: Path = BASE_DIR / "data" / "archives"

    # Database Configuration (RC1 Phase 2)
    DATABASE_URL: str = Field(default="sqlite:///./data/odin.db")
    PRODUCTION_DATABASE_URL: str = "sqlite:///./data/odin_production.db"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 1800
    DB_ECHO: bool = False

    @property
    def resolved_database_url(self) -> str:
        """
        DATABASE_URL with relative SQLite paths anchored at the project root.

        ``sqlite:///./data/odin.db`` is otherwise resolved against the *current working
        directory*, so launching the app or a script from another directory silently
        created a brand-new empty database.
        """
        url = self.DATABASE_URL
        prefix = "sqlite:///"
        if url.startswith(prefix) and not url.startswith("sqlite:////") and ":memory:" not in url:
            rel = url[len(prefix):]
            if not rel.startswith("file:"):
                return f"{prefix}{(self.BASE_DIR / rel).resolve()}"
        return url

    @property
    def is_sqlite(self) -> bool:
        return self.DATABASE_URL.startswith("sqlite")

    @property
    def is_postgresql(self) -> bool:
        return self.DATABASE_URL.startswith("postgresql")

    @property
    def is_production(self) -> bool:
        return (
            self.APP_ENV.lower() in ("production", "prod")
            or self.IS_AZURE_DEPLOYMENT
            or self.is_postgresql
        )

    @model_validator(mode="after")
    def resolve_database_environment(self) -> "Settings":
        if self.APP_ENV.lower() in ("production", "prod") or self.IS_AZURE_DEPLOYMENT:
            # If the database URL is still pointing to the default development database,
            # switch to the isolated production database.
            if self.DATABASE_URL == "sqlite:///./data/odin.db":
                self.DATABASE_URL = self.PRODUCTION_DATABASE_URL
        return self

    # Authentication & Access Control (RC1 Phase 1)
    AUTH_ENABLED: bool = False  # open access by default; set true to require sign-in on a shared server
    AUTH_SECRET_KEY: str = ""
    AUTH_ALLOW_QUERY_PARAM: bool = False  # Explicit opt-in only; prevents session tokens in URLs/logs
    AUTH_SESSION_LIFETIME_MINUTES: int = 480  # 8 hours default
    AUTH_MAX_FAILED_ATTEMPTS: int = 5
    AUTH_LOCKOUT_MINUTES: int = 15
    AUTH_IDLE_TIMEOUT_MINUTES: int = 60  # 0 disables; a session unused this long is revoked
    AUTH_IP_MAX_FAILED_ATTEMPTS: int = 20  # 0 disables; failures from one API client address across all usernames
    AUTH_USERS_JSON: str = ""
    AUTH_ADMIN_USERNAME: str = "admin"
    AUTH_ADMIN_PASSWORD_HASH: str = ""
    AUTH_ADMIN_DISPLAY_NAME: str = "Platform Administrator"
    AUTH_ANALYST1_USERNAME: str = "analyst1"
    AUTH_ANALYST1_PASSWORD_HASH: str = ""
    AUTH_ANALYST1_DISPLAY_NAME: str = "OSINT Analyst 1"
    AUTH_ANALYST1_INVESTIGATIONS: str = ""
    AUTH_ANALYST2_USERNAME: str = "analyst2"
    AUTH_ANALYST2_PASSWORD_HASH: str = ""
    AUTH_ANALYST2_DISPLAY_NAME: str = "OSINT Analyst 2"
    AUTH_ANALYST2_INVESTIGATIONS: str = ""
    AUTH_ANALYST3_USERNAME: str = "analyst3"
    AUTH_ANALYST3_PASSWORD_HASH: str = ""
    AUTH_ANALYST3_DISPLAY_NAME: str = "OSINT Analyst 3"
    AUTH_ANALYST3_INVESTIGATIONS: str = ""

    # REST API Security
    # When True (default) every /api route except liveness requires a valid platform session
    # bearer token (issued by POST /api/auth/login). Setting False is for isolated local
    # development only and is refused when APP_ENV is production.
    API_REQUIRE_AUTH: bool = True
    # Comma-separated browser origins allowed to call the API (never "*" with credentials).
    API_CORS_ORIGINS: str = "http://localhost:8501,http://127.0.0.1:8501"
    # Interactive OpenAPI docs expose the full attack surface; opt-in only.
    API_DOCS_ENABLED: bool = False
    # Upper bound for list endpoints.
    API_MAX_PAGE_SIZE: int = 500
    # Maximum accepted characters for free-text AI questions submitted to the API.
    API_MAX_QUERY_CHARS: int = 2000

    # AI Gateway & Routing Settings
    AI_ROUTING_MODE: Literal["fallback", "automatic", "specific"] = "fallback"
    AI_PROVIDER: str = "mock"  # Backward compatibility alias
    AI_ACTIVE_PROVIDER: str = "mock"  # For 'specific' mode

    # Provider 1: Mock Provider (Always available for 100% offline air-gapped mode)
    MOCK_ENABLED: bool = True
    MOCK_PRIORITY: int = 99

    # Provider 2: Google Gemini API
    GEMINI_ENABLED: bool = True
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta"
    GEMINI_TEMPERATURE: float = 0.2
    GEMINI_MAX_TOKENS: int = 2048
    GEMINI_TIMEOUT: float = 30.0
    GEMINI_PRIORITY: int = 1

    # Provider 3: OpenRouter API
    OPENROUTER_ENABLED: bool = True
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "meta-llama/llama-3.1-8b-instruct"
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OPENROUTER_TEMPERATURE: float = 0.2
    OPENROUTER_MAX_TOKENS: int = 2048
    OPENROUTER_TIMEOUT: float = 30.0
    OPENROUTER_PRIORITY: int = 2

    # Provider 4: Ollama Cloud / Remote Ollama Endpoint
    OLLAMA_CLOUD_ENABLED: bool = False
    OLLAMA_CLOUD_API_KEY: str = ""
    OLLAMA_CLOUD_MODEL: str = "llama3:latest"
    OLLAMA_CLOUD_BASE_URL: str = "https://api.ollama.com/v1"
    OLLAMA_CLOUD_TEMPERATURE: float = 0.2
    OLLAMA_CLOUD_MAX_TOKENS: int = 2048
    OLLAMA_CLOUD_TIMEOUT: float = 30.0
    OLLAMA_CLOUD_PRIORITY: int = 3

    # Provider 5: Generic OpenAI-Compatible Gateway (vLLM, Groq, LiteLLM, local)
    OPENAI_COMPAT_ENABLED: bool = False
    OPENAI_COMPAT_API_KEY: str = ""
    OPENAI_COMPAT_MODEL: str = "default"
    OPENAI_COMPAT_BASE_URL: str = "http://127.0.0.1:11434/v1"
    OPENAI_COMPAT_TEMPERATURE: float = 0.2
    OPENAI_COMPAT_MAX_TOKENS: int = 2048
    OPENAI_COMPAT_TIMEOUT: float = 30.0
    OPENAI_COMPAT_PRIORITY: int = 4

    # Provider 6: NVIDIA NIM / API (Official OpenAI-Compatible)
    NVIDIA_ENABLED: bool = False
    NVIDIA_API_KEY: str = Field(default_factory=discover_nvidia_api_key)
    NVIDIA_MODEL: str = "nvidia/nemotron-3-super-120b-a12b"
    NVIDIA_BASE_URL: str = "https://integrate.api.nvidia.com/v1"
    NVIDIA_TEMPERATURE: float = 0.2
    NVIDIA_MAX_TOKENS: int = 2048
    NVIDIA_TIMEOUT: float = 30.0
    NVIDIA_PRIORITY: int = 5

    # Legacy Local Model Setting (Retained for regression safety)
    LOCAL_MODEL_PATH: str = ""

    # NLP & Embeddings (Optional legacy vector indices)
    VECTOR_DIMENSION: int = 128
    EMBEDDING_BATCH_SIZE: int = 64

    # Collection Layer Configuration (RC1 Phase 2)
    COLLECTION_DEFAULT_TIMEOUT: float = 15.0
    COLLECTION_MAX_RETRIES: int = 3
    COLLECTION_RATE_LIMIT_DELAY: float = 1.0
    # Global kill switch: when True every live collection / watchlist execution is refused.
    # FAIL-CLOSED DEFAULT: collection is refused unless the operator explicitly sets
    # COLLECTION_KILL_SWITCH=false (e.g. in .env) for an intended, approved run.
    COLLECTION_KILL_SWITCH: bool = True
    # Catalog visibility policy (owner decision P2-2, option B, 2026-10-11).
    # False (default): a CASE-RESTRICTED analyst sees only documents, narratives and evidence that belong to the
    # investigations they are authorized for. Items that belong to no investigation (the unassigned catalog) are
    # visible to administrators and UNRESTRICTED analysts only. Set true to restore the previous behaviour
    # (unassigned items visible to every authenticated user).
    UNASSIGNED_CATALOG_VISIBLE_TO_SCOPED: bool = False
    # External (third-party) translation egress. FAIL-CLOSED: document text is sent to a live translation
    # provider only when this is explicitly enabled. Merely having an API key configured for AI synthesis
    # no longer routes ingested documents to that provider. The offline mock translator is always available.
    TRANSLATION_EXTERNAL_ENABLED: bool = False
    # Hard cap on bytes read from any single provider HTTP response (streamed, pre-decompression
    # bombs included).
    COLLECTION_MAX_RESPONSE_BYTES: int = 5 * 1024 * 1024

    # Deployment & Runtime Configuration (RC1 Phase 2)
    IS_AZURE_DEPLOYMENT: bool = False
    READINESS_CHECK_TIMEOUT_SEC: float = 5.0

    def ensure_directories(self) -> None:
        """Ensure necessary data and storage directories exist."""
        self.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
        self.SYNTHETIC_DIR.mkdir(parents=True, exist_ok=True)
        self.CASES_DIR.mkdir(parents=True, exist_ok=True)
        self.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        self.ARCHIVES_DIR.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_directories()
