"""
Authentication & Authorization Data Models.
Defines user roles, user representations, session tokens, and authentication results.
"""

from datetime import datetime
from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field


class Role(str, Enum):
    """Platform access roles."""
    ADMIN = "ADMIN"
    ANALYST = "ANALYST"


class User(BaseModel):
    """
    Representation of an authorized user account.
    Passwords are stored strictly as cryptographically secure hashes.
    """
    username: str
    role: Role
    password_hash: str
    display_name: Optional[str] = None
    is_active: bool = True
    authorized_investigation_ids: Optional[List[int]] = None  # None indicates access to all cases

    def has_role(self, required_role: Role) -> bool:
        if self.role == Role.ADMIN:
            return True
        return self.role == required_role

    def can_access_investigation(self, investigation_id: int) -> bool:
        if self.role == Role.ADMIN:
            return True
        if self.authorized_investigation_ids is None:
            return True
        return investigation_id in self.authorized_investigation_ids


class UserSession(BaseModel):
    """
    Active authenticated server session.
    """
    session_id: str
    username: str
    role: Role
    issued_at: datetime
    expires_at: datetime
    token: str

    def is_expired(self, current_time: Optional[datetime] = None) -> bool:
        from datetime import timezone
        now = current_time or datetime.now(timezone.utc)
        exp = self.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now >= exp


class AuthResult(BaseModel):
    """
    Result of an authentication attempt.
    Does not expose sensitive credentials or internal error traces.
    """
    success: bool
    user: Optional[User] = None
    session: Optional[UserSession] = None
    error_message: Optional[str] = None
    is_locked_out: bool = False
    lockout_remaining_seconds: int = 0
