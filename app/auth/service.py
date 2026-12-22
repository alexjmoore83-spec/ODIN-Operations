"""
Authentication Service.
Handles credential verification, failed-login protection, rate limiting,
cryptographically signed session token issuance, and server-side session registry validation.
Guarantees that Streamlit session-state tampering cannot bypass authentication.

Hardening notes (WS-A):
  * Session revocations are persisted to ``DATA_DIR/revoked_sessions.json`` with an atomic
    write (temp file in the same directory + ``os.replace``) under an advisory file lock,
    merged with what is already on disk, and pruned of expired entries on every write.
  * Other processes' revocations are honoured: ``validate_session`` re-reads the registry
    whenever its mtime/size changes (a cheap ``stat`` per validation).
  * A corrupt registry never crashes the service and never silently drops revocations that
    are already known in memory; it is logged at WARNING level.
  * Failed-login lockout uses a sliding window (failures older than the window are ignored).
    Error messages are identical for unknown and known usernames.
  * Without ``AUTH_SECRET_KEY`` an ephemeral per-process key is generated (WARNING); in
    production the service refuses to start.
"""

import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from app.auth.models import AuthResult, Role, User, UserSession
from app.auth.provider import BaseAuthProvider, LocalConfigAuthProvider
from app.core import audit
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("auth.service")

REVOCATION_FILENAME = "revoked_sessions.json"
_SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")
# Upper bound on tracked usernames for failed-login accounting (protects memory against
# username-spraying); entries without an active lockout or recent failures are pruned first.
_MAX_TRACKED_LOGIN_KEYS = 10000

GENERIC_LOGIN_ERROR = "Invalid username or password."
LOCKOUT_ERROR_TEMPLATE = (
    "Account temporarily locked due to multiple failed login attempts. Try again in {seconds} seconds."
)


class AuthConfigurationError(RuntimeError):
    """Raised when the authentication service is configured insecurely for the environment."""


def is_production_environment() -> bool:
    """True when the platform runs as a production deployment (APP_ENV=production/prod or Azure)."""
    env = str(getattr(settings, "APP_ENV", "development") or "").strip().lower()
    return env in ("production", "prod") or bool(getattr(settings, "IS_AZURE_DEPLOYMENT", False))


