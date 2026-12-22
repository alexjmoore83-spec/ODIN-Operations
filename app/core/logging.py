"""
Structured logging module for ODIN Operations.
Enforces redaction of sensitive credentials, keys, and tokens.
"""

import logging
import re
import sys
from typing import Any
from app.core.config import settings

# Sensitive key patterns to redact
SENSITIVE_PATTERNS = [
    re.compile(r"(api[_-]?key\s*[:=]\s*)([^\s,;&]+)", re.IGNORECASE),
    re.compile(r"(session[_-]?(?:token|id)\s*[:=]\s*)([^\s,;&]+)", re.IGNORECASE),
    re.compile(r"(token\s*[:=]\s*)([^\s,;&]+)", re.IGNORECASE),
    re.compile(r"(bearer\s+)([a-zA-Z0-9_\-\.]+)", re.IGNORECASE),
    re.compile(r"(secret\s*[:=]\s*)([^\s,;&]+)", re.IGNORECASE),
    re.compile(r"(password\s*[:=]\s*)([^\s,;&]+)", re.IGNORECASE),
    re.compile(r"\b(scrypt\$[0-9]+\$[0-9]+\$[0-9]+\$[a-f0-9]+\$)[a-f0-9]+\b", re.IGNORECASE),
    re.compile(r"\b(pbkdf2\$[0-9]+\$[a-f0-9]+\$)[a-f0-9]+\b", re.IGNORECASE),
]

# Credentials carried in URL query strings (e.g. Gemini ``...:generateContent?key=<API KEY>``).
SENSITIVE_PATTERNS.append(
    re.compile(r"([?&](?:key|api_key|apikey|access_token|auth_token|token)=)([^\s&\"')]+)", re.IGNORECASE)
)

DB_URL_PATTERN = re.compile(r"(postgres(?:ql)?:\/\/[^:]+:)[^@]+(@)", re.IGNORECASE)


def redact_text(text: str) -> str:
    """Mask credentials, hashes and URL-borne keys in an arbitrary string."""
    for pattern in SENSITIVE_PATTERNS:
        text = pattern.sub(r"\1[REDACTED]", text)
    return DB_URL_PATTERN.sub(r"\1[REDACTED]\2", text)


class SensitiveDataFilter(logging.Filter):
    """
    Filter that masks sensitive tokens, hashes, and keys in log messages.

    The message is rendered with its ``%`` arguments BEFORE redaction: libraries such as httpx log
    ``'HTTP Request: %s %s'`` with the URL as an argument, which a ``record.msg``-only filter never sees.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        cleaned = redact_text(rendered)
        if cleaned != rendered or record.args:
            record.msg = cleaned
            record.args = None
        return True


_THIRD_PARTY_HTTP_LOGGERS = ("httpx", "httpcore")


def harden_third_party_loggers() -> None:
    """
    HTTP client libraries log full request URLs at INFO. Some providers carry credentials in the URL, so
    keep those loggers at WARNING and attach the redaction filter in case a host application raises them.
    Idempotent.
    """
    for name in _THIRD_PARTY_HTTP_LOGGERS:
        lg = logging.getLogger(name)
        if lg.level in (logging.NOTSET, logging.DEBUG, logging.INFO):
            lg.setLevel(logging.WARNING)
        if not any(isinstance(f, SensitiveDataFilter) for f in lg.filters):
            lg.addFilter(SensitiveDataFilter())


harden_third_party_loggers()


def get_logger(name: str) -> logging.Logger:
    """Return a configured logger with sensitive data redaction."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)
        logger.setLevel(level)

        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level)

        formatter = logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        handler.addFilter(SensitiveDataFilter())

        logger.addHandler(handler)
        logger.propagate = False

    return logger
