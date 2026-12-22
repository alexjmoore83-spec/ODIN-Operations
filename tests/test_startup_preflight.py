"""
Startup preflight (mission Phase O): explicit database selection, no unintended fallback, no secrets in output.

All databases here are empty temp files that are never opened. The protected reference databases are only
named (never read) via the path guard.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.core.config import BASE_DIR, Settings
from app.core.startup_check import evaluate

ROOT = Path(BASE_DIR)
SECRET_SENTINEL = "SENTINEL-HASH-VALUE-abcdef0123456789abcdef0123456789"


def _cfg(tmp_path, **over):
    db = tmp_path / "operational.db"
    db.write_bytes(b"")
    base = dict(
        _env_file=None,
        DATABASE_URL=f"sqlite:///{db}",
        AUTH_ENABLED=True,
        AUTH_SECRET_KEY="x" * 40,
        AUTH_ADMIN_PASSWORD_HASH=f"scrypt$16384$8$1$aa$bb{SECRET_SENTINEL}",
        COLLECTION_KILL_SWITCH=True,
        AI_ROUTING_MODE="specific",
        AI_ACTIVE_PROVIDER="mock",
        APP_ENV="development",
    )
    base.update(over)
    return Settings(**base), db


def _levels(rep):
    return {f.code: f.level for f in rep.findings}


ENV_EXPLICIT = {"DATABASE_URL": "set"}


def test_clean_operational_configuration_passes(tmp_path):
    cfg, _ = _cfg(tmp_path)
    rep = evaluate("beta", cfg=cfg, env=ENV_EXPLICIT)
    assert not rep.failed, rep.render()
    assert _levels(rep) == {"ALL": "OK"}


@pytest.mark.parametrize("name", ["odin.db", "odin_production.db", "odin.db.bak"])
def test_each_protected_reference_database_is_refused_in_beta_mode(tmp_path, name):
    cfg, _ = _cfg(tmp_path, DATABASE_URL=f"sqlite:///{ROOT / 'data' / name}")
    rep = evaluate("beta", cfg=cfg, env=ENV_EXPLICIT)
    assert rep.failed and _levels(rep)["DB_PROTECTED_REFERENCE"] == "FAIL"


def test_protected_database_is_only_a_warning_in_dev_mode(tmp_path):
    cfg, _ = _cfg(tmp_path, DATABASE_URL=f"sqlite:///{ROOT / 'data' / 'odin.db'}")
    rep = evaluate("dev", cfg=cfg, env=ENV_EXPLICIT)
    assert _levels(rep)["DB_PROTECTED_REFERENCE"] == "WARN" and not rep.failed


def test_implicit_default_database_is_refused_in_beta_mode(tmp_path, monkeypatch):
    cfg, _ = _cfg(tmp_path)
    import app.core.startup_check as sc

    monkeypatch.setattr(sc, "_explicit_database_url", lambda env: False)
    rep = evaluate("beta", cfg=cfg, env={})
    assert _levels(rep)["DB_IMPLICIT_DEFAULT"] == "FAIL" and rep.failed


def test_missing_database_file_is_refused_not_silently_created(tmp_path):
    cfg, db = _cfg(tmp_path)
    db.unlink()
    rep = evaluate("beta", cfg=cfg, env=ENV_EXPLICIT)
    assert _levels(rep)["DB_MISSING"] == "FAIL" and not db.exists(), "preflight must never create the database"


def test_read_only_database_file_is_refused(tmp_path):
    cfg, db = _cfg(tmp_path)
    db.chmod(0o400)
    try:
        rep = evaluate("beta", cfg=cfg, env=ENV_EXPLICIT)
        assert _levels(rep).get("DB_READ_ONLY") == "FAIL"
    finally:
        db.chmod(0o600)


def test_in_memory_database_is_refused_in_beta_mode(tmp_path):
    cfg, _ = _cfg(tmp_path, DATABASE_URL="sqlite:///:memory:")
    assert _levels(evaluate("beta", cfg=cfg, env=ENV_EXPLICIT))["DB_NOT_FILE"] == "FAIL"


@pytest.mark.parametrize("over,code", [
    ({"AUTH_ENABLED": False}, "AUTH_DISABLED"),
    ({"AUTH_SECRET_KEY": "short"}, "AUTH_SECRET_WEAK"),
    ({"AUTH_ADMIN_PASSWORD_HASH": ""}, "AUTH_NO_ADMIN"),
])
def test_authentication_misconfiguration_is_refused(tmp_path, over, code):
    cfg, _ = _cfg(tmp_path, **over)
    rep = evaluate("beta", cfg=cfg, env=ENV_EXPLICIT)
    assert _levels(rep)[code] == "FAIL" and rep.failed


def test_non_loopback_bind_is_refused(tmp_path):
    cfg, _ = _cfg(tmp_path)
    rep = evaluate("beta", cfg=cfg, env=ENV_EXPLICIT, bind_host="0.0.0.0")
    assert _levels(rep)["BIND_NOT_LOOPBACK"] == "FAIL"
    for ok_host in ("127.0.0.1", "localhost", "::1"):
        assert "BIND_NOT_LOOPBACK" not in _levels(evaluate("beta", cfg=cfg, env=ENV_EXPLICIT, bind_host=ok_host))


def test_released_kill_switch_and_external_translation_are_warnings_not_silent(tmp_path):
    cfg, _ = _cfg(tmp_path, COLLECTION_KILL_SWITCH=False, TRANSLATION_EXTERNAL_ENABLED=True)
    lv = _levels(evaluate("beta", cfg=cfg, env=ENV_EXPLICIT))
    assert lv["COLLECTION_RELEASED"] == "WARN" and lv["TRANSLATION_EXTERNAL"] == "WARN"


def test_live_ai_key_with_non_specific_routing_is_flagged(tmp_path):
    cfg, _ = _cfg(tmp_path, GEMINI_API_KEY="k" * 20, AI_ROUTING_MODE="fallback")
    rep = evaluate("beta", cfg=cfg, env=ENV_EXPLICIT)
    assert _levels(rep)["AI_LIVE_KEYS_ROUTING"] == "WARN"
    assert "GEMINI_API_KEY" in rep.facts["live_ai_keys_configured"]


def test_output_never_contains_secret_values_only_names_and_booleans(tmp_path):
    cfg, _ = _cfg(tmp_path, GEMINI_API_KEY="SENTINEL-API-KEY-123456789", AI_ROUTING_MODE="fallback")
    out = evaluate("beta", cfg=cfg, env=ENV_EXPLICIT).render()
    for secret in (SECRET_SENTINEL, "SENTINEL-API-KEY-123456789", "x" * 40):
        assert secret not in out
    assert "scrypt$" not in out


def test_preflight_does_not_open_or_modify_the_database(tmp_path):
    cfg, db = _cfg(tmp_path)
    db.write_bytes(b"not a sqlite file at all")  # opening it through SQLite would raise
    before = (db.stat().st_mtime_ns, db.stat().st_size)
    evaluate("beta", cfg=cfg, env=ENV_EXPLICIT)
    assert (db.stat().st_mtime_ns, db.stat().st_size) == before
    assert not Path(str(db) + "-wal").exists() and not Path(str(db) + "-shm").exists()


def test_cli_exit_code_reflects_the_result_and_protected_files_are_untouched(tmp_path):
    import hashlib, os

    protected = [ROOT / "data" / n for n in ("odin.db", "odin_production.db", "odin.db.bak")]
    h = lambda p: hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None
    before = {str(p): h(p) for p in protected}
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{ROOT / 'data' / 'odin.db'}")
    r = subprocess.run([sys.executable, "-W", "ignore", str(ROOT / "scripts" / "beta_preflight.py"), "--mode", "beta"],
                       capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=120)
    assert r.returncode == 1 and "REFUSED" in r.stdout
    assert {str(p): h(p) for p in protected} == before
