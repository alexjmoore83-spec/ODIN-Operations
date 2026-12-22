"""Tests for app.core modules: config, logging, and security."""

import pytest
from pathlib import Path
from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import (
    compute_sha256,
    audit_analytical_language,
    sanitize_analytical_text,
    validate_safe_path,
)


def test_config_defaults():
    assert settings.APP_NAME == "ODIN Operations"
    assert settings.AI_PROVIDER in ["mock", "gemini", "local_gemma"]
    assert settings.DATA_DIR.exists()


def test_logging_redaction(capsys):
    logger = get_logger("test_redaction")
    logger.info("Connecting with api_key=secret_12345 to endpoint")
    captured = capsys.readouterr()
    assert "[REDACTED]" in captured.out
    assert "secret_12345" not in captured.out

    # Test session token
    logger.info("Session token_validated session_token=sess_abc987xyz")
    captured = capsys.readouterr()
    assert "[REDACTED]" in captured.out
    assert "sess_abc987xyz" not in captured.out

    # Test scrypt password hash
    dummy_hash = "scrypt$16384$8$1$0123456789abcdef$fedcba9876543210"
    logger.info(f"User hash stored: {dummy_hash}")
    captured = capsys.readouterr()
    assert "[REDACTED]" in captured.out
    assert "fedcba9876543210" not in captured.out

    # Test PostgreSQL connection string
    db_url = "postgresql://odin_admin:SuperSecretPass123!@localhost:5432/odin_db"
    logger.info(f"Connecting to database: {db_url}")
    captured = capsys.readouterr()
    assert "[REDACTED]" in captured.out
    assert "SuperSecretPass123!" not in captured.out
    assert "odin_admin" in captured.out


def test_sha256_computation():
    text = "Synthetic OSINT investigation document text"
    hash1 = compute_sha256(text)
    hash2 = compute_sha256(text)
    assert len(hash1) == 64
    assert hash1 == hash2


def test_analytical_language_audit():
    biased_text = "The suspect is definitely a foreign agent and dangerous bot."
    compliant, violations = audit_analytical_language(biased_text)
    assert not compliant
    assert len(violations) >= 2

    neutral_text = "Account displays coordination indicators and high network centrality."
    compliant2, violations2 = audit_analytical_language(neutral_text)
    assert compliant2
    assert len(violations2) == 0


def test_sanitize_analytical_text():
    text = "Identified as a bot spreading propaganda."
    sanitized = sanitize_analytical_text(text)
    assert "bot" not in sanitized.lower()
    assert "automated behavior indicators" in sanitized


def test_validate_safe_path():
    base = settings.BASE_DIR
    safe_child = base / "data" / "test.csv"
    unsafe_path = Path("/etc/passwd")
    assert validate_safe_path(base, safe_child)
    assert not validate_safe_path(base, unsafe_path)
