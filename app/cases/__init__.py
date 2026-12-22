"""
Portable Investigation Case Bundles (.odin-case) Package.
Provides cryptographic export and transactional import of complete OSINT investigation cases.
"""

from app.cases.bundle import (
    BUNDLE_FORMAT_VERSION,
    BUNDLE_EXTENSION,
    DATA_FILES,
    METADATA_FILES,
)
from app.cases.exporter import export_investigation_bundle
from app.cases.importer import import_investigation_bundle
from app.cases.integrity import (
    compute_sha256_bytes,
    compute_deterministic_root_hash,
    verify_bundle_integrity,
)
from app.cases.exceptions import (
    CaseBundleError,
    IntegrityVerificationError,
    TamperDetectedError,
    UnsupportedBundleVersionError,
    SecurityValidationError,
    EVIDConflictError,
    InvestigationCollisionError,
    CorruptedBundleError,
)

__all__ = [
    "BUNDLE_FORMAT_VERSION",
    "BUNDLE_EXTENSION",
    "DATA_FILES",
    "METADATA_FILES",
    "export_investigation_bundle",
    "import_investigation_bundle",
    "compute_sha256_bytes",
    "compute_deterministic_root_hash",
    "verify_bundle_integrity",
    "CaseBundleError",
    "IntegrityVerificationError",
    "TamperDetectedError",
    "UnsupportedBundleVersionError",
    "SecurityValidationError",
    "EVIDConflictError",
    "InvestigationCollisionError",
    "CorruptedBundleError",
]
