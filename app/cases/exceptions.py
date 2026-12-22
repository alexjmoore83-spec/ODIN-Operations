"""
Case Bundle Exceptions.
Defines domain-specific exception types for portable investigation case bundles.
"""


class CaseBundleError(Exception):
    """Base exception for all case bundle operations."""
    pass


class IntegrityVerificationError(CaseBundleError):
    """Raised when bundle cryptographic integrity check fails."""
    pass


class TamperDetectedError(IntegrityVerificationError):
    """Raised when bundle contents have been altered, corrupted, or tampered with."""
    pass


class UnsupportedBundleVersionError(CaseBundleError):
    """Raised when a bundle format version is unsupported or incompatible."""
    pass


class SecurityValidationError(CaseBundleError):
    """Raised when a bundle violates safety or security policies (e.g. zip-slip, decompression bomb)."""
    pass


class EVIDConflictError(CaseBundleError):
    """Raised when an EVID token collides with existing conflicting data or another investigation."""
    pass


class InvestigationCollisionError(CaseBundleError):
    """Raised when an investigation title or identifier conflicts with an existing record."""
    pass


class CorruptedBundleError(CaseBundleError):
    """Raised when an archive structure or internal JSON file is malformed."""
    pass
