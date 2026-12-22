"""
Tamper-evident audit trail.

Every security-relevant event (sign-in success/failure/lockout, sign-out, access denied, evidence minted/attached,
finding created/validated/revoked, report generated, source type changed, collection run, backup, ...) is appended to the
``audit_events`` table as one row in a SHA-256 HASH CHAIN:

    entry_hash = SHA256( prev_hash | seq | ts | actor | action | target | outcome | details_json )

* Append-only by construction: the API exposes ``record`` and ``verify`` only. SQLite triggers (installed by the
  migration) reject UPDATE and DELETE on the table, so an accidental or casual edit fails loudly.
* Tamper-EVIDENT, not tamper-PROOF: someone with write access to the database file can rewrite the whole chain. Detecting
  that needs the head hash to be anchored somewhere the database owner cannot edit (a printout, another host, a
  signed timestamp). ``anchor()`` returns the head hash for that purpose; see AUDIT_AND_COMPLIANCE.md.
* Never raises into a business operation: an audit failure is logged and counted, not propagated, EXCEPT where the caller
  asks for ``strict=True`` (used for privileged actions).
* Never stores secrets: details pass through the platform redactor and are size-capped; passwords, hashes and tokens are
  never passed in by callers (tests enforce this).

Timestamps are UTC ISO-8601 with microseconds. Actors are usernames, or ``system:<identity>`` for internal paths.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.logging import get_logger, redact_text

logger = get_logger("core.audit")

GENESIS = "0" * 64
_PG_ADVISORY_KEY = 7_204_411_903  # arbitrary constant identifying the audit_events append lock
MAX_DETAIL_CHARS = 2000
_lock = threading.RLock()
_failures = 0


def audit_failures() -> int:
    """Number of audit writes that failed since process start (for health reporting)."""
    return _failures


def _canon(details: Optional[Dict[str, Any]]) -> str:
    if not details:
        return "{}"
    clean: Dict[str, Any] = {}
    for k, v in details.items():
        if isinstance(v, (int, float, bool)) or v is None:
            clean[str(k)] = v
        else:
            clean[str(k)] = redact_text(str(v))[:MAX_DETAIL_CHARS]
    return json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(prev: str, seq: int, ts: str, actor: str, action: str, target: str, outcome: str, details: str) -> str:
    payload = "\x1f".join([prev, str(seq), ts, actor, action, target, outcome, details])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def record_default(action: str, **kwargs: Any) -> Optional[str]:
    """
    ``record`` against the application's configured engine, for code that has no session at hand (authentication,
    scripts). Same semantics as ``record``.
    """
    try:
        from app.database.session import engine as _engine
    except Exception:  # noqa: BLE001
        return None
    return record(_engine, action, **kwargs)


def _bind_of(target: Any):
    return target.get_bind() if hasattr(target, "get_bind") else target


def record(
    session: Session,
    action: str,
    *,
    actor: Optional[str] = None,
    target: str = "",
    outcome: str = "ok",
    details: Optional[Dict[str, Any]] = None,
    strict: bool = False,
) -> Optional[str]:
    """
    Append one event. Returns the entry hash, or None when the write failed (non-strict).

    Uses its OWN short transaction on the same connection pool: the caller's transaction state is never committed or
    rolled back by the audit write. The chain head is read and the row inserted under a process lock and inside one
    transaction, so concurrent writers in one process cannot fork the chain; across processes SQLite's single-writer
    lock serialises the insert and the UNIQUE(seq) constraint rejects a forked write, which is retried once.
    """
    global _failures
    try:
        bind = _bind_of(session)
        for attempt in (1, 2):
            with _lock, bind.begin() as conn:
                if conn.dialect.name == "postgresql":
                    # Serialise appends across connections AND processes: row locks cannot protect "read the head, then insert".
                    # Transaction-scoped, released at commit/rollback. The key is arbitrary but fixed for this table.
                    conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _PG_ADVISORY_KEY})
                row = conn.execute(text("SELECT seq, entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1")).first()
                prev_seq, prev_hash = (row[0], row[1]) if row else (0, GENESIS)
                seq = prev_seq + 1
                ts = datetime.now(timezone.utc).isoformat(timespec="microseconds")
                who = (actor or "anonymous")[:128]
                act = str(action)[:96]
                tgt = str(target)[:255]
                out = str(outcome)[:32]
                det = _canon(details)
                h = _hash(prev_hash, seq, ts, who, act, tgt, out, det)
                try:
                    conn.execute(
                        text(
                            "INSERT INTO audit_events (seq, ts, actor, action, target, outcome, details, prev_hash, entry_hash) "
                            "VALUES (:seq, :ts, :actor, :action, :target, :outcome, :details, :prev, :h)"
                        ),
                        {"seq": seq, "ts": ts, "actor": who, "action": act, "target": tgt, "outcome": out,
                         "details": det, "prev": prev_hash, "h": h},
                    )
                    return h
                except Exception:
                    if attempt == 2:
                        raise
        return None
    except Exception as exc:  # noqa: BLE001
        _failures += 1
        logger.error(f"AUDIT WRITE FAILED action={action!r}: {type(exc).__name__}")
        if strict:
            raise
        return None


def events(session: Session, limit: int = 200, since_seq: int = 0, action: Optional[str] = None) -> List[Dict[str, Any]]:
    q = "SELECT seq, ts, actor, action, target, outcome, details, prev_hash, entry_hash FROM audit_events WHERE seq > :s"
    params: Dict[str, Any] = {"s": since_seq}
    if action:
        q += " AND action = :a"
        params["a"] = action
    q += " ORDER BY seq DESC LIMIT :n"
    params["n"] = int(max(1, min(limit, 5000)))
    cols = ("seq", "ts", "actor", "action", "target", "outcome", "details", "prev_hash", "entry_hash")
    with _bind_of(session).connect() as conn:
        return [dict(zip(cols, r)) for r in conn.execute(text(q), params)]


def verify(session: Session) -> Dict[str, Any]:
    """Recompute the whole chain. Returns ``{ok, count, head, first_bad_seq, reason}``."""
    prev = GENESIS
    expected_seq = 1
    count = 0
    with _bind_of(session).connect() as conn:
        for seq, ts, actor, action, target, outcome, details, prev_hash, entry_hash in conn.execute(
            text("SELECT seq, ts, actor, action, target, outcome, details, prev_hash, entry_hash FROM audit_events ORDER BY seq ASC")
        ):
            if seq != expected_seq:
                return {"ok": False, "count": count, "head": prev, "first_bad_seq": expected_seq,
                        "reason": f"sequence gap or reorder: expected {expected_seq}, found {seq} (rows deleted or inserted)"}
            if prev_hash != prev:
                return {"ok": False, "count": count, "head": prev, "first_bad_seq": seq, "reason": "prev_hash does not match the previous entry"}
            if _hash(prev, seq, ts, actor, action, target, outcome, details) != entry_hash:
                return {"ok": False, "count": count, "head": prev, "first_bad_seq": seq, "reason": "entry content does not match its hash (row edited)"}
            prev = entry_hash
            expected_seq += 1
            count += 1
    return {"ok": True, "count": count, "head": prev, "first_bad_seq": None, "reason": ""}


def anchor(session: Session) -> Dict[str, Any]:
    """Head hash + count, to be stored OUTSIDE the database (see AUDIT_AND_COMPLIANCE.md)."""
    v = verify(session)
    return {"head": v["head"], "count": v["count"], "verified": v["ok"], "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def actor_of(user: Any = None, system_context: bool = False, identity: str = "") -> str:
    if user is not None and getattr(user, "username", None):
        return str(user.username)
    if system_context:
        return f"system:{identity or 'internal'}"
    return "anonymous"