class AuthService:
    """
    Central authentication and session governance service.
    """

    def __init__(
        self,
        provider: Optional[BaseAuthProvider] = None,
        secret_key: Optional[str] = None,
        session_lifetime_minutes: int = 480,  # 8 hours default
        max_failed_attempts: int = 5,
        lockout_minutes: int = 15,
        failure_window_minutes: Optional[int] = None,
        idle_timeout_minutes: int = 0,
        ip_max_failed_attempts: int = 0,
    ):
        if not secret_key:
            if is_production_environment():
                raise AuthConfigurationError(
                    "AUTH_SECRET_KEY is not configured. A fixed, high-entropy AUTH_SECRET_KEY is required "
                    "in production so that session tokens are verifiable across restarts and processes."
                )
            logger.warning(
                "AUTH_SECRET_KEY is not set: using an ephemeral per-process signing key. Sessions will not "
                "survive restarts, and multi-process/multi-worker deployments (e.g. Streamlit + API) will "
                "reject each other's tokens. Configure a fixed AUTH_SECRET_KEY."
            )
            secret_key = secrets.token_hex(32)

        self.provider = provider or LocalConfigAuthProvider()
        self.secret_key = secret_key.encode("utf-8")
        self.session_lifetime_seconds = max(60, session_lifetime_minutes * 60)
        self.max_failed_attempts = max(1, int(max_failed_attempts))
        self.lockout_duration_seconds = max(60, lockout_minutes * 60)
        window_minutes = lockout_minutes if failure_window_minutes is None else failure_window_minutes
        self.failure_window_seconds = max(60, int(window_minutes) * 60)
        # Idle timeout (0 = disabled): a session unused for this long is revoked. Per-source throttle (0 = disabled):
        # failures from one client address, across ALL usernames, before that address is locked out.
        self.idle_timeout_seconds = max(0, int(idle_timeout_minutes)) * 60
        self.ip_max_failed_attempts = max(0, int(ip_max_failed_attempts))

        # Injectable clock for lockout accounting (tests); session expiry uses wall-clock UTC.
        self._clock: Callable[[], float] = time.time
        self._lock = threading.RLock()

        # Server-side state
        self._active_sessions: Dict[str, UserSession] = {}
        self._revoked_sessions: Dict[str, float] = {}
        self._failed_attempts: Dict[str, Dict[str, Any]] = {}
        self._last_seen: Dict[str, float] = {}
        self._locked_audit_at: Dict[str, float] = {}
        self._revocation_file = Path(getattr(settings, "DATA_DIR", Path("data"))) / REVOCATION_FILENAME
        self._revocation_file_signature: Optional[Tuple[int, int]] = None
        self._load_revoked_sessions()

    # ------------------------------------------------------------------
    # Revocation registry persistence
    # ------------------------------------------------------------------
    def _stat_revocation_file(self) -> Optional[Tuple[int, int]]:
        try:
            st = self._revocation_file.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _read_revocation_file(self) -> Optional[Dict[str, float]]:
        """
        Read unexpired revocations from disk.
        Returns {} when the file does not exist, or None when it is unreadable/corrupt.
        """
        try:
            raw = self._revocation_file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as e:
            logger.warning(
                f"Session revocation registry could not be read ({type(e).__name__}); "
                "keeping in-memory revocations."
            )
            return None

        try:
            data = json.loads(raw) if raw.strip() else {}
            if not isinstance(data, dict):
                raise ValueError("registry root is not a JSON object")
        except ValueError as e:
            logger.warning(
                f"Session revocation registry at {self._revocation_file} is corrupt ({e}); failing safe: "
                "in-memory revocations are kept and the registry will be rewritten on the next logout."
            )
            return None

        now_ts = time.time()
        entries: Dict[str, float] = {}
        for sid, exp in data.items():
            try:
                exp_f = float(exp)
            except (TypeError, ValueError):
                continue
            if isinstance(sid, str) and exp_f > now_ts:
                entries[sid] = exp_f
        return entries

    def _prune_revocations(self, now_ts: Optional[float] = None) -> None:
        now_ts = time.time() if now_ts is None else now_ts
        self._revoked_sessions = {sid: exp for sid, exp in self._revoked_sessions.items() if exp > now_ts}

    def _load_revoked_sessions(self) -> None:
        """Merge the persistent revoked-session registry from disk into memory (never drops entries)."""
        with self._lock:
            signature = self._stat_revocation_file()
            entries = self._read_revocation_file()
            if entries is not None:
                self._revoked_sessions.update(entries)
            self._prune_revocations()
            self._revocation_file_signature = signature

    def _refresh_revocations_if_changed(self) -> None:
        """Cheap stat-based check so revocations written by other processes are honoured."""
        signature = self._stat_revocation_file()
        if signature is not None and signature != self._revocation_file_signature:
            self._load_revoked_sessions()

    @contextmanager
    def _revocation_file_lock(self) -> Iterator[None]:
        """Advisory cross-process lock (POSIX flock) around read-merge-write of the registry."""
        try:
            import fcntl  # POSIX only
        except ImportError:  # pragma: no cover - Windows: re-read/merge + atomic replace still apply
            yield
            return

        lock_path = self._revocation_file.with_name(self._revocation_file.name + ".lock")
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(lock_path, "a+")
        except OSError as e:
            logger.warning(f"Could not open revocation registry lock file ({type(e).__name__}); proceeding unlocked.")
            yield
            return
        try:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            except OSError as e:
                logger.warning(f"Could not lock revocation registry ({type(e).__name__}); proceeding unlocked.")
            yield
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            fh.close()

    def _atomic_write_revocations(self, entries: Dict[str, float]) -> None:
        directory = self._revocation_file.parent
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=f".{REVOCATION_FILENAME}.", suffix=".tmp", dir=str(directory))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(entries, f, separators=(",", ":"), sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self._revocation_file)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def _persist_revoked_sessions(self) -> bool:
        """
        Merge in-memory revocations with the on-disk registry, prune expired entries and
        write atomically. Returns True on success. Failure is logged; in-memory revocations remain.
        """
        with self._lock:
            try:
                with self._revocation_file_lock():
                    on_disk = self._read_revocation_file()
                    if on_disk:
                        for sid, exp in on_disk.items():
                            if exp > self._revoked_sessions.get(sid, 0.0):
                                self._revoked_sessions[sid] = exp
                    self._prune_revocations()
                    self._atomic_write_revocations(dict(self._revoked_sessions))
                    self._revocation_file_signature = self._stat_revocation_file()
                return True
            except Exception as e:
                logger.warning(
                    f"Could not persist session revocation registry ({type(e).__name__}: {e}); "
                    "revocation is enforced in this process only."
                )
                return False

    # ------------------------------------------------------------------
    # Session registry housekeeping
    # ------------------------------------------------------------------
    def _cleanup_expired_sessions(self) -> None:
        """Purge expired sessions from memory."""
        now = datetime.now(timezone.utc)
        with self._lock:
            expired_ids = [
                sid for sid, s in self._active_sessions.items()
                if s.expires_at.replace(tzinfo=s.expires_at.tzinfo or timezone.utc) <= now
            ]
            for sid in expired_ids:
                self._active_sessions.pop(sid, None)

    # ------------------------------------------------------------------
    # Failed-login accounting (sliding window)
    # ------------------------------------------------------------------
    def _prune_failed_attempts(self, now: float) -> None:
        if len(self._failed_attempts) <= _MAX_TRACKED_LOGIN_KEYS:
            return
        cutoff = now - self.failure_window_seconds
        stale = [
            key for key, rec in self._failed_attempts.items()
            if rec.get("lockout_until", 0.0) <= now and not any(ts > cutoff for ts in rec.get("failures", []))
        ]
        for key in stale:
            self._failed_attempts.pop(key, None)

    def _get_lockout_status(self, username_key: str) -> Tuple[bool, int]:
        """Check if username is currently locked out."""
        with self._lock:
            record = self._failed_attempts.get(username_key)
            if not record:
                return False, 0

            now = self._clock()
            lockout_until = record.get("lockout_until", 0.0)
            if now < lockout_until:
                return True, max(1, int(math.ceil(lockout_until - now)))

            if lockout_until > 0:
                # Lockout served: start from a clean slate.
                self._failed_attempts.pop(username_key, None)
                return False, 0

            cutoff = now - self.failure_window_seconds
            record["failures"] = [ts for ts in record.get("failures", []) if ts > cutoff]
            if not record["failures"]:
                self._failed_attempts.pop(username_key, None)
            return False, 0

    def _record_failed_attempt(self, username_key: str, limit: Optional[int] = None) -> Tuple[bool, int]:
        """Record a failed login; lock out when the threshold is reached within the sliding window."""
        threshold = self.max_failed_attempts if limit is None else max(1, int(limit))
        with self._lock:
            now = self._clock()
            self._prune_failed_attempts(now)
            record = self._failed_attempts.setdefault(username_key, {"failures": [], "lockout_until": 0.0})
            cutoff = now - self.failure_window_seconds
            failures: List[float] = [ts for ts in record.get("failures", []) if ts > cutoff]
            failures.append(now)
            record["failures"] = failures

            if len(failures) >= threshold:
                record["lockout_until"] = now + self.lockout_duration_seconds
                record["failures"] = []
                logger.warning(
                    f"Account '{username_key[:64]}' locked out for {self.lockout_duration_seconds}s after "
                    f"{len(failures)} failed login attempts within {self.failure_window_seconds}s."
                )
                return True, self.lockout_duration_seconds
            return False, 0

    def _clear_failed_attempts(self, username_key: str) -> None:
        """Clear failed login attempts upon successful authentication."""
        with self._lock:
            self._failed_attempts.pop(username_key, None)

    # ------------------------------------------------------------------
    # Token handling
    # ------------------------------------------------------------------
    def _sign_token(self, session_id: str, payload_b64: str) -> str:
        """Compute HMAC-SHA256 signature for session token."""
        msg = f"{session_id}.{payload_b64}".encode("utf-8")
        return hmac.new(self.secret_key, msg, hashlib.sha256).hexdigest()

    def _verified_payload(self, token: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        """Return (session_id, payload) when the token signature is valid, else None."""
        parts = token.strip().split(".")
        if len(parts) != 3:
            return None
        session_id, payload_b64, signature = parts
        expected_sig = self._sign_token(session_id, payload_b64)
        if not hmac.compare_digest(signature.encode("utf-8"), expected_sig.encode("utf-8")):
            return None
        try:
            padded = payload_b64 + "=" * ((4 - len(payload_b64) % 4) % 4)
            payload = json.loads(base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        return session_id, payload

    def create_session(self, user: User) -> UserSession:
        """
        Create a cryptographically signed session token and register server-side.
        """
        self._cleanup_expired_sessions()

        session_id = secrets.token_hex(16)
        now_dt = datetime.now(timezone.utc)
        exp_dt = now_dt + timedelta(seconds=self.session_lifetime_seconds)

        payload = {
            "sid": session_id,
            "sub": user.username,
            "role": user.role.value,
            "iat": int(now_dt.timestamp()),
            "exp": int(exp_dt.timestamp()),
        }
        payload_json = json.dumps(payload, separators=(",", ":"))
        payload_b64 = base64.urlsafe_b64encode(payload_json.encode("utf-8")).decode("utf-8").rstrip("=")
        signature = self._sign_token(session_id, payload_b64)

        token = f"{session_id}.{payload_b64}.{signature}"

        session = UserSession(
            session_id=session_id,
            username=user.username,
            role=user.role,
            issued_at=now_dt,
            expires_at=exp_dt,
            token=token,
        )
        with self._lock:
            self._active_sessions[session_id] = session
            self._last_seen[session_id] = self._clock()
        logger.info(f"Created session {session_id[:8]}... for user '{user.username}' (role: {user.role.value}).")
        return session

    def validate_session(self, token: Optional[str]) -> Tuple[bool, Optional[UserSession], Optional[str]]:
        """
        Validate a session token.
        Checks (always, including for sessions already in the in-memory registry):
          1. Token syntax (sid.payload.signature)
          2. HMAC-SHA256 signature integrity via constant-time comparison
          3. Token expiration timestamp
          4. Revocation registry (re-read from disk when another process changed it)
          5. The user still exists and is active
        A token with a valid signature that is not in this process's registry (browser refresh,
        another worker) is restored after passing every check above.
        """
        if not token or not isinstance(token, str):
            return False, None, "No session token provided."

        parts = token.strip().split(".")
        if len(parts) != 3:
            return False, None, "Malformed session token format."

        verified = self._verified_payload(token)
        if verified is None:
            logger.warning(f"Tampered, forged or corrupt session token rejected for sid {parts[0][:8]}...")
            return False, None, "Invalid cryptographic token signature."
        session_id, payload = verified

        if payload.get("sid") != session_id or not _SESSION_ID_RE.match(session_id):
            return False, None, "Corrupted session token payload."

        now_ts = int(datetime.now(timezone.utc).timestamp())
        try:
            exp_ts = int(payload.get("exp", 0))
            iat_ts = int(payload.get("iat", now_ts))
        except (TypeError, ValueError):
            return False, None, "Corrupted session token payload."
        if now_ts >= exp_ts:
            with self._lock:
                self._active_sessions.pop(session_id, None)
            return False, None, "Session has expired. Please sign in again."

        # Revocation status (honour revocations written by other processes)
        self._refresh_revocations_if_changed()
        with self._lock:
            if session_id in self._revoked_sessions:
                self._active_sessions.pop(session_id, None)
                return False, None, "Session is inactive or has been revoked."

        sub_username = payload.get("sub")
        user = self.provider.get_user(sub_username) if isinstance(sub_username, str) and sub_username else None
        if not user or not user.is_active:
            with self._lock:
                self._active_sessions.pop(session_id, None)
            return False, None, "User account is inactive or not found."

        # Idle timeout: measured from the last successful validation in this process. A session first seen by this
        # process (restart, another worker) starts its idle clock now; the absolute lifetime above still bounds it.
        if self.idle_timeout_seconds:
            now_c = self._clock()
            with self._lock:
                seen = self._last_seen.get(session_id)
                idle_expired = seen is not None and (now_c - seen) > self.idle_timeout_seconds
                if not idle_expired:
                    self._last_seen[session_id] = now_c
            if idle_expired:
                with self._lock:
                    self._active_sessions.pop(session_id, None)
                    self._last_seen.pop(session_id, None)
                    self._revoked_sessions[session_id] = float(exp_ts)
                self._persist_revoked_sessions()
                audit.record_default("auth.session_idle_expired", actor=str(sub_username or "unknown"), outcome="expired",
                                     details={"session": session_id[:8]})
                return False, None, "Session timed out due to inactivity. Please sign in again."

        with self._lock:
            session = self._active_sessions.get(session_id)
            if session is None:
                session = UserSession(
                    session_id=session_id,
                    username=user.username,
                    role=user.role,
                    issued_at=datetime.fromtimestamp(iat_ts, tz=timezone.utc),
                    expires_at=datetime.fromtimestamp(exp_ts, tz=timezone.utc),
                    token=token.strip(),
                )
                self._active_sessions[session_id] = session
                logger.info(f"Restored active session {session_id[:8]}... for user '{user.username}'.")
            elif session.role != user.role:
                # Role changes in configuration take effect on the next validation.
                session.role = user.role

            if session.is_expired():
                self._active_sessions.pop(session_id, None)
                return False, None, "Session has expired."

        return True, session, None

    def _audit_locked(self, key: str, actor: str, outcome: str, remaining: int) -> None:
        """Audit a refused attempt, at most once a minute per key so a flood cannot bloat the trail."""
        now = self._clock()
        with self._lock:
            if now - self._locked_audit_at.get(key, 0.0) < 60:
                return
            self._locked_audit_at[key] = now
            if len(self._locked_audit_at) > _MAX_TRACKED_LOGIN_KEYS:
                self._locked_audit_at.clear()
        audit.record_default("auth.login", actor=actor, outcome=outcome, details={"remaining_s": remaining})

    def login(self, username: str, password: str, client_ip: Optional[str] = None) -> AuthResult:
        """
        Authenticate user credentials with rate limiting and session creation.
        Unknown and known usernames receive identical error messages and identical lockout
        behaviour so that responses do not reveal whether an account exists.

        ``client_ip`` (optional) enables the per-source throttle: failures from one address across all usernames
        lock that address out. The counter is deliberately NOT reset by a success, so an attacker cannot interleave
        their own valid login to keep spraying.
        """
        clean_user = (username or "").strip().lower()
        if not clean_user or not password:
            return AuthResult(
                success=False,
                error_message="Username and password are required.",
            )

        ip_key = f"ip:{str(client_ip)[:64]}" if (client_ip and self.ip_max_failed_attempts) else None
        if ip_key:
            ip_locked, ip_remaining = self._get_lockout_status(ip_key)
            if ip_locked:
                self._audit_locked(ip_key, "source:" + str(client_ip)[:64], "ip_locked", ip_remaining)
                return AuthResult(
                    success=False,
                    is_locked_out=True,
                    lockout_remaining_seconds=ip_remaining,
                    error_message=LOCKOUT_ERROR_TEMPLATE.format(seconds=ip_remaining),
                )

        # 1. Rate limiting & lockout check
        is_locked, remaining_sec = self._get_lockout_status(clean_user)
        if is_locked:
            logger.warning(f"Rejected login for locked-out account '{clean_user[:64]}' ({remaining_sec}s remaining).")
            self._audit_locked(clean_user, clean_user, "locked", remaining_sec)
            return AuthResult(
                success=False,
                is_locked_out=True,
                lockout_remaining_seconds=remaining_sec,
                error_message=LOCKOUT_ERROR_TEMPLATE.format(seconds=remaining_sec),
            )

        # 2. Provider authentication
        success, user, err = self.provider.authenticate(clean_user, password)
        if not success or not user:
            locked_now, lock_sec = self._record_failed_attempt(clean_user)
            ip_locked_now = False
            if ip_key:
                ip_locked_now, ip_sec = self._record_failed_attempt(ip_key, limit=self.ip_max_failed_attempts)
                if ip_locked_now and not locked_now:
                    lock_sec = ip_sec
            audit.record_default("auth.login", actor=clean_user,
                                 outcome="lockout_started" if locked_now else ("ip_lockout_started" if ip_locked_now else "failed"))
            locked_now = locked_now or ip_locked_now
            if locked_now:
                return AuthResult(
                    success=False,
                    is_locked_out=True,
                    lockout_remaining_seconds=lock_sec,
                    error_message=LOCKOUT_ERROR_TEMPLATE.format(seconds=lock_sec),
                )
            return AuthResult(
                success=False,
                error_message=err or GENERIC_LOGIN_ERROR,
            )

        # 3. Successful authentication: clear failure count & mint session
        self._clear_failed_attempts(clean_user)
        session = self.create_session(user)
        audit.record_default("auth.login", actor=clean_user, outcome="ok", details={"role": str(getattr(user, "role", ""))})

        return AuthResult(
            success=True,
            user=user,
            session=session,
        )

    def logout(self, token_or_session_id: Optional[str]) -> bool:
        """
        Revoke a session and persist the revocation (atomically, merged with other processes').
        Accepts a full token or a bare session id.
        """
        if not token_or_session_id or not isinstance(token_or_session_id, str):
            return False

        raw = token_or_session_id.strip()
        sid = raw.split(".")[0].strip()
        if not _SESSION_ID_RE.match(sid):
            return False

        exp_ts = time.time() + self.session_lifetime_seconds
        verified = self._verified_payload(raw) if raw.count(".") == 2 else None
        with self._lock:
            popped = self._active_sessions.pop(sid, None)
            self._last_seen.pop(sid, None)
            if verified is not None and verified[0] == sid:
                try:
                    exp_ts = float(verified[1].get("exp", exp_ts))
                except (TypeError, ValueError):
                    pass
            elif popped:
                exp_ts = popped.expires_at.replace(tzinfo=popped.expires_at.tzinfo or timezone.utc).timestamp()
            # Keep at least a short horizon so an already-expired token cannot be "un-revoked".
            exp_ts = max(exp_ts, time.time() + 60)
            self._revoked_sessions[sid] = max(exp_ts, self._revoked_sessions.get(sid, 0.0))
        self._persist_revoked_sessions()
        logger.info(f"Revoked session {sid[:8]}... on logout.")
        who = popped.username if popped is not None and getattr(popped, "username", None) else "unknown"
        audit.record_default("auth.logout", actor=who, outcome="ok", details={"session": sid[:8]})
        return True
