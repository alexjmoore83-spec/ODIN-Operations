"""
Startup diagnostics and fail-closed preflight for a controlled local beta.

``evaluate()`` inspects the EFFECTIVE configuration (what the process would really use) and returns a list of
findings, each ``OK`` / ``WARN`` / ``FAIL``. It never prints or returns a secret value: only names, booleans,
paths and counts. ``main()`` is the CLI used by ``scripts/beta_preflight.py`` and by ``scripts/portal.sh``.

Design rules
------------
* Read-only: the database file is never opened. Its existence, size and SHA-256 are read as plain bytes.
* No network access.
* A database that is one of the three PROTECTED reference databases is a hard FAIL for ``--mode beta``
  (use a dedicated operational database instead) and an informational WARN for ``--mode dev``.
* The implicit default (``DATABASE_URL`` unset, falling back to ``data/odin.db``) is a FAIL in beta mode:
  database selection must be explicit.
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import BASE_DIR, Settings, settings as _settings

PROTECTED_NAMES = ("odin.db", "odin_production.db", "odin.db.bak")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


@dataclass
class Finding:
    level: str  # OK | WARN | FAIL
    code: str
    message: str


@dataclass
class Report:
    mode: str
    findings: List[Finding] = field(default_factory=list)
    facts: Dict[str, Any] = field(default_factory=dict)

    def add(self, level: str, code: str, message: str) -> None:
        self.findings.append(Finding(level, code, message))

    @property
    def failed(self) -> bool:
        return any(f.level == "FAIL" for f in self.findings)

    def render(self) -> str:
        lines = [f"ODIN Operations startup preflight (mode={self.mode})"]
        for k, v in self.facts.items():
            lines.append(f"  {k:<28} {v}")
        lines.append("")
        for f in self.findings:
            lines.append(f"  [{f.level:<4}] {f.code}: {f.message}")
        lines.append("")
        lines.append("RESULT: " + ("REFUSED (fix the FAIL items above)" if self.failed else "OK to start"))
        return "\n".join(lines)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_path(resolved_url: str) -> Optional[Path]:
    prefix = "sqlite:///"
    if not resolved_url.startswith(prefix) or ":memory:" in resolved_url:
        return None
    raw = resolved_url[len(prefix):]
    if raw.startswith("file:"):
        return None
    return Path(raw).expanduser()


def _explicit_database_url(env: Dict[str, str]) -> bool:
    """True when DATABASE_URL was provided by the process environment or the .env file (not the code default)."""
    if env.get("DATABASE_URL"):
        return True
    env_file = Path(BASE_DIR) / ".env"
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("DATABASE_URL=") and s.split("=", 1)[1].strip().strip("'\""):
                return True
    except OSError:
        pass
    return False


def evaluate(
    mode: str = "beta",
    cfg: Optional[Settings] = None,
    env: Optional[Dict[str, str]] = None,
    bind_host: Optional[str] = None,
) -> Report:
    cfg = cfg or _settings
    env = dict(os.environ) if env is None else env
    rep = Report(mode=mode)
    beta = mode == "beta"

    # ---- database selection ------------------------------------------------------------------------------
    url = cfg.resolved_database_url
    path = _sqlite_path(url)
    rep.facts["database_kind"] = "sqlite" if cfg.is_sqlite else ("postgresql" if cfg.is_postgresql else "other")
    if path is None:
        rep.facts["database_path"] = "(non-file database)"
        if beta and cfg.is_sqlite:
            rep.add("FAIL", "DB_NOT_FILE", "beta mode requires a file-based SQLite database; in-memory/URI targets are refused")
    else:
        path = path.resolve() if path.exists() else path.absolute()
        rep.facts["database_path"] = str(path)
        rep.facts["database_exists"] = path.exists()
        if path.exists():
            rep.facts["database_size_bytes"] = path.stat().st_size
            rep.facts["database_sha256"] = _sha256(path)[:16] + "…"
            for sfx in ("-wal", "-shm"):
                if Path(str(path) + sfx).exists():
                    rep.facts[f"sidecar{sfx}"] = "present (database was opened by a running or crashed process)"
        else:
            rep.add("FAIL" if beta else "WARN", "DB_MISSING",
                    "the configured database file does not exist (it would be created empty by the application)")
        protected = {(Path(BASE_DIR) / "data" / n).resolve() for n in PROTECTED_NAMES}
        if path in protected:
            rep.add("FAIL" if beta else "WARN", "DB_PROTECTED_REFERENCE",
                    f"{path.name} is a protected reference/archive database; beta operation must use a dedicated "
                    "operational database")
        elif Path(BASE_DIR, "data") in path.parents and path.name.startswith("odin") and beta:
            rep.add("WARN", "DB_IN_DATA_DIR", "operational databases outside data/ are easier to back up and isolate")
        if not path.parent.exists():
            rep.add("FAIL", "DB_DIR_MISSING", f"directory {path.parent} does not exist")
        elif path.exists() and not os.access(path, os.W_OK):
            rep.add("FAIL", "DB_READ_ONLY", "the database file is not writable by this user")

    if not _explicit_database_url(env):
        rep.add("FAIL" if beta else "WARN", "DB_IMPLICIT_DEFAULT",
                "DATABASE_URL is not set in the environment or .env: the code default (data/odin.db) would be used. "
                "Database selection must be explicit")
    rep.facts["app_env"] = cfg.APP_ENV

    # ---- authentication ----------------------------------------------------------------------------------
    if not cfg.AUTH_ENABLED:
        rep.add("FAIL" if beta else "WARN", "AUTH_DISABLED", "AUTH_ENABLED is false: every visitor acts as a local operator")
    rep.facts["auth_enabled"] = bool(cfg.AUTH_ENABLED)
    secret = getattr(cfg, "AUTH_SECRET_KEY", "") or ""
    rep.facts["auth_secret_configured"] = bool(secret)
    if cfg.AUTH_ENABLED and len(secret) < 32:
        rep.add("FAIL" if beta else "WARN", "AUTH_SECRET_WEAK",
                "AUTH_SECRET_KEY is missing or shorter than 32 characters (sessions would not survive restarts)")
    accounts = [k for k in ("AUTH_ADMIN_PASSWORD_HASH", "AUTH_ANALYST1_PASSWORD_HASH") if getattr(cfg, k, "")]
    if cfg.AUTH_ENABLED and not getattr(cfg, "AUTH_ADMIN_PASSWORD_HASH", ""):
        rep.add("FAIL", "AUTH_NO_ADMIN", "no administrator password hash is configured: nobody could sign in")
    rep.facts["configured_account_hashes"] = len(accounts)
    if getattr(cfg, "AUTH_ALLOW_QUERY_PARAM", False):
        rep.add("FAIL" if beta else "WARN", "AUTH_QUERY_TOKEN", "session tokens in URL query strings are enabled")

    # ---- collection / network ------------------------------------------------------------------------------
    rep.facts["collection_kill_switch"] = "ENGAGED" if cfg.COLLECTION_KILL_SWITCH else "released"
    if not cfg.COLLECTION_KILL_SWITCH:
        rep.add("WARN", "COLLECTION_RELEASED",
                "the collection kill switch is released: live public-source collection can run (cap 10 new docs/run)")
    rep.facts["translation_external"] = "ENABLED" if getattr(cfg, "TRANSLATION_EXTERNAL_ENABLED", False) else "off (mock)"
    if getattr(cfg, "TRANSLATION_EXTERNAL_ENABLED", False):
        rep.add("WARN", "TRANSLATION_EXTERNAL", "ingested document text may be sent to a third-party translation provider")

    # ---- AI -------------------------------------------------------------------------------------------------
    rep.facts["ai_routing_mode"] = str(cfg.AI_ROUTING_MODE)
    rep.facts["ai_active_provider"] = str(cfg.AI_ACTIVE_PROVIDER)
    live_keys = [n for n in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_CLOUD_API_KEY", "OPENAI_COMPAT_API_KEY", "NVIDIA_API_KEY")
                 if getattr(cfg, n, "")]
    rep.facts["live_ai_keys_configured"] = ", ".join(live_keys) if live_keys else "none"
    if live_keys and str(cfg.AI_ROUTING_MODE) != "specific":
        rep.add("WARN", "AI_LIVE_KEYS_ROUTING",
                f"live AI key(s) {', '.join(live_keys)} are configured and routing is '{cfg.AI_ROUTING_MODE}': prompts "
                "(including document excerpts) may leave this machine. Use AI_ROUTING_MODE=specific with "
                "AI_ACTIVE_PROVIDER=mock for an offline beta")
    elif str(cfg.AI_ACTIVE_PROVIDER) != "mock" and str(cfg.AI_ROUTING_MODE) == "specific":
        rep.add("WARN", "AI_LIVE_PROVIDER", f"active AI provider is '{cfg.AI_ACTIVE_PROVIDER}' (not the offline mock)")

    # ---- network exposure -------------------------------------------------------------------------------------
    host = bind_host or env.get("STREAMLIT_SERVER_ADDRESS") or getattr(cfg, "HOST", "127.0.0.1")
    rep.facts["bind_address"] = host
    if host not in LOOPBACK:
        rep.add("FAIL" if beta else "WARN", "BIND_NOT_LOOPBACK",
                f"bind address {host} is not loopback; the local beta is approved for 127.0.0.1 only")
    if getattr(cfg, "API_DOCS_ENABLED", False):
        rep.add("WARN", "API_DOCS", "API documentation endpoints are enabled")

    if cfg.APP_ENV.lower() in ("production", "prod") or getattr(cfg, "IS_AZURE_DEPLOYMENT", False):
        rep.add("WARN", "ENV_PRODUCTION", "APP_ENV is production: this platform has NOT been accepted for production use")

    if not rep.findings:
        rep.add("OK", "ALL", "no issues found")
    return rep


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Read-only startup preflight (no secrets printed, no database opened).")
    ap.add_argument("--mode", choices=["beta", "dev"], default="beta")
    ap.add_argument("--bind", default=None, help="bind address the launcher will use")
    args = ap.parse_args(argv)
    rep = evaluate(args.mode, bind_host=args.bind)
    print(rep.render())
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
